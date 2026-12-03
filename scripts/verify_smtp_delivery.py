"""Password reset through HTTPS and actual authenticated STARTTLS mail capture."""
import asyncio
from contextlib import AsyncExitStack
import json
import re
import secrets
import ssl
from urllib.parse import urlsplit

import aiohttp

from scripts.verify_deployment import csrf


async def exercise_smtp(folder, compose, run, report, login):
    async def probe(action):
        output = await asyncio.to_thread(run, compose + ["exec", "-T", "-e", "DARS_SMTP_TRIAL=1", "app", "python", "deploy/check_smtp.py", action], capture=True)
        return json.loads(output)

    report.update(scope="Isolated SMTP capture, no internet delivery", synthetic=True, external_recipients=False)
    first_mail = await probe("mailbox")
    assert first_mail["count"] == 1, "Initial password reset must arrive over SMTP"
    report["transport"] = await probe("transport")
    context = ssl.create_default_context(cafile=str(folder / "root.crt"))
    site = "https://localhost:8871"
    email = login["email"]
    current_password = login["password"]
    count = 1
    report["languages"] = []

    async with AsyncExitStack() as stack:
        async def client(language):
            return await stack.enter_async_context(aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context),
                cookie_jar=aiohttp.CookieJar(), timeout=aiohttp.ClientTimeout(total=15), headers={"Accept-Language": language}))

        async def get(browser, path, expected=200):
            async with browser.get(site + path, allow_redirects=False) as response:
                body = await response.text()
                assert response.status == expected, "Unexpected password reset GET status"
                return body, response.headers

        async def post(browser, path, data, expected=302):
            async with browser.post(site + path, data=data, allow_redirects=False,
                    headers={"Origin": site, "Referer": site + path}) as response:
                body = await response.text()
                assert response.status == expected, "Unexpected password reset POST status"
                return body, response.headers

        async def sign_in(browser, password, expected=302):
            body, _ = await get(browser, "/login/")
            return await post(browser, "/login/", {"csrfmiddlewaretoken": csrf(body), "username": email, "password": password}, expected)

        original_session = await client("en")
        await sign_in(original_session, current_password)
        await get(original_session, "/account/")
        saved_links = []  # Reset links stay in memory, absent from report and source archive.
        for language in ("en", "ar"):
            browser = await client(language)
            body, _ = await get(browser, "/password-reset/")
            assert f'lang="{language}"' in body
            await post(browser, "/password-reset/", {"email": email}, expected=403)
            assert (await probe("mailbox"))["count"] == count
            _, known_headers = await post(browser, "/password-reset/", {"csrfmiddlewaretoken": csrf(body), "email": email})
            assert known_headers["Location"] == "/password-reset/sent/"
            captured = await probe("mailbox")
            count += 1
            assert captured["count"] == count
            message = captured["newest"]
            assert message["From"]["Address"] == "noreply@dars.example.test"
            assert [person["Address"] for person in message["To"]] == [email]
            text, subject = message["Text"], message["Subject"]
            if language == "en":
                assert "You requested a new password" in text and subject == "Reset your Dars password"
            else:
                assert len(re.findall(r"[\u0600-\u06ff]", text)) > 30 and re.search(r"[\u0600-\u06ff]", subject)
            urls = re.findall(r"https?://\S+", text)
            assert len(urls) == 1
            parsed = urlsplit(urls[0])
            assert parsed.scheme == "https" and parsed.netloc == "localhost:8871" and parsed.path.startswith("/reset/") and not parsed.query and not parsed.fragment
            path = parsed.path
            saved_links.append(path)
            _, redirect = await get(browser, path, expected=302)
            form_path = redirect["Location"]
            assert form_path.startswith("/reset/") and form_path.endswith("/set-password/")
            body, _ = await get(browser, form_path)
            new_password = secrets.token_urlsafe(32)
            await post(browser, form_path, {"new_password1": new_password, "new_password2": new_password}, expected=403)
            _, completed = await post(browser, form_path, {"csrfmiddlewaretoken": csrf(body),
                "new_password1": new_password, "new_password2": new_password})
            assert completed["Location"] == "/reset/complete/"
            invalid, _ = await get(browser, path)
            assert 'name="new_password1"' not in invalid
            await sign_in(browser, current_password, expected=200)
            await get(browser, "/account/", expected=302)
            await sign_in(browser, new_password)
            await get(browser, "/account/")
            current_password = new_password
            report["languages"].append({"language": language, "email_received": True, "subject_and_body_localized": True,
                "https_link_correct_origin": True, "password_changed": True, "old_password_rejected": True,
                "new_password_accepted": True, "token_reuse_denied": True, "csrf_enforced": True})

        await get(original_session, "/account/", expected=302)
        report["old_session_invalidated"] = True
        anonymous = await client("en")
        for old_path in saved_links:
            body, _ = await get(anonymous, old_path)
            assert 'name="new_password1"' not in body
        body, _ = await get(anonymous, "/password-reset/")
        _, unknown_headers = await post(anonymous, "/password-reset/", {"csrfmiddlewaretoken": csrf(body), "email": "unknown-smtp@example.test"})
        assert unknown_headers["Location"] == known_headers["Location"]
        assert (await probe("mailbox"))["count"] == count
        report["unknown_account_same_redirect_no_email"] = True
        report["messages_received"] = count
        report["reset_timeout_seconds"] = 3600
        report["reset_links_and_passwords_in_report"] = False
        report["passed"] = True

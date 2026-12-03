"""Inspect private trial mail and exercise real SMTP without exposing links in reports."""
import contextlib
import base64
import json
import os
from pathlib import Path
import secrets
import smtplib
import ssl
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import django
django.setup()
from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend


def guard():
    if (os.environ.get("DARS_SMTP_TRIAL") != "1" or not Path("/.dockerenv").exists() or settings.DEBUG
            or settings.DATABASES["default"]["HOST"] != "db" or settings.DATABASES["default"]["NAME"] != "dars"
            or settings.CSRF_TRUSTED_ORIGINS != ["https://localhost:8871"]
            or settings.EMAIL_HOST != "mailpit" or settings.EMAIL_PORT != 1025
            or settings.EMAIL_BACKEND != "django.core.mail.backends.smtp.EmailBackend"
            or settings.DEFAULT_FROM_EMAIL != "noreply@dars.example.test"
            or not settings.EMAIL_USE_TLS or settings.EMAIL_USE_SSL):
        raise RuntimeError("SMTP probe requires the isolated local installation trial")


def api(path, host="mailpit"):
    with urllib.request.urlopen("http://" + host + ":8025/api/v1/" + path, timeout=10) as response:
        return json.load(response)


def mailbox():
    guard()
    listing = api("messages")
    messages = listing["messages"]
    newest = api("message/" + messages[0]["ID"]) if messages else None
    # Captured only in verifier memory; contains a reset token, never publish this object.
    return {"count": listing["total"], "newest": newest}


def transport():
    guard()
    start = api("messages")["total"]
    results = {}
    backend = EmailBackend()
    try:
        assert backend.open()
        results["authenticated_tls"] = {"version": backend.connection.sock.version(),
            "cipher": backend.connection.sock.cipher()[0], "certificate_required": backend.ssl_context.verify_mode == ssl.CERT_REQUIRED,
            "hostname_checked": backend.ssl_context.check_hostname}
    finally:
        backend.close()

    def rejected(name, connection, expected):
        try:
            connection.open()
        except expected as exc:
            results[name] = {"rejected": True, "error_type": type(exc).__name__}
        else:
            raise AssertionError("Unsafe SMTP connection accepted: " + name)
        finally:
            with contextlib.suppress(smtplib.SMTPException, OSError):
                connection.close()

    rejected("wrong_password", EmailBackend(password=secrets.token_urlsafe(32)), smtplib.SMTPAuthenticationError)
    rejected("wrong_certificate_hostname", EmailBackend(host="mailpit-wrong"), ssl.SSLCertVerificationError)
    untrusted = EmailBackend()
    untrusted.ssl_context = ssl.create_default_context(cafile="/etc/ssl/certs/ca-certificates.crt")
    rejected("untrusted_certificate", untrusted, ssl.SSLCertVerificationError)
    rejected("server_without_starttls", EmailBackend(host="mailpit-plain"), smtplib.SMTPNotSupportedError)
    with smtplib.SMTP("mailpit", 1025, timeout=10) as plain:
        plain.ehlo()
        # Advertising AUTH is not the same as accepting it before STARTTLS.
        # Use dummy values here; never put the real credential on a plain socket.
        code, _ = plain.docmd("AUTH", "PLAIN " + base64.b64encode(b"\0probe\0not-a-password").decode())
        assert code in {530, 538}
        results["plaintext_authentication"] = {"rejected": True, "status": code}
        try:
            plain.sendmail("noreply@dars.example.test", ["installation-learner@example.test"], "Subject: blocked\r\n\r\nNo TLS")
        except smtplib.SMTPSenderRefused as exc:
            assert exc.smtp_code in {530, 538}
            results["plaintext_message"] = {"rejected": True, "status": exc.smtp_code}
        else:
            raise AssertionError("Plaintext message accepted")
    assert api("messages")["total"] == start and api("messages", host="mailpit-plain")["total"] == 0
    results["negative_checks_added_no_messages"] = True
    results["local_email_files"] = len(list(Path(settings.EMAIL_FILE_PATH).glob("*")))
    assert results["local_email_files"] == 0
    return results


if __name__ == "__main__":
    if sys.argv[1:] == ["mailbox"]:
        result = mailbox()
    elif sys.argv[1:] == ["transport"]:
        result = transport()
    else:
        raise ValueError("Unknown SMTP trial action")
    print(json.dumps(result, ensure_ascii=False))

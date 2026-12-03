"""Render immutable plain-text agreement templates, shaping Arabic after wrapping."""
import io
import re
from pathlib import Path
from string import Template

import arabic_reshaper
from bidi.algorithm import get_display
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

TOKENS = {"reference", "teacher_name", "teacher_email", "teacher_address", "teacher_country", "rate", "currency", "lesson_minutes", "starts_on", "ends_on", "issued_on"}


def validate_template(body):
    template = Template(body)
    if not template.is_valid() or set(template.get_identifiers()) - TOKENS:
        raise ValidationError(_("Use only the supported agreement template placeholders."))


def setup_fonts():
    folder = Path(settings.BASE_DIR) / "assets" / "fonts"
    for name, filename in (("DarsLatin", "NotoSans-Regular.ttf"), ("DarsArabic", "NotoNaskhArabic-Regular.ttf")):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(folder / filename)))


def visual(text):
    if not re.search(r"[\u0600-\u06ff]", text):
        return text
    # Keep ISO dates, UUIDs, email and Latin runs intact inside an RTL paragraph.
    protected = re.sub(r"[A-Za-z0-9][A-Za-z0-9@._:/+\-]*(?:[ \t]+[A-Za-z0-9][A-Za-z0-9@._:/+\-]*)*", lambda match: "\u202a" + match.group() + "\u202c", text)
    return get_display(arabic_reshaper.reshape(protected))


def text_runs(text):
    runs = []
    for char in text:
        font = "DarsArabic" if re.match(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]", char) else "DarsLatin"
        if runs and runs[-1][0] == font:
            runs[-1] = (font, runs[-1][1] + char)
        else:
            runs.append((font, char))
    return runs


def text_width(text, size):
    return sum(pdfmetrics.stringWidth(run, font, size) for font, run in text_runs(visual(text)))


def wrap_line(text, width, size):
    text = "".join(c for c in text if c == "\t" or ord(c) >= 32)
    result, line = [], ""
    for word in text.split():
        candidate = (line + " " + word).strip()
        if text_width(candidate, size) <= width:
            line = candidate
            continue
        if line:
            result.append(line)
            line = ""
        for char in word:
            candidate = line + char
            if line and text_width(candidate, size) > width:
                result.append(line)
                line = char
            else:
                line = candidate
    if line:
        result.append(line)
    return result or [""]


def render_contract(contract):
    setup_fonts()
    language = contract.template_snapshot["language"]
    ar = language == "ar"
    snapshot = contract.teacher_snapshot
    payload = {
        "reference": str(contract.pk), "teacher_name": snapshot["legal_name"], "teacher_email": snapshot["email"],
        "teacher_address": snapshot["address"], "teacher_country": snapshot["country"],
        "rate": f"{contract.rate_per_lesson:.3f}" if contract.currency == "OMR" else f"{contract.rate_per_lesson:.2f}",
        "currency": contract.currency, "lesson_minutes": str(contract.lesson_minutes),
        "starts_on": contract.starts_on.isoformat(), "ends_on": contract.ends_on.isoformat() if contract.ends_on else ("غير محدد" if ar else "Open-ended"),
        "issued_on": snapshot["issued_on"],
    }
    body = Template(contract.template_snapshot["body"]).substitute(payload)
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream, pagesize=A4, invariant=1)
    pdf.setTitle(contract.template_snapshot["title"])
    pdf.setAuthor("Dars")
    page_width, page_height = A4
    margin, y, page = 52, 0, 0

    def new_page():
        nonlocal y, page
        if page:
            pdf.showPage()
        page += 1
        if page > 8:
            raise ValidationError(_("The agreement is too long. Shorten the template or details."))
        pdf.setFillColor(colors.HexColor("#183e37"))
        pdf.setFont("DarsLatin", 24)
        pdf.drawString(margin, page_height - 58, "Dars")
        pdf.setFont("DarsLatin", 8)
        pdf.setFillColor(colors.HexColor("#71806f"))
        pdf.drawRightString(page_width - margin, 30, f"{page:02d} / {str(contract.pk)[:8]}")
        y = page_height - 105

    def draw(text, size=11, spacing=19):
        nonlocal y
        for line in wrap_line(text, page_width - 2 * margin, size):
            if y < 64:
                new_page()
            pdf.setFillColor(colors.HexColor("#263d35"))
            text = pdf.beginText(page_width - margin - text_width(line, size) if ar else margin, y)
            for font, run in text_runs(visual(line)):
                text.setFont(font, size)
                text.textOut(run)
            pdf.drawText(text)
            y -= spacing

    new_page()
    draw(contract.template_snapshot["title"], 19, 28)
    y -= 10
    for paragraph in body.splitlines():
        if paragraph.strip():
            draw(paragraph)
        else:
            y -= 10
    pdf.save()
    return stream.getvalue()

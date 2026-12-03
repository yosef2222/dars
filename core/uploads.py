import hashlib
import io
import warnings
from dataclasses import dataclass
from pathlib import PurePosixPath

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.utils.translation import gettext_lazy as _
from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader

MAX_BYTES = 10 * 1024 * 1024


@dataclass
class CheckedUpload:
    file: ContentFile
    original_name: str
    content_type: str
    size: int
    digest: str


def check_upload(upload, pdf_only=False):
    if not upload or upload.size == 0 or upload.size > MAX_BYTES:
        raise ValidationError(_("Choose a non-empty file up to 10 MB."))
    name = PurePosixPath(upload.name.replace("\\", "/")).name[:160]
    suffix = name.rsplit(".", 1)[-1].lower()
    data = upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValidationError(_("Choose a non-empty file up to 10 MB."))
    content_type = "application/pdf"
    if suffix == "pdf" and data.startswith(b"%PDF-"):
        try:
            reader = PdfReader(io.BytesIO(data), strict=True)
            if reader.is_encrypted or not 1 <= len(reader.pages) <= 40:
                raise ValueError
            root = reader.trailer["/Root"]
            if any(key in root for key in ("/OpenAction", "/AA")):
                raise ValueError
            names = root.get("/Names", {})
            names = names.get_object() if hasattr(names, "get_object") else names
            if "/JavaScript" in names or "/EmbeddedFiles" in names:
                raise ValueError
            # Validate all referenced objects and reject active actions anywhere.
            objects = getattr(reader, "xref", {})
            visited = 0
            from pypdf.generic import IndirectObject
            references = [(number, generation) for generation, offsets in objects.items() if generation != 65535 for number in offsets]
            references.extend((number, 0) for number in getattr(reader, "xref_objStm", {}))
            for number, generation in references:
                stack = [(reader.get_object(IndirectObject(number, generation, reader)), 0)]
                while stack:
                    obj, depth = stack.pop()
                    visited += 1
                    if visited > 30000 or depth > 30:
                        raise ValueError
                    if isinstance(obj, dict):
                        if any(key in obj for key in ("/JS", "/JavaScript", "/AA", "/OpenAction", "/EmbeddedFiles")) or obj.get("/S") in ("/Launch", "/JavaScript", "/SubmitForm", "/ImportData", "/GoToR"):
                            raise ValueError
                        stack.extend((item, depth + 1) for item in obj.values() if not isinstance(item, IndirectObject))
                    elif isinstance(obj, (list, tuple)):
                        stack.extend((item, depth + 1) for item in obj if not isinstance(item, IndirectObject))
        except Exception as exc:
            raise ValidationError(_("Use an unencrypted PDF without scripts or attachments, with at most 40 pages.")) from exc
    elif suffix in ("png", "jpg", "jpeg") and not pdf_only:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(data)) as image:
                    if image.format not in ("PNG", "JPEG") or image.width * image.height > 20_000_000:
                        raise ValueError
                    image.load()
                    output = io.BytesIO()
                    image.convert("RGB").save(output, format="JPEG", quality=90)
                    data = output.getvalue()
                    suffix, content_type = "jpg", "image/jpeg"
        except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ValidationError(_("Use a valid JPEG or PNG image up to 20 megapixels.")) from exc
        if len(data) > MAX_BYTES:
            raise ValidationError(_("Choose a non-empty file up to 10 MB."))
    else:
        raise ValidationError(_("Allowed formats: PDF, JPEG and PNG. A signed agreement must be a PDF."))
    return CheckedUpload(ContentFile(data, name=f"upload.{suffix}"), name, content_type, len(data), hashlib.sha256(data).hexdigest())

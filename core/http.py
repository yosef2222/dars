from django.core.exceptions import PermissionDenied
from django.http import FileResponse

from accounts.roles import has_role
from .audit import record


def require_reviewer(user):
    if not has_role(user, "administrator"):
        raise PermissionDenied


def private_download(request, obj, field, filename, content_type):
    response = FileResponse(field.open("rb"), as_attachment=True, filename=filename, content_type=content_type)
    response["Cache-Control"] = "private, no-store"
    response["Content-Security-Policy"] = "sandbox"
    response["X-Content-Type-Options"] = "nosniff"
    record(request.user, "private_file_downloaded", obj)
    return response

import re
import uuid
from asgiref.sync import sync_to_async

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST, require_safe

from classroom.views import no_store
from scheduling.models import Booking
from .models import AudioRecording
from .services import decide, history_for, state_label, status_for


def permitted_history(user, booking_id):
    try:
        return history_for(user, booking_id)
    except (PermissionDenied, Booking.DoesNotExist):
        raise Http404 from None


@login_required
@require_safe
def status(request, booking_id):
    permitted_history(request.user, booking_id)
    return no_store(JsonResponse(status_for(request.user, booking_id)))


@login_required
@require_POST
def action(request, booking_id):
    permitted_history(request.user, booking_id)
    try:
        expected = request.POST.get("recording_id") or None
        if expected:
            expected = uuid.UUID(expected)
        choice = request.POST.get("action", "")
        if choice == "agree" and request.POST.get("agree") != "yes":
            raise ValidationError(_("Confirm the consent checkbox before allowing recording."))
        decide(request.user, booking_id, choice, expected)
    except (ValidationError, ValueError) as error:
        return no_store(JsonResponse({"error": "; ".join(error.messages) if isinstance(error, ValidationError) else str(_("Invalid recording request."))}, status=409))
    except PermissionDenied:
        raise Http404 from None
    return no_store(JsonResponse(status_for(request.user, booking_id)))


@login_required
@require_safe
def history(request, booking_id):
    booking, items = permitted_history(request.user, booking_id)
    entries = [{"item": item, "label": state_label("expired" if item.status == "ready" and item.expires_at <= timezone.now() else item.status),
        "playable": item.status == "ready" and item.expires_at > timezone.now(), "seconds": round(item.samples / 16000, 1),
        "incomplete": not item.student_samples or not item.teacher_samples} for item in items]
    response = render(request, "recordings/history.html", {"booking": booking, "entries": entries})
    response["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; media-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    return no_store(response)


@login_required
@require_safe
def audio(request, booking_id, recording_id):
    _, items = permitted_history(request.user, booking_id)
    item = items.filter(pk=recording_id, status="ready", expires_at__gt=timezone.now()).first()
    if item is None or not item.file:
        raise Http404
    try:
        total = item.file.size
    except (FileNotFoundError, OSError):
        raise Http404 from None
    begin, end, partial = 0, total - 1, False
    if request.headers.get("Range"):
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers["Range"]) if len(request.headers["Range"]) <= 128 else None
        valid = bool(match and any(match.groups()))
        if valid:
            first, last = match.groups()
            if first:
                begin = int(first)
                end = min(int(last), total - 1) if last else total - 1
            else:
                begin = max(0, total - int(last))
            valid = 0 <= begin <= end < total
        if not valid:
            response = HttpResponse(status=416)
            response["Content-Range"] = f"bytes */{total}"
            return no_store(response)
        partial = True

    async def chunks():
        # ASGI must not collect a synchronous file iterator into memory.
        content = await sync_to_async(item.file.open)("rb")
        try:
            await sync_to_async(content.seek)(begin)
            remaining = end - begin + 1
            while remaining:
                block = await sync_to_async(content.read)(min(65536, remaining))
                if not block:
                    break
                remaining -= len(block)
                yield block
        finally:
            await sync_to_async(content.close)()

    response = HttpResponse(content_type="audio/wav", status=206 if partial else 200) if request.method == "HEAD" else StreamingHttpResponse(chunks(), content_type="audio/wav", status=206 if partial else 200)
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    response["Accept-Ranges"] = "bytes"
    response["Content-Length"] = str(end - begin + 1)
    if partial:
        response["Content-Range"] = f"bytes {begin}-{end}/{total}"
    response["Content-Disposition"] = ("attachment" if request.GET.get("download") == "1" else "inline") + f'; filename="lesson-{item.pk}.wav"'
    return no_store(response)

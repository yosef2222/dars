from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from scheduling.models import Booking
from . import provider
from .models import Classroom
from .security import classroom_policy
from .services import access_problem, entry_window, issue_access, participant_booking


def own_booking(request, booking_id):
    try:
        return participant_booking(request.user, booking_id)
    except (Booking.DoesNotExist, PermissionDenied):
        raise Http404 from None


def no_store(response):
    response["Cache-Control"] = "private, no-store"
    response["Pragma"] = "no-cache"
    # Same-origin forms (language/logout) retain a valid Origin for CSRF checks.
    # Participant tokens are never placed in page URLs or links.
    response["Referrer-Policy"] = "same-origin"
    return response


@login_required
def classroom(request, booking_id):
    from recordings.services import POLICY_TEXT
    booking = own_booking(request, booking_id)
    opens, closes = entry_window(booking)
    config = {
        "recording": {"statusUrl": reverse("recording_status", args=[booking.pk]), "actionUrl": reverse("recording_action", args=[booking.pk]), "labels": {
            "none": _("No recording requested"), "you": _("You"), "other": _("Other participant"), "agreed": _("Agreed"), "waiting": _("Not agreed"),
            "unavailable": _("Recording status is unavailable. Recording may still be active; try stopping it or leave the call."),
        }},
        "accessUrl": reverse("classroom_access", args=[booking.pk]), "statusUrl": reverse("classroom_status", args=[booking.pk]),
        "board": {"path": f"/ws/classroom/{booking.pk}/board/", "labels": {
            "join": _("Join the classroom to use the board."), "connecting": _("Connecting the board…"),
            "saved": _("Board saved and connected"), "saving": _("Sharing your changes…"),
            "offline": _("The board is offline. Leave and rejoin the classroom to reconnect."),
            "denied": _("Board access has ended. Check the lesson status."),
            "invalid": _("This board action could not be saved. Try a shorter stroke or note."),
            "conflict": _("The board changed before this action. Review it and try again."),
            "limit": _("The board limit was reached. Undo an item or ask the teacher to clear the board."),
            "exhausted": _("This board has reached its change limit. No further changes can be saved for this lesson."),
            "busy": _("Please wait for your earlier changes to be saved before drawing again."),
        }},
        "selfIdentity": provider.identity_for(booking.pk, request.user.pk),
        "participants": {provider.identity_for(booking.pk, booking.student_id): booking.student.full_name, provider.identity_for(booking.pk, booking.teacher_id): booking.credit.order.teacher_name},
        "labels": {"connecting": _("Connecting…"), "connected": _("Connected"), "reconnecting": _("Reconnecting…"), "disconnected": _("Disconnected"), "waiting": _("Waiting for the other participant"),
            "joinError": _("Unable to connect. Check your connection and try again."), "deviceError": _("Could not use this device. Check browser permissions or choose another device."),
            "cameraOn": _("Turn camera on"), "cameraOff": _("Turn camera off"), "micOn": _("Turn microphone on"), "micOff": _("Turn microphone off"),
            "closed": _("The classroom is closed."), "unknown": _("Participant"), "sound": _("Enable sound"), "offline": _("Connection check failed. Rejoin when the service is available."),
            "you": _("You"), "cameraDisabled": _("Camera is off"), "permissionDenied": _("Camera or microphone permission was denied."), "left": _("You have left the classroom.")},
    }
    response = render(request, "classroom/room.html", {"booking": booking, "opens_at": opens, "closes_at": closes, "classroom_config": config, "problem": access_problem(booking), "recording_policy": _(POLICY_TEXT)})
    response["Permissions-Policy"] = "camera=(self), microphone=(self), display-capture=()"
    # No external scripts or analytics run on a page holding a participant token.
    response["Content-Security-Policy"] = classroom_policy(request)
    return no_store(response)


@login_required
@require_POST
def access(request, booking_id):
    own_booking(request, booking_id)
    try:
        result = issue_access(request.user, booking_id)
    except ValidationError as exc:
        return no_store(JsonResponse({"error": "; ".join(exc.messages)}, status=409))
    except PermissionDenied:
        raise Http404 from None
    return no_store(JsonResponse(result))


@login_required
def status(request, booking_id):
    booking = own_booking(request, booking_id)
    problem = access_problem(booking)
    room = Classroom.objects.filter(booking=booking).first()
    if room and room.status in {"closing", "closed"}:
        problem = _("The classroom is closed.")
    return no_store(JsonResponse({"allowed": problem is None, "message": str(problem) if problem else "", "closes_at": entry_window(booking)[1].isoformat()}))

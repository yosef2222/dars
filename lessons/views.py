import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_http_methods

from accounts.roles import has_role
from scheduling.models import Booking
from scheduling.services import require_teacher
from .forms import CorrectionForm, DecisionForm
from .models import AccrualAdjustment, Outcome, TeacherAccrual
from .corrections import can_correct, correct, correction_plan
from .ledger import booking_balance, earnings_totals
from .presence import receive
from .services import act, can_read, require_support, support_queue


@login_required
@never_cache
def detail(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related("student", "teacher", "credit__order"), pk=booking_id)
    if not can_read(request.user, booking):
        raise Http404
    outcome = Outcome.objects.filter(booking=booking).first()
    revision = outcome.revision if outcome else 0
    form = DecisionForm(initial={"revision": revision})
    if request.method == "POST":
        form = DecisionForm(request.POST)
        if form.is_valid():
            try:
                act(request.user, booking.pk, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Your decision has been recorded."))
                return redirect("lesson_result", booking_id=booking.pk)
    ended = booking.ends_at <= timezone.now()
    open_case = booking.status == "confirmed" and (not outcome or outcome.status != "resolved")
    staff = has_role(request.user, "support", "administrator")
    return render(request, "lessons/detail.html", {"booking": booking, "outcome": outcome, "form": form,
        "revision": revision, "zone": timezone.get_current_timezone_name(),
        "can_propose": open_case and ended and request.user.pk == booking.teacher_id and (not outcome or outcome.status == "pending"),
        "can_confirm": open_case and ended and request.user.pk == booking.student_id and outcome and outcome.status == "proposed",
        "can_dispute": open_case and ended and (not outcome or not outcome.events.filter(action="dispute").exists()) and not staff,
        "can_resolve": open_case and staff and (ended or booking.cancellation_requested_at),
        "events": outcome.events.select_related("actor") if outcome else [],
        "presence": Paginator(booking.presence_events.select_related("participant"), 40).get_page(request.GET.get("page")),
        "is_result_staff": staff, "can_correct_result": outcome and outcome.status == "resolved" and can_correct(request.user, booking),
        "corrections": outcome.corrections.select_related("actor") if outcome else [],
        "teacher_balance": booking_balance(booking.pk) if staff or request.user.pk == booking.teacher_id else None})


@login_required
@never_cache
def queue(request):
    require_support(request.user)
    settled = request.GET.get("view") == "settled"
    cases = Booking.objects.filter(outcome__status="resolved").select_related("student", "teacher", "outcome", "credit__order").order_by("-outcome__resolved_at", "pk") if settled else support_queue()
    return render(request, "lessons/queue.html", {"cases": Paginator(cases, 30).get_page(request.GET.get("page")), "zone": timezone.get_current_timezone_name(), "settled": settled})


@login_required
@never_cache
def earnings(request):
    require_teacher(request.user)
    accruals = TeacherAccrual.objects.filter(teacher=request.user).select_related("booking__student", "booking__outcome")
    adjustments = AccrualAdjustment.objects.filter(teacher=request.user).select_related("correction__outcome__booking__student")
    return render(request, "lessons/earnings.html", {"totals": earnings_totals(request.user), "accruals": Paginator(accruals, 30).get_page(request.GET.get("page")),
        "adjustments": Paginator(adjustments, 30).get_page(request.GET.get("adjustments_page")), "zone": timezone.get_current_timezone_name()})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def correct_result(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related("student", "teacher", "credit__order"), pk=booking_id)
    if not can_correct(request.user, booking):
        raise PermissionDenied
    outcome = Outcome.objects.filter(booking=booking, status="resolved").first()
    if outcome is None:
        raise Http404
    form = CorrectionForm(request.POST if request.method == "POST" else None,
        initial={"revision": outcome.revision, "request_token": uuid.uuid4()})
    preview = None
    if request.method == "POST" and form.is_valid():
        try:
            if request.POST.get("stage") == "confirm":
                if not form.cleaned_data["acknowledge"]:
                    raise ValidationError(_("Confirm the correction after reviewing its effects."))
                values = {key: value for key, value in form.cleaned_data.items() if key != "acknowledge"}
                correct(request.user, booking.pk, **values)
                messages.success(request, _("The lesson correction has been recorded."))
                return redirect("lesson_result", booking_id=booking.pk)
            if form.cleaned_data["revision"] != outcome.revision:
                raise ValidationError(_("The result changed. Refresh the page before deciding."))
            preview = correction_plan(booking, outcome, booking.credit, booking.credit.order, form.cleaned_data["result"])
        except ValidationError as exc:
            form.add_error(None, exc)
    return render(request, "lessons/correct.html", {"booking": booking, "outcome": outcome, "form": form, "preview": preview,
        "teacher_balance": booking_balance(booking.pk), "zone": timezone.get_current_timezone_name()})


@csrf_exempt
@require_POST
def webhook(request):
    if request.content_type != "application/webhook+json" or int(request.META.get("CONTENT_LENGTH") or 0) > 65536:
        return HttpResponse(status=413)
    try:
        receive(request.body, request.headers.get("Authorization", ""))
    except Exception as exc:
        # Do not log bearer tokens, raw bodies or participant metadata.
        import logging
        logging.getLogger(__name__).warning("Video webhook rejected (%s)", type(exc).__name__)
        from django.db import DatabaseError
        if isinstance(exc, DatabaseError):
            return HttpResponse(status=503)
        return HttpResponse(status=400)
    return HttpResponse(status=204)


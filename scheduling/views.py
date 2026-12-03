import uuid
from datetime import timedelta
from itertools import groupby

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Subquery
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .forms import AvailabilityForm, BookingForm, CancellationForm
from .models import AvailabilitySlot, Booking, BookingStatus
from .services import book_slot, cancel_booking, managed_credits, publish_slot, require_teacher, visible_bookings, withdraw_slot


@login_required
def schedule(request):
    upcoming = visible_bookings(request.user).filter(ends_at__gte=timezone.now()).order_by("starts_at", "pk")
    page = Paginator(upcoming, 50).get_page(request.GET.get("page"))
    bookings = list(page)
    days = [{"date": day, "bookings": list(items)} for day, items in groupby(bookings, lambda booking: timezone.localtime(booking.starts_at).date())]
    history = Paginator(visible_bookings(request.user).filter(ends_at__lt=timezone.now()).order_by("-starts_at", "pk"), 20).get_page(request.GET.get("history_page"))
    return render(request, "scheduling/list.html", {"days": days, "page_obj": page, "history": history, "upcoming_count": upcoming.filter(status="confirmed").count(), "zone": timezone.get_current_timezone_name()})


@login_required
def availability(request):
    require_teacher(request.user)
    form = AvailabilityForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            publish_slot(request.user, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Your available time has been published."))
            return redirect("teacher_availability")
    booked = Booking.objects.filter(slot_id=OuterRef("pk"), status=BookingStatus.CONFIRMED)
    slots = Paginator(AvailabilitySlot.objects.filter(teacher=request.user, starts_at__gt=timezone.now(), withdrawn_at__isnull=True).annotate(is_booked=Exists(booked), booking_id=Subquery(booked.values("pk")[:1])).order_by("starts_at", "pk"), 50).get_page(request.GET.get("page"))
    return render(request, "scheduling/availability.html", {"form": form, "slots": slots, "zone": timezone.get_current_timezone_name()})


@login_required
@require_POST
def withdraw(request, slot_id):
    require_teacher(request.user)
    get_object_or_404(AvailabilitySlot, pk=slot_id, teacher=request.user)
    try:
        withdraw_slot(request.user, slot_id)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(request, _("This time is no longer offered for booking."))
    return redirect("teacher_availability")


@login_required
def choose_time(request, credit_id):
    credit = get_object_or_404(managed_credits(request.user), pk=credit_id)
    if request.method == "POST":
        # A repeated form must still resolve after its slot disappears from free choices.
        try:
            token = uuid.UUID(request.POST.get("request_token", ""))
            slot_id = uuid.UUID(request.POST.get("slot", ""))
        except (ValueError, TypeError, AttributeError):
            pass
        else:
            previous = Booking.objects.filter(request_token=token, slot_id=slot_id, credit=credit, booked_by=request.user).first()
            if previous:
                return redirect("booking_detail", booking_id=previous.pk)
    form = BookingForm(request.POST or None, credit=credit, initial={"request_token": uuid.uuid4()})
    if request.method == "POST" and form.is_valid():
        try:
            booking = book_slot(request.user, credit.pk, form.cleaned_data["slot"].pk, form.cleaned_data["request_token"])
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Your lesson has been booked."))
            return redirect("booking_detail", booking_id=booking.pk)
    return render(request, "scheduling/book.html", {"credit": credit, "form": form, "slot_count": form.fields["slot"].queryset.count(), "zone": timezone.get_current_timezone_name()})


def detail_context(request, booking, form=None):
    before_start = booking.starts_at > timezone.now()
    return {"booking": booking, "zone": timezone.get_current_timezone_name(), "form": form or CancellationForm(),
        "can_cancel": booking.status == BookingStatus.CONFIRMED and before_start and (request.user.pk == booking.teacher_id or booking.cancellation_requested_at is None),
        "late_cancellation": request.user.pk != booking.teacher_id and timezone.now() > booking.starts_at - timedelta(hours=settings.BOOKING_EARLY_CANCEL_HOURS),
        "events": booking.events.select_related("actor")}


@login_required
def detail(request, booking_id):
    booking = get_object_or_404(visible_bookings(request.user), pk=booking_id)
    return render(request, "scheduling/detail.html", detail_context(request, booking))


@login_required
@require_POST
def cancel(request, booking_id):
    booking = get_object_or_404(visible_bookings(request.user), pk=booking_id)
    form = CancellationForm(request.POST)
    if form.is_valid():
        try:
            booking = cancel_booking(request.user, booking.pk, form.cleaned_data["reason"])
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.info(request, _("Your cancellation request has been recorded. The lesson remains reserved pending review.") if booking.status == BookingStatus.CONFIRMED else _("The booking was cancelled and the lesson credit is available again."))
            return redirect("booking_detail", booking_id=booking.pk)
    return render(request, "scheduling/detail.html", detail_context(request, booking, form))

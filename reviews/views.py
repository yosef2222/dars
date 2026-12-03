from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.roles import has_role
from core.http import require_reviewer
from lessons.services import require_support
from scheduling.models import Booking
from scheduling.services import require_teacher
from .forms import ModerationForm, ReportForm, ReportResponseForm, ReviewForm
from .models import Review, ReviewReport, ReviewStatus
from .services import can_report, eligible_bookings, is_eligible, moderate, report, resolve_report, submit


@login_required
@never_cache
def mine(request):
    if not request.user.is_active or not request.user.groups.filter(name="student").exists():
        raise PermissionDenied
    return render(request, "reviews/mine.html", {"bookings": Paginator(eligible_bookings(request.user).order_by("-ends_at", "pk"), 20).get_page(request.GET.get("page"))})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def write(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related("teacher__teaching_application", "credit__order", "outcome"), pk=booking_id, student=request.user)
    if not request.user.groups.filter(name="student").exists():
        raise PermissionDenied
    review = Review.objects.filter(booking=booking).first()
    form = ReviewForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            submit(request.user, booking.pk, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Your review was submitted for moderation."))
            return redirect("write_review", booking_id=booking.pk)
    return render(request, "reviews/write.html", {"booking": booking, "review": review, "form": form,
        "eligible": is_eligible(booking), "events": review.events.select_related("actor") if review else []})


@login_required
@never_cache
def received(request):
    require_teacher(request.user)
    return render(request, "reviews/received.html", {"reviews": Paginator(Review.objects.filter(teacher=request.user).select_related("booking__credit__order"), 20).get_page(request.GET.get("page"))})


@login_required
@never_cache
def moderation_queue(request):
    require_reviewer(request.user)
    status = request.GET.get("status", "pending")
    if status not in ReviewStatus.values:
        raise Http404
    return render(request, "reviews/moderation_queue.html", {"reviews": Paginator(Review.objects.filter(status=status).select_related("teacher__teaching_application"), 30).get_page(request.GET.get("page")), "statuses": ReviewStatus.choices, "selected_status": status})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def moderation_detail(request, review_id):
    require_reviewer(request.user)
    review = get_object_or_404(Review.objects.select_related("teacher__teaching_application"), pk=review_id)
    form = ModerationForm(request.POST if request.method == "POST" else None, initial={"revision": review.revision})
    if request.method == "POST" and form.is_valid():
        try:
            moderate(request.user, review.pk, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("The publication decision was saved."))
            return redirect("review_moderation_detail", review_id=review.pk)
    return render(request, "reviews/moderation_detail.html", {"review": review, "form": form,
        "events": review.events.select_related("actor"), "reports": review.reports.select_related("reporter")})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def report_review(request, review_id):
    review = get_object_or_404(Review, pk=review_id)
    if not can_report(request.user, review):
        raise Http404
    item = ReviewReport.objects.filter(review=review, reporter=request.user).first()
    form = ReportForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            item = report(request.user, review.pk, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("review_report_detail", report_id=item.pk)
    if item:
        return redirect("review_report_detail", report_id=item.pk)
    return render(request, "reviews/report.html", {"review": review, "form": form})


@login_required
@never_cache
def report_queue(request):
    require_support(request.user)
    status = request.GET.get("status", "open")
    if status not in {"open", "resolved"}:
        raise Http404
    return render(request, "reviews/report_queue.html", {"reports": Paginator(ReviewReport.objects.filter(status=status).select_related("review", "reporter"), 30).get_page(request.GET.get("page")), "selected_status": status})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def report_detail(request, report_id):
    item = get_object_or_404(ReviewReport.objects.select_related("review", "reporter"), pk=report_id)
    staff = has_role(request.user, "support", "administrator")
    if request.user.pk != item.reporter_id and not staff:
        raise Http404
    form = ReportResponseForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        require_support(request.user)
        if form.is_valid():
            try:
                resolve_report(request.user, item.pk, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Your response was recorded."))
                return redirect("review_report_detail", report_id=item.pk)
    return render(request, "reviews/report_detail.html", {"report": item, "form": form, "can_respond": staff and item.status == "open"})

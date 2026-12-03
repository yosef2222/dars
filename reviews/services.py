from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Avg, Count, IntegerField, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import GuardianLink, User
from core.audit import record
from core.http import require_reviewer
from lessons.services import require_support
from payments.providers import require_demo
from scheduling.models import Booking
from scheduling.services import lock_people
from .models import Review, ReviewEvent, ReviewReport, ReviewStatus


def demo_visible():
    return settings.DEBUG and settings.PAYMENTS_MODE == "demo"


def public_reviews():
    query = published_eligible_reviews()
    return query if demo_visible() else query.filter(is_demo=False)


def published_eligible_reviews():
    return Review.objects.filter(status=ReviewStatus.PUBLISHED, booking__status="completed", booking__outcome__status="resolved",
        booking__outcome__final_result="completed", booking__credit__status="consumed", booking__credit__order__status="paid")


def with_ratings(offerings):
    # Subqueries avoid multiplying ratings by the number of teacher offerings.
    ratings = published_eligible_reviews().filter(teacher_id=OuterRef("teacher_id")).order_by()
    def group(demo):
        return ratings.filter(is_demo=demo).values("teacher_id").annotate(mean=Avg("rating"), count=Count("pk"))
    annotations = {"rating_average": Subquery(group(False).values("mean")[:1]),
        "rating_count": Coalesce(Subquery(group(False).values("count")[:1]), Value(0), output_field=IntegerField())}
    if demo_visible():
        annotations.update(demo_rating_average=Subquery(group(True).values("mean")[:1]),
            demo_rating_count=Coalesce(Subquery(group(True).values("count")[:1]), Value(0), output_field=IntegerField()))
    return offerings.annotate(**annotations)


def is_eligible(booking):
    return (booking.status == "completed" and booking.credit.status == "consumed" and booking.credit.order.status == "paid"
        and hasattr(booking, "outcome") and booking.outcome.status == "resolved" and booking.outcome.final_result == "completed")


def eligible_bookings(actor):
    return Booking.objects.filter(student=actor, status="completed", outcome__status="resolved", outcome__final_result="completed",
        credit__status="consumed", credit__order__status="paid").select_related("teacher__teaching_application", "credit__order", "review")


def bounded_text(value):
    value = value.strip() if isinstance(value, str) else ""
    if not value or len(value) > 2000:
        raise ValidationError(_("Write between 1 and 2000 characters."))
    return value


@transaction.atomic
def submit(actor, booking_id, rating, text):
    candidate = Booking.objects.get(pk=booking_id)
    if not actor.is_authenticated or actor.pk != candidate.student_id:
        raise PermissionDenied
    lock_people(actor.pk, candidate.teacher_id)
    actor = User.objects.get(pk=actor.pk)
    if not actor.is_active or not actor.groups.filter(name="student").exists():
        raise PermissionDenied
    booking = Booking.objects.select_for_update(of=("self",)).select_related("credit__order", "outcome").get(pk=booking_id)
    if booking.is_demo:
        require_demo()
    if not is_eligible(booking):
        raise ValidationError(_("You can review only your confirmed completed lessons."))
    if type(rating) is not int or not 1 <= rating <= 5:
        raise ValidationError(_("Choose a rating from 1 to 5."))
    text = bounded_text(text)
    existing = Review.objects.filter(booking=booking).first()
    if existing:
        if existing.rating == rating and existing.text == text:
            return existing
        raise ValidationError(_("You have already reviewed this lesson. Its rating and text cannot be replaced."))
    review = Review.objects.create(booking=booking, student=actor, teacher_id=booking.teacher_id, rating=rating, text=text, is_demo=booking.is_demo)
    ReviewEvent.objects.create(review=review, actor=actor, action="submitted", revision=0)
    record(actor, "lesson_review_submitted", review, rating=rating, is_demo=booking.is_demo)
    return review


def _lock_review(actor, review_id, *other_ids):
    if not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied
    candidate = Review.objects.get(pk=review_id)
    lock_people(actor.pk, candidate.student_id, candidate.teacher_id, *other_ids)
    actor = User.objects.get(pk=actor.pk)
    if not actor.is_active:
        raise PermissionDenied
    Booking.objects.select_for_update().get(pk=candidate.booking_id)
    review = Review.objects.select_for_update().get(pk=review_id)
    if review.is_demo:
        require_demo()
    return actor, review


@transaction.atomic
def moderate(actor, review_id, decision, revision, note):
    require_reviewer(actor)
    actor, review = _lock_review(actor, review_id)
    require_reviewer(actor)
    if actor.pk in (review.student_id, review.teacher_id) or GuardianLink.objects.filter(guardian=actor, student_id=review.student_id).exists():
        raise PermissionDenied
    if decision not in {ReviewStatus.PUBLISHED, ReviewStatus.HIDDEN}:
        raise ValidationError(_("Choose whether to publish or hide this review."))
    if decision == ReviewStatus.PUBLISHED and not is_eligible(review.booking):
        raise ValidationError(_("This lesson no longer qualifies for a public review."))
    note = bounded_text(note)
    if revision != review.revision:
        previous = review.events.order_by("-revision").first()
        if (revision == review.revision - 1 and previous and previous.actor_id == actor.pk
                and previous.action == decision and previous.note == note):
            return review
        raise ValidationError(_("This review changed. Refresh the page before deciding."))
    if review.status == decision:
        return review
    review.status = decision
    review.revision += 1
    review.save(update_fields=["status", "revision"])
    ReviewEvent.objects.create(review=review, actor=actor, action=decision, revision=review.revision, note=note)
    record(actor, "lesson_review_" + decision, review, revision=review.revision)
    return review


def can_report(actor, review):
    return actor.is_authenticated and actor.is_active and (public_reviews().filter(pk=review.pk).exists()
        or actor.pk in (review.student_id, review.teacher_id))


@transaction.atomic
def report(actor, review_id, reason):
    actor, review = _lock_review(actor, review_id)
    if not can_report(actor, review):
        raise PermissionDenied
    reason = bounded_text(reason)
    existing = ReviewReport.objects.filter(review=review, reporter=actor).first()
    if existing:
        return existing
    if actor.review_reports.filter(created_at__gte=timezone.now() - timedelta(days=1)).count() >= 5:
        raise ValidationError(_("You can submit up to five review reports in 24 hours."))
    item = ReviewReport.objects.create(review=review, reporter=actor, reason=reason)
    record(actor, "review_report_submitted", item)
    return item


@transaction.atomic
def resolve_report(actor, report_id, response):
    require_support(actor)
    candidate = ReviewReport.objects.select_related("review").get(pk=report_id)
    actor, review = _lock_review(actor, candidate.review_id, candidate.reporter_id)
    require_support(actor)
    if actor.pk in (review.student_id, review.teacher_id, candidate.reporter_id) or GuardianLink.objects.filter(guardian=actor, student_id=review.student_id).exists():
        raise PermissionDenied
    response = bounded_text(response)
    item = ReviewReport.objects.select_for_update().get(pk=report_id)
    if item.status == "resolved":
        if item.resolved_by_id == actor.pk and item.response == response:
            return item
        raise ValidationError(_("This report already has a response."))
    item.status, item.response, item.resolved_by, item.resolved_at = "resolved", response, actor, timezone.now()
    item.save(update_fields=["status", "response", "resolved_by", "resolved_at"])
    record(actor, "review_report_resolved", item)
    return item

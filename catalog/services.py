from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from contracts.forms import check_money
from contracts.services import current_contracts
from core.audit import record
from core.http import require_reviewer
from .models import TeacherOffering


def public_offerings():
    agreement = current_contracts().filter(teacher_id=OuterRef("teacher_id"), lesson_minutes=OuterRef("program__duration_minutes"), currency=OuterRef("currency"))
    return TeacherOffering.objects.filter(published=True, program__published=True, program__subject__published=True,
        teacher__is_active=True, teacher__teaching_application__status="approved",
        teacher__teaching_application__subjects=F("program__subject_id")).annotate(has_agreement=Exists(agreement)).filter(has_agreement=True).select_related("program__subject", "teacher__teaching_application").distinct()


@transaction.atomic
def save_offering(actor, data):
    require_reviewer(actor)
    teacher = User.objects.select_for_update().get(pk=data["teacher"].pk)
    program = data["program"]
    if not teacher.is_active or not hasattr(teacher, "teaching_application") or teacher.teaching_application.status != "approved":
        raise ValidationError(_("Choose a teacher with an approved application."))
    if not teacher.teaching_application.subjects.filter(pk=program.subject_id).exists():
        raise ValidationError(_("This subject is not included in the approved application."))
    if not program.published or not program.subject.published:
        raise ValidationError(_("Choose a published program and subject."))
    if not current_contracts(teacher.pk).filter(lesson_minutes=program.duration_minutes, currency=settings.PLATFORM_CURRENCY).exists():
        raise ValidationError(_("An active agreement must match this program's duration and currency."))
    price = check_money(data["price"], settings.PLATFORM_CURRENCY)
    offering, _created = TeacherOffering.objects.update_or_create(teacher=teacher, program=program, defaults={"price": price, "currency": settings.PLATFORM_CURRENCY, "published": data["published"]})
    record(actor, "catalog_offering_saved", offering)
    return offering

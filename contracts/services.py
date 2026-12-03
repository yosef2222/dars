import hashlib

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import TeacherProfile, User
from core.audit import record
from core.dates import market_today
from core.http import require_reviewer
from teachers.models import ApplicationStatus, TeacherApplication
from .forms import check_money
from .models import Contract, ContractStatus
from .rendering import render_contract


def current_contracts(teacher_id=None):
    query = Contract.objects.filter(status=ContractStatus.ACTIVE, starts_on__lte=market_today()).filter(Q(ends_on__isnull=True) | Q(ends_on__gte=market_today()))
    return query.filter(teacher_id=teacher_id) if teacher_id is not None else query


def locked_contract(contract_id):
    teacher_id = Contract.objects.values_list("teacher_id", flat=True).get(pk=contract_id)
    User.objects.select_for_update().get(pk=teacher_id)
    return Contract.objects.select_for_update().get(pk=contract_id)


@transaction.atomic
def generate_contract(actor, teacher_id, data):
    require_reviewer(actor)
    if actor.pk == teacher_id:
        raise PermissionDenied
    teacher = User.objects.select_for_update().get(pk=teacher_id)
    application = TeacherApplication.objects.select_for_update().get(teacher=teacher)
    if application.status != ApplicationStatus.APPROVED or not teacher.is_active:
        raise ValidationError(_("Approve the teacher application before generating an agreement."))
    template = data["template"]
    template.refresh_from_db()
    if not template.enabled:
        raise ValidationError(_("Choose an enabled agreement template."))
    rate = check_money(data["rate_per_lesson"], settings.PLATFORM_CURRENCY)
    if data.get("ends_on") and data["ends_on"] < data["starts_on"]:
        raise ValidationError(_("End date must not be before the start date."))
    revision = application.revisions.get(number=application.revision)
    snapshot = {key: revision.snapshot[key] for key in ("legal_name", "email", "address", "country")}
    snapshot["issued_on"] = market_today().isoformat()
    contract = Contract(teacher=teacher, application_revision=revision, template=template,
        template_snapshot={"code": template.code, "version": template.version, "title": template.title, "language": template.language, "body": template.body},
        teacher_snapshot=snapshot, rate_per_lesson=rate, currency=settings.PLATFORM_CURRENCY,
        lesson_minutes=data["lesson_minutes"], starts_on=data["starts_on"], ends_on=data.get("ends_on"), created_by=actor)
    contract.full_clean(exclude=["document", "document_sha256"])
    content = render_contract(contract)
    contract.document_sha256 = hashlib.sha256(content).hexdigest()
    try:
        contract.document.save("agreement.pdf", ContentFile(content), save=False)
        contract.save()
    except Exception:
        if contract.document.name:
            contract.document.storage.delete(contract.document.name)
        raise
    record(actor, "contract_generated", contract, template_version=template.version)
    return contract


@transaction.atomic
def agree_contract(actor, contract_id):
    contract = locked_contract(contract_id)
    if contract.teacher_id != actor.pk:
        raise PermissionDenied
    if contract.status != ContractStatus.GENERATED:
        raise ValidationError(_("This agreement has already been processed."))
    if contract.ends_on and contract.ends_on < market_today():
        raise ValidationError(_("This agreement has expired."))
    contract.status, contract.accepted_at = ContractStatus.ACCEPTED, timezone.now()
    contract.save(update_fields=["status", "accepted_at"])
    record(actor, "contract_teacher_agreed", contract)
    return contract


@transaction.atomic
def record_signed_copy(actor, contract_id, checked):
    require_reviewer(actor)
    contract = locked_contract(contract_id)
    if actor.pk == contract.teacher_id:
        raise PermissionDenied
    if contract.status != ContractStatus.ACCEPTED:
        raise ValidationError(_("The teacher must agree to this version before a signed copy is recorded."))
    contract.signed_sha256 = checked.digest
    try:
        contract.signed_copy.save("signed.pdf", checked.file, save=False)
        contract.status = ContractStatus.SIGNED
        contract.save(update_fields=["signed_copy", "signed_sha256", "status"])
    except Exception:
        if contract.signed_copy.name:
            contract.signed_copy.storage.delete(contract.signed_copy.name)
        raise
    record(actor, "contract_signed_copy_recorded", contract)
    return contract


@transaction.atomic
def activate_contract(actor, contract_id):
    require_reviewer(actor)
    contract = locked_contract(contract_id)
    if contract.teacher_id == actor.pk:
        raise PermissionDenied
    if contract.status != ContractStatus.SIGNED or not contract.signed_copy:
        raise ValidationError(_("Record a signed copy before activating the agreement."))
    if contract.ends_on and contract.ends_on < market_today():
        raise ValidationError(_("This agreement has expired."))
    if TeacherApplication.objects.get(teacher_id=contract.teacher_id).status != ApplicationStatus.APPROVED:
        raise ValidationError(_("The teacher application is not approved."))
    if not contract.teacher.is_active:
        raise ValidationError(_("The teacher account is inactive."))
    if Contract.objects.filter(teacher_id=contract.teacher_id, status=ContractStatus.ACTIVE).exclude(pk=contract.pk).exists():
        raise ValidationError(_("End the existing active agreement before activating this version."))
    contract.status, contract.activated_at = ContractStatus.ACTIVE, timezone.now()
    contract.save(update_fields=["status", "activated_at"])
    user = contract.teacher
    user.groups.add(Group.objects.get(name="teacher"))
    user.groups.remove(Group.objects.get(name="teacher_candidate"))
    TeacherProfile.objects.filter(user=user).update(approved=True)
    record(actor, "contract_activated", contract)
    return contract


@transaction.atomic
def end_contract(actor, contract_id, reason):
    require_reviewer(actor)
    contract = locked_contract(contract_id)
    if contract.teacher_id == actor.pk:
        raise PermissionDenied
    if not reason.strip() or contract.status == ContractStatus.TERMINATED:
        raise ValidationError(_("Give a reason and choose an agreement that has not ended."))
    contract.status, contract.end_reason, contract.ended_at = ContractStatus.TERMINATED, reason, timezone.now()
    contract.save(update_fields=["status", "end_reason", "ended_at"])
    if not current_contracts(contract.teacher_id).exists():
        user = contract.teacher
        user.groups.remove(Group.objects.get(name="teacher"))
        user.groups.add(Group.objects.get(name="teacher_candidate"))
        TeacherProfile.objects.filter(user=user).update(approved=False)
    record(actor, "contract_ended", contract)
    return contract

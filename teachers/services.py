from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.roles import has_role
from core.audit import record
from core.http import require_reviewer
from .models import ApplicationDocument, ApplicationReview, ApplicationRevision, ApplicationStatus, TeacherApplication


def require_teacher(user):
    if not has_role(user, "teacher", "teacher_candidate"):
        raise PermissionDenied


def own_application(user):
    require_teacher(user)
    application, _created = TeacherApplication.objects.get_or_create(teacher=user, defaults={"public_name": user.full_name, "legal_name": user.full_name, "biography": getattr(getattr(user, "teacher_profile", None), "introduction", "")})
    return application


@transaction.atomic
def save_draft(actor, data):
    require_teacher(actor)
    application = TeacherApplication.objects.select_for_update().get(teacher=actor)
    if not application.editable:
        raise ValidationError(_("This application is locked while it is being reviewed or after a final decision."))
    for field in ("public_name", "biography", "education", "experience_years", "teaching_languages", "legal_name", "address", "country"):
        setattr(application, field, data[field])
    application.save()
    application.subjects.set(data["subjects"])
    record(actor, "application_draft_saved", application)
    return application


@transaction.atomic
def add_document(actor, kind, checked):
    require_teacher(actor)
    application = TeacherApplication.objects.select_for_update().get(teacher=actor)
    if not application.editable:
        raise ValidationError(_("Documents can only be changed in a draft or returned application."))
    if application.documents.filter(active=True).count() >= 8:
        raise ValidationError(_("An application can contain at most eight current documents."))
    if kind not in ApplicationDocument.Kind.values:
        raise ValidationError(_("Choose a valid document type."))
    document = ApplicationDocument(application=application, kind=kind, original_name=checked.original_name, content_type=checked.content_type, size=checked.size, sha256=checked.digest)
    try:
        document.file.save(checked.file.name, checked.file, save=False)
        document.save()
    except Exception:
        if document.file.name:
            document.file.storage.delete(document.file.name)
        raise
    record(actor, "application_document_added", document)
    return document


@transaction.atomic
def retire_document(actor, document_id):
    require_teacher(actor)
    document = ApplicationDocument.objects.select_related("application").get(pk=document_id)
    application = TeacherApplication.objects.select_for_update().get(pk=document.application_id)
    if application.teacher_id != actor.pk:
        raise PermissionDenied
    if not application.editable:
        raise ValidationError(_("Documents can only be changed in a draft or returned application."))
    document.active = False
    document.save(update_fields=["active"])
    record(actor, "application_document_retired", document)


@transaction.atomic
def submit_application(actor):
    require_teacher(actor)
    application = TeacherApplication.objects.select_for_update().get(teacher=actor)
    if not application.editable:
        raise ValidationError(_("This application cannot be submitted in its current state."))
    required = (application.public_name, application.biography, application.education, application.legal_name, application.address, application.teaching_languages)
    if not all(required) or not application.subjects.filter(published=True).exists() or not application.documents.filter(active=True).exists():
        raise ValidationError(_("Complete all application details, choose a subject and language, and add a supporting document before submitting."))
    application.revision += 1
    application.status = ApplicationStatus.SUBMITTED
    application.submitted_at = timezone.now()
    application.save()
    snapshot = {field: getattr(application, field) for field in ("public_name", "biography", "education", "experience_years", "teaching_languages", "legal_name", "address", "country")}
    snapshot["email"] = actor.email
    snapshot["subjects"] = list(application.subjects.values("id", "name_en", "name_ar"))
    snapshot["documents"] = [{"id": str(d.pk), "kind": d.kind, "sha256": d.sha256, "name": d.original_name} for d in application.documents.filter(active=True)]
    ApplicationRevision.objects.create(application=application, number=application.revision, snapshot=snapshot)
    record(actor, "application_submitted", application, revision=application.revision)
    return application


@transaction.atomic
def review_application(actor, application_id, decision, note=""):
    require_reviewer(actor)
    application = TeacherApplication.objects.select_for_update().get(pk=application_id)
    if application.teacher_id == actor.pk:
        raise PermissionDenied
    if decision == ApplicationStatus.UNDER_REVIEW:
        allowed = application.status == ApplicationStatus.SUBMITTED
    else:
        allowed = application.status == ApplicationStatus.UNDER_REVIEW and decision in (ApplicationStatus.APPROVED, ApplicationStatus.CHANGES_REQUESTED, ApplicationStatus.REJECTED)
    if not allowed:
        raise ValidationError(_("This review transition is not allowed. Refresh the page to see the current state."))
    if decision in (ApplicationStatus.CHANGES_REQUESTED, ApplicationStatus.REJECTED) and not note.strip():
        raise ValidationError(_("A reason is required for this decision."))
    ApplicationReview.objects.create(application=application, reviewer=actor, revision=application.revision, previous_status=application.status, status=decision, note=note)
    application.status = decision
    application.review_note = note
    application.save(update_fields=["status", "review_note", "updated_at"])
    record(actor, "application_reviewed", application, status=decision, revision=application.revision)
    return application

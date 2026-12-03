import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.storage import private_path, private_storage


class ApplicationStatus(models.TextChoices):
    DRAFT = "draft", _("Draft")
    SUBMITTED = "submitted", _("Submitted")
    UNDER_REVIEW = "under_review", _("Under review")
    CHANGES_REQUESTED = "changes_requested", _("Changes requested")
    APPROVED = "approved", _("Approved")
    REJECTED = "rejected", _("Rejected")


class TeacherApplication(models.Model):
    teacher = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="teaching_application")
    public_name = models.CharField(_("Public name"), max_length=160, blank=True)
    biography = models.TextField(_("Public introduction"), max_length=1500, blank=True)
    education = models.TextField(_("Education and qualifications"), max_length=2000, blank=True)
    experience_years = models.PositiveSmallIntegerField(_("Years of teaching experience"), default=0)
    teaching_languages = models.JSONField(default=list, blank=True)
    subjects = models.ManyToManyField("catalog.Subject", blank=True)
    legal_name = models.CharField(_("Full name for the agreement"), max_length=160, blank=True)
    address = models.CharField(_("Address for the agreement"), max_length=400, blank=True)
    country = models.CharField(_("Country of residence"), max_length=2, default="OM")
    status = models.CharField(max_length=24, choices=ApplicationStatus.choices, default=ApplicationStatus.DRAFT)
    revision = models.PositiveIntegerField(default=0)
    submitted_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    review_note = models.TextField(max_length=2000, blank=True)

    @property
    def editable(self):
        return self.status in (ApplicationStatus.DRAFT, ApplicationStatus.CHANGES_REQUESTED)


class ApplicationRevision(models.Model):
    application = models.ForeignKey(TeacherApplication, on_delete=models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    snapshot = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("application", "number"), name="application_revision_unique")]
        ordering = ("-number",)


class ApplicationDocument(models.Model):
    class Kind(models.TextChoices):
        QUALIFICATION = "qualification", _("Qualification or diploma")
        CERTIFICATE = "certificate", _("Teaching certificate")
        OTHER = "other", _("Other supporting document")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(TeacherApplication, on_delete=models.PROTECT, related_name="documents")
    kind = models.CharField(_("Document type"), choices=Kind.choices, max_length=20)
    file = models.FileField(storage=private_storage, upload_to=private_path)
    original_name = models.CharField(max_length=160)
    content_type = models.CharField(max_length=60)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    active = models.BooleanField(default=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)


class ApplicationReview(models.Model):
    application = models.ForeignKey(TeacherApplication, on_delete=models.PROTECT, related_name="reviews")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    previous_status = models.CharField(max_length=24)
    status = models.CharField(max_length=24, choices=ApplicationStatus.choices)
    note = models.TextField(max_length=2000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)

import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils.translation import gettext_lazy as _

from core.storage import private_path, private_storage


class ContractTemplate(models.Model):
    code = models.SlugField()
    version = models.PositiveIntegerField(default=1)
    language = models.CharField(choices=settings.LANGUAGES, max_length=2)
    title = models.CharField(max_length=160)
    body = models.TextField(max_length=20000)
    enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("code", "version"), name="contract_template_version_unique")]

    def clean(self):
        from .rendering import validate_template
        validate_template(self.body)
        if self.pk and self.contracts.exists():
            previous = type(self).objects.get(pk=self.pk)
            if any(getattr(previous, field) != getattr(self, field) for field in ("code", "version", "language", "title", "body")):
                raise ValidationError(_("This template has been used. Create a new version instead."))

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if self.pk:
                type(self).objects.select_for_update().get(pk=self.pk)
            self.full_clean()
            return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} · v{self.version}"


class ContractStatus(models.TextChoices):
    GENERATED = "generated", _("Awaiting teacher agreement")
    ACCEPTED = "teacher_accepted", _("Agreed by teacher")
    SIGNED = "signed", _("Signed copy recorded")
    ACTIVE = "active", _("Active")
    TERMINATED = "terminated", _("Ended")


class Contract(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="teaching_contracts")
    application_revision = models.ForeignKey("teachers.ApplicationRevision", on_delete=models.PROTECT)
    template = models.ForeignKey(ContractTemplate, on_delete=models.PROTECT, related_name="contracts")
    template_snapshot = models.JSONField()
    teacher_snapshot = models.JSONField()
    rate_per_lesson = models.DecimalField(_("Teacher fee per lesson"), max_digits=10, decimal_places=3)
    currency = models.CharField(max_length=3)
    lesson_minutes = models.PositiveSmallIntegerField(_("Lesson duration, minutes"), default=50)
    starts_on = models.DateField(_("Start date"))
    ends_on = models.DateField(_("End date"), null=True, blank=True)
    status = models.CharField(max_length=24, choices=ContractStatus.choices, default=ContractStatus.GENERATED)
    document = models.FileField(storage=private_storage, upload_to=private_path)
    document_sha256 = models.CharField(max_length=64)
    signed_copy = models.FileField(storage=private_storage, upload_to=private_path, blank=True)
    signed_sha256 = models.CharField(max_length=64, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="contracts_created")
    created_at = models.DateTimeField(auto_now_add=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    end_reason = models.TextField(max_length=2000, blank=True)

    class Meta:
        ordering = ("-created_at",)
        constraints = [
            models.CheckConstraint(condition=models.Q(rate_per_lesson__gt=0), name="contract_positive_rate"),
            models.CheckConstraint(condition=models.Q(ends_on__isnull=True) | models.Q(ends_on__gte=models.F("starts_on")), name="contract_valid_dates"),
            models.CheckConstraint(condition=models.Q(lesson_minutes__gte=15, lesson_minutes__lte=180), name="contract_lesson_duration_range"),
            models.UniqueConstraint(fields=("teacher",), condition=models.Q(status="active"), name="one_active_contract_per_teacher"),
        ]

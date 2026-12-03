from django.conf import settings
from django.db import models
from django.utils import translation
from django.utils.translation import gettext_lazy as _


class BilingualName(models.Model):
    name_en = models.CharField(_("Name in English"), max_length=160)
    name_ar = models.CharField(_("Name in Arabic"), max_length=160)
    slug = models.SlugField(unique=True)
    published = models.BooleanField(_("Published"), default=True)

    class Meta:
        abstract = True

    @property
    def title(self):
        return self.name_ar if translation.get_language().startswith("ar") else self.name_en

    def __str__(self):
        return self.title


class Subject(BilingualName):
    class Meta:
        ordering = ("name_en",)


class Program(BilingualName):
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="programs")
    description_en = models.TextField(_("Description in English"), max_length=2000)
    description_ar = models.TextField(_("Description in Arabic"), max_length=2000)
    duration_minutes = models.PositiveSmallIntegerField(_("Lesson duration, minutes"), default=50)

    class Meta:
        ordering = ("name_en",)
        constraints = [models.CheckConstraint(condition=models.Q(duration_minutes__gte=15, duration_minutes__lte=180), name="program_duration_range")]

    @property
    def description(self):
        return self.description_ar if translation.get_language().startswith("ar") else self.description_en


class TeacherOffering(models.Model):
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="offerings")
    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="offerings")
    price = models.DecimalField(_("Student price per lesson"), max_digits=10, decimal_places=3)
    currency = models.CharField(max_length=3, default="OMR")
    published = models.BooleanField(_("Published"), default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("program__name_en", "teacher_id")
        constraints = [
            models.UniqueConstraint(fields=("teacher", "program"), name="offering_teacher_program_unique"),
            models.CheckConstraint(condition=models.Q(price__gt=0), name="offering_positive_price"),
        ]

from django.utils.translation import gettext_lazy as _

ROLE_LABELS = {
    "student": _("Student"),
    "guardian": _("Parent"),
    "teacher_candidate": _("Teacher applicant"),
    "teacher": _("Teacher"),
    "administrator": _("Administrator"),
    "support": _("Support"),
}
PUBLIC_ROLES = [(name, ROLE_LABELS[name]) for name in ("student", "guardian", "teacher_candidate")]


def has_role(user, *roles):
    return user.is_authenticated and user.is_active and (
        user.is_superuser or user.groups.filter(name__in=roles).exists()
    )


def role_labels(user):
    return [ROLE_LABELS.get(name, name) for name in user.groups.values_list("name", flat=True)]


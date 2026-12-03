from .roles import has_role, role_labels
from django.conf import settings


def workspace(request):
    user = request.user
    return {
        "is_performance_test": getattr(settings, "PERFORMANCE_TEST", False),
        "is_backup_preview": getattr(settings, "BACKUP_PREVIEW", False),
        "account_roles": role_labels(user) if user.is_authenticated else [],
        "is_guardian": has_role(user, "guardian"),
        "is_teacher": has_role(user, "teacher", "teacher_candidate"),
        "is_administrator": has_role(user, "administrator"),
        "is_support": has_role(user, "support", "administrator"),
        "is_student": user.is_authenticated and user.is_active and user.groups.filter(name="student").exists(),
        "is_buyer": has_role(user, "student", "guardian"),
        "can_manage_schedule": user.is_authenticated and user.is_active and user.groups.filter(name="teacher").exists(),
    }


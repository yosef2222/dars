from accounts.models import AuditEvent


def record(actor, action, obj, **details):
    return AuditEvent.objects.create(actor=actor, action=action, object_type=obj._meta.label_lower, object_id=str(obj.pk), details=details)

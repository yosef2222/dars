import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation

from .models import AuditEvent, GuardianInvitation, GuardianLink, StudentProfile, TeacherProfile
from .roles import PUBLIC_ROLES, has_role


@transaction.atomic
def register_account(form):
    role = form.cleaned_data["role"]
    if role not in dict(PUBLIC_ROLES):
        raise PermissionDenied
    user = form.save()
    user.groups.add(Group.objects.get(name=role))
    if role == "student":
        StudentProfile.objects.create(user=user)
    elif role == "teacher_candidate":
        TeacherProfile.objects.create(user=user)
    AuditEvent.objects.create(actor=user, action="account_registered")
    return user


@transaction.atomic
def update_profile(form):
    user = form.save()
    if "learning_goals" in form.fields:
        StudentProfile.objects.filter(user=user).update(learning_goals=form.cleaned_data["learning_goals"])
    if "introduction" in form.fields:
        TeacherProfile.objects.filter(user=user).update(introduction=form.cleaned_data["introduction"])
    AuditEvent.objects.create(actor=user, action="profile_updated")
    return user


def invite_student(request, student_email):
    if not has_role(request.user, "guardian") or student_email == request.user.email:
        raise PermissionDenied
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    # Limit invitation delivery without disclosing whether a student account exists.
    if GuardianInvitation.objects.filter(guardian=request.user, created_at__gte=timezone.now() - timedelta(hours=1)).count() >= 5:
        raise PermissionDenied
    invitation = GuardianInvitation.objects.create(guardian=request.user, student_email=student_email, token_digest=digest)
    url = request.build_absolute_uri(reverse("accept_invitation", args=[token]))
    with translation.override(request.user.preferred_language):
        subject = translation.gettext("Your Dars parent invitation")
        body = render_to_string("emails/invitation.txt", {"guardian": request.user.full_name, "url": url})
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [student_email])
    except Exception:
        invitation.delete()
        raise
    AuditEvent.objects.create(actor=request.user, action="guardian_invited")


def visible_invitation(user, token):
    invitation = GuardianInvitation.objects.filter(token_digest=hashlib.sha256(token.encode()).hexdigest()).first()
    if (not invitation or invitation.accepted_at or invitation.expires_at <= timezone.now()
            or invitation.student_email.lower() != user.email.lower()
            or not user.groups.filter(name="student").exists()
            or invitation.guardian_id == user.pk
            or not has_role(invitation.guardian, "guardian")):
        raise PermissionDenied
    return invitation


@transaction.atomic
def accept_parent(user, token):
    invitation = visible_invitation(user, token)
    invitation = GuardianInvitation.objects.select_for_update().get(pk=invitation.pk)
    # Check again after waiting for a competing acceptance to commit.
    if invitation.accepted_at or invitation.expires_at <= timezone.now():
        raise PermissionDenied
    GuardianLink.objects.get_or_create(guardian=invitation.guardian, student=user)
    invitation.accepted_at = timezone.now()
    invitation.save(update_fields=["accepted_at"])
    AuditEvent.objects.create(actor=user, action="guardian_linked")


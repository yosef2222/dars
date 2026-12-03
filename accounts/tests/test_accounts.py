import hashlib
import re
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import Group
from django.core import mail
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, GuardianInvitation, GuardianLink, StudentProfile, TeacherProfile, User

PASSWORD = "QuietRiver!74621"


class AccountFixtures:
    def create_user(self, email="student@example.test", role="student", language="en"):
        user = User.objects.create_user(email, PASSWORD, full_name="ليلى أحمد", preferred_language=language)
        user.groups.add(Group.objects.get(name=role))
        if role == "student":
            StudentProfile.objects.create(user=user)
        if role == "teacher_candidate":
            TeacherProfile.objects.create(user=user)
        return user

    def registration(self, **extra):
        return dict(full_name="أحمد بن سعيد", email="new@example.test", role="student", preferred_language="en", timezone="Asia/Muscat", password1=PASSWORD, password2=PASSWORD, **extra)


class AccountTests(AccountFixtures, TestCase):
    def test_student_registration_hashes_password_and_creates_profile(self):
        response = self.client.post(reverse("register"), self.registration())
        self.assertRedirects(response, reverse("dashboard"))
        user = User.objects.get(email="new@example.test")
        self.assertNotEqual(user.password, PASSWORD)
        self.assertTrue(user.check_password(PASSWORD))
        self.assertEqual(user.full_name, "أحمد بن سعيد")
        self.assertTrue(StudentProfile.objects.filter(user=user).exists())
        self.assertTrue(user.groups.filter(name="student").exists())
        self.assertFalse(user.is_staff)
        self.assertTrue(AuditEvent.objects.filter(actor=user, action="account_registered").exists())

    def test_guardian_registration_does_not_create_student(self):
        data = self.registration()
        data["role"] = "guardian"
        self.client.post(reverse("register"), data)
        user = User.objects.get(email=data["email"])
        self.assertFalse(StudentProfile.objects.filter(user=user).exists())
        self.assertTrue(user.groups.filter(name="guardian").exists())

    def test_teacher_registration_is_only_candidate(self):
        data = self.registration()
        data["role"] = "teacher_candidate"
        self.client.post(reverse("register"), data)
        user = User.objects.get(email=data["email"])
        self.assertFalse(user.teacher_profile.approved)
        self.assertFalse(user.groups.filter(name="teacher").exists())

    def test_cannot_register_privileged_or_approved_role(self):
        for role in ("administrator", "support", "teacher", "superuser"):
            with self.subTest(role=role):
                data = self.registration()
                data["role"] = role
                response = self.client.post(reverse("register"), data)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(User.objects.filter(email=data["email"]).exists())

    def test_extra_fields_do_not_grant_privileges(self):
        data = self.registration()
        data.update(is_staff="true", is_superuser="true", groups="administrator")
        self.client.post(reverse("register"), data)
        user = User.objects.get(email=data["email"])
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertEqual(list(user.groups.values_list("name", flat=True)), ["student"])

    def test_case_insensitive_duplicate_email_is_rejected(self):
        self.create_user(email="new@example.test")
        data = self.registration()
        data["email"] = "NEW@EXAMPLE.TEST"
        response = self.client.post(reverse("register"), data)
        self.assertIn("email", response.context["form"].errors)
        self.assertEqual(User.objects.count(), 1)

    def test_database_also_rejects_case_duplicate(self):
        self.create_user()
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.bulk_create([User(email="STUDENT@EXAMPLE.TEST", full_name="Duplicate")])

    def test_invalid_time_zone_is_rejected(self):
        data = self.registration()
        data["timezone"] = "Mars/Test"
        self.assertEqual(self.client.post(reverse("register"), data).status_code, 200)
        self.assertFalse(User.objects.exists())

    def test_anonymous_cabinet_redirects_to_login(self):
        self.assertRedirects(self.client.get(reverse("profile")), reverse("login") + "?next=" + reverse("profile"))

    def test_login_accepts_case_normalized_email(self):
        self.create_user()
        response = self.client.post(reverse("login"), {"username": "STUDENT@EXAMPLE.TEST", "password": PASSWORD})
        self.assertRedirects(response, reverse("dashboard"))

    def test_login_blocks_after_five_failures(self):
        self.create_user()
        for _ in range(5):
            self.client.post(reverse("login"), {"username": "student@example.test", "password": "incorrect"})
        response = self.client.post(reverse("login"), {"username": "student@example.test", "password": PASSWORD})
        self.assertEqual(response.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_logout_is_post_only(self):
        self.client.force_login(self.create_user())
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("logout")), reverse("home"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_profile_only_updates_request_user(self):
        owner = self.create_user()
        other = self.create_user(email="other@example.test")
        self.client.force_login(owner)
        self.client.post(reverse("profile"), {"id": other.pk, "email": other.email, "full_name": "اسمي الجديد", "preferred_language": "ar", "timezone": "Asia/Dubai", "learning_goals": "الرياضيات", "is_superuser": "true"})
        owner.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(owner.full_name, "اسمي الجديد")
        self.assertEqual(owner.student_profile.learning_goals, "الرياضيات")
        self.assertEqual(other.full_name, "ليلى أحمد")
        self.assertEqual(owner.email, "student@example.test")
        self.assertFalse(owner.is_superuser)

    def test_cannot_open_other_profile_by_id(self):
        user = self.create_user()
        self.client.force_login(user)
        self.assertEqual(self.client.get(f"/account/profile/{user.pk}/").status_code, 404)

    def test_teacher_workspace_checks_role(self):
        self.client.force_login(self.create_user())
        self.assertEqual(self.client.get(reverse("teacher_dashboard")).status_code, 403)
        teacher = self.create_user(email="teacher@example.test", role="teacher_candidate")
        self.client.force_login(teacher)
        self.assertContains(self.client.get(reverse("teacher_dashboard")), "teaching profile")

    def test_admin_is_not_accessible_to_student(self):
        self.client.force_login(self.create_user())
        self.assertEqual(self.client.get("/admin/").status_code, 302)

    def test_both_language_directions_and_translations(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
        response = self.client.get(reverse("register"))
        self.assertContains(response, 'lang="ar" dir="rtl"')
        self.assertContains(response, "إنشاء حساب")
        self.client.post(reverse("language"), {"language": "en", "next": "/register/"})
        response = self.client.get(reverse("register"))
        self.assertContains(response, 'lang="en" dir="ltr"')
        self.assertContains(response, "Create your account")

    def test_language_switch_is_post_only_and_blocks_external_redirect(self):
        self.assertEqual(self.client.get(reverse("language")).status_code, 405)
        response = self.client.post(reverse("language"), {"language": "en", "next": "https://evil.example/"})
        self.assertRedirects(response, reverse("home"))

    def test_saved_language_survives_new_session(self):
        user = self.create_user()
        self.client.force_login(user)
        self.client.post(reverse("language"), {"language": "ar"})
        user.refresh_from_db()
        self.assertEqual(user.preferred_language, "ar")
        fresh = Client()
        fresh.force_login(user)
        self.assertContains(fresh.get(reverse("dashboard")), 'dir="rtl"')

    def test_csrf_is_required_for_mutation(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.create_user())
        self.assertEqual(client.post(reverse("profile"), {"full_name": "Intruder"}).status_code, 403)
        self.assertEqual(client.post(reverse("language"), {"language": "en"}).status_code, 403)

    def test_password_change_keeps_current_session(self):
        user = self.create_user()
        self.client.force_login(user)
        response = self.client.post(reverse("password_change"), {"old_password": PASSWORD, "new_password1": "A-new-strong-password!923", "new_password2": "A-new-strong-password!923"})
        self.assertRedirects(response, reverse("password_change_done"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("A-new-strong-password!923"))
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_password_reset_end_to_end_and_token_is_single_use(self):
        user = self.create_user()
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        self.client.post(reverse("password_reset"), {"email": user.email})
        self.assertEqual(len(mail.outbox), 1)
        path = re.search(r"http://testserver(/reset/\S+)", mail.outbox[0].body).group(1)
        response = self.client.get(path)
        self.assertEqual(response.status_code, 302)
        form_path = response.url
        response = self.client.post(form_path, {"new_password1": "A-new-strong-password!923", "new_password2": "A-new-strong-password!923"})
        self.assertRedirects(response, reverse("password_reset_complete"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("A-new-strong-password!923"))
        self.assertContains(self.client.get(path), "no longer valid")

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_unknown_reset_email_has_same_success_response(self):
        response = self.client.post(reverse("password_reset"), {"email": "unknown@example.test"})
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class GuardianTests(AccountFixtures, TestCase):
    def setup_invitation(self):
        guardian = self.create_user(email="parent@example.test", role="guardian")
        student = self.create_user()
        self.client.force_login(guardian)
        self.client.post(reverse("learners"), {"student_email": student.email})
        token = re.search(r"/account/invitation/([^/]+)/", mail.outbox[-1].body).group(1)
        return guardian, student, token

    def test_invitation_requires_correct_student_and_explicit_post(self):
        guardian, student, token = self.setup_invitation()
        invitation = GuardianInvitation.objects.get()
        self.assertEqual(invitation.token_digest, hashlib.sha256(token.encode()).hexdigest())
        self.assertFalse(GuardianLink.objects.exists())
        self.client.force_login(student)
        self.assertEqual(self.client.get(reverse("accept_invitation", args=[token])).status_code, 200)
        self.assertFalse(GuardianLink.objects.exists())
        response = self.client.post(reverse("accept_invitation", args=[token]))
        self.assertRedirects(response, reverse("dashboard"))
        self.assertTrue(GuardianLink.objects.filter(guardian=guardian, student=student).exists())
        self.assertEqual(self.client.post(reverse("accept_invitation", args=[token])).status_code, 403)

    def test_wrong_student_cannot_accept(self):
        _guardian, _student, token = self.setup_invitation()
        other = self.create_user(email="outsider@example.test")
        self.client.force_login(other)
        self.assertEqual(self.client.post(reverse("accept_invitation", args=[token])).status_code, 403)
        self.assertFalse(GuardianLink.objects.exists())

    def test_expired_invitation_is_rejected(self):
        _guardian, student, token = self.setup_invitation()
        GuardianInvitation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.client.force_login(student)
        self.assertEqual(self.client.post(reverse("accept_invitation", args=[token])).status_code, 403)

    def test_guardian_only_sees_own_links(self):
        parent = self.create_user(email="parent@example.test", role="guardian")
        other = self.create_user(email="otherparent@example.test", role="guardian")
        student = self.create_user()
        GuardianLink.objects.create(guardian=other, student=student)
        self.client.force_login(parent)
        self.assertNotContains(self.client.get(reverse("learners")), student.email)

    def test_student_cannot_invite_or_view_parent_workspace(self):
        self.client.force_login(self.create_user())
        self.assertEqual(self.client.get(reverse("learners")).status_code, 403)
        self.assertEqual(self.client.post(reverse("learners"), {"student_email": "someone@example.test"}).status_code, 403)

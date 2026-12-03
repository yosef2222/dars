from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.crypto import salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .forms import EmailAuthenticationForm, InvitationForm, LanguageForm, ProfileForm, RegistrationForm
from .models import GuardianInvitation, LoginThrottle, User
from .roles import has_role
from .services import accept_parent, invite_student, register_account, update_profile, visible_invitation


def home(request):
    return render(request, "home.html")


def set_language_cookie(response, language):
    response.set_cookie(settings.LANGUAGE_COOKIE_NAME, language, max_age=365 * 24 * 3600, samesite="Lax", secure=not settings.DEBUG)
    return response


def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = RegistrationForm(request.POST or None, initial={"preferred_language": request.LANGUAGE_CODE})
    if request.method == "POST" and form.is_valid():
        try:
            user = register_account(form)
        except IntegrityError:
            form.add_error("email", _("An account with this email already exists."))
        else:
            login(request, user)
            return set_language_cookie(redirect("dashboard"), user.preferred_language)
    return render(request, "registration/register.html", {"form": form})


class AccountLoginView(LoginView):
    authentication_form = EmailAuthenticationForm
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def post(self, request, *args, **kwargs):
        # Store only an HMAC of the email/IP pair, not either value itself.
        material = request.POST.get("username", "").strip().lower() + "|" + request.META.get("REMOTE_ADDR", "")
        key = salted_hmac("login-throttle", material).hexdigest()
        with transaction.atomic():
            attempt, _created = LoginThrottle.objects.get_or_create(key=key)
            attempt = LoginThrottle.objects.select_for_update().get(pk=attempt.pk)
            now = timezone.now()
            if now - attempt.window_started >= timedelta(minutes=15):
                attempt.failures = 0
                attempt.window_started = now
            if attempt.failures >= 5:
                form = self.authentication_form(request=request)
                return render(request, self.template_name, {"form": form, "lockout_message": _("Too many sign-in attempts. Try again in 15 minutes.")}, status=429)
            form = self.get_form()
            if form.is_valid():
                attempt.delete()
                response = self.form_valid(form)
                return set_language_cookie(response, form.get_user().preferred_language)
            attempt.failures += 1
            attempt.save(update_fields=["failures", "window_started"])
        return self.form_invalid(form)


@login_required
def dashboard(request):
    return render(request, "accounts/dashboard.html")


@login_required
def teacher_dashboard(request):
    if not has_role(request.user, "teacher", "teacher_candidate"):
        raise PermissionDenied
    return render(request, "accounts/teacher.html")


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        user = update_profile(form)
        with translation.override(user.preferred_language):
            messages.success(request, _("Your profile has been saved."))
        return set_language_cookie(redirect("profile"), user.preferred_language)
    return render(request, "accounts/profile.html", {"form": form})


@login_required
def learners(request):
    if not has_role(request.user, "guardian"):
        raise PermissionDenied
    form = InvitationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if form.cleaned_data["student_email"] == request.user.email:
            form.add_error("student_email", _("Use the student's own email address."))
        else:
            invite_student(request, form.cleaned_data["student_email"])
            messages.success(request, _("Invitation sent. The student must confirm it from their account."))
            return redirect("learners")
    return render(request, "accounts/learners.html", {
        "form": form,
        "links": request.user.learner_links.select_related("student").all(),
        "pending": GuardianInvitation.objects.filter(guardian=request.user, accepted_at__isnull=True, expires_at__gt=timezone.now()),
    })


@login_required
def accept_invitation(request, token):
    invitation = visible_invitation(request.user, token)
    if request.method == "POST":
        accept_parent(request.user, token)
        messages.success(request, _("Parent connection confirmed."))
        return redirect("dashboard")
    return render(request, "accounts/accept_invitation.html", {"invitation": invitation})


@require_POST
def language(request):
    form = LanguageForm(request.POST)
    if not form.is_valid():
        raise PermissionDenied
    code = form.cleaned_data["language"]
    target = form.cleaned_data.get("next") or reverse("home")
    if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        target = reverse("home")
    if request.user.is_authenticated:
        User.objects.filter(pk=request.user.pk).update(preferred_language=code)
    return set_language_cookie(HttpResponseRedirect(target), code)


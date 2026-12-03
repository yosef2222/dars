from zoneinfo import available_timezones

from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.utils.translation import gettext_lazy as _

from .models import User
from .roles import PUBLIC_ROLES, has_role

REGIONAL_ZONES = ["Asia/Muscat", "Asia/Dubai", "Asia/Riyadh", "Asia/Qatar", "Asia/Kuwait", "Asia/Bahrain", "Asia/Amman", "Africa/Cairo", "UTC"]


def timezone_choices():
    zones = available_timezones()
    return [(z, z.replace("_", " ")) for z in REGIONAL_ZONES + sorted(zones.difference(REGIONAL_ZONES))]


class RegistrationForm(UserCreationForm):
    role = forms.ChoiceField(label=_("Account type"), choices=PUBLIC_ROLES)
    timezone = forms.ChoiceField(label=_("Time zone"), choices=timezone_choices, initial="Asia/Muscat", help_text=_("Confirm your time zone. You can change it later."))

    class Meta:
        model = User
        fields = ("full_name", "email", "role", "preferred_language", "timezone", "password1", "password2")
        widgets = {"full_name": forms.TextInput(attrs={"autocomplete": "name", "dir": "auto"}), "email": forms.EmailInput(attrs={"autocomplete": "email", "dir": "ltr"})}

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(_("An account with this email already exists."))
        return email


class EmailAuthenticationForm(AuthenticationForm):
    username = forms.EmailField(label=_("Email address"), widget=forms.EmailInput(attrs={"autocomplete": "username", "dir": "ltr"}))

    def clean_username(self):
        return self.cleaned_data["username"].strip().lower()


class ProfileForm(forms.ModelForm):
    timezone = forms.ChoiceField(label=_("Time zone"), choices=timezone_choices)
    learning_goals = forms.CharField(label=_("Learning goals"), required=False, max_length=1500, widget=forms.Textarea(attrs={"rows": 4, "dir": "auto"}))
    introduction = forms.CharField(label=_("Introduction"), required=False, max_length=1500, widget=forms.Textarea(attrs={"rows": 4, "dir": "auto"}))

    class Meta:
        model = User
        fields = ("full_name", "preferred_language", "timezone")
        widgets = {"full_name": forms.TextInput(attrs={"autocomplete": "name", "dir": "auto"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if has_role(self.instance, "student") and hasattr(self.instance, "student_profile"):
            self.fields["learning_goals"].initial = self.instance.student_profile.learning_goals
        else:
            self.fields.pop("learning_goals")
        if has_role(self.instance, "teacher", "teacher_candidate") and hasattr(self.instance, "teacher_profile"):
            self.fields["introduction"].initial = self.instance.teacher_profile.introduction
        else:
            self.fields.pop("introduction")


class InvitationForm(forms.Form):
    student_email = forms.EmailField(label=_("Student's email"), widget=forms.EmailInput(attrs={"dir": "ltr"}), help_text=_("The student must accept the invitation from their own account."))

    def clean_student_email(self):
        return self.cleaned_data["student_email"].strip().lower()


class LanguageForm(forms.Form):
    language = forms.ChoiceField(choices=settings.LANGUAGES)
    next = forms.CharField(required=False)


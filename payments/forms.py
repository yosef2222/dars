from django import forms
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from .services import eligible_students


class StudentChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.full_name


class PurchaseForm(forms.Form):
    student = StudentChoiceField(label=_("Lesson for"), queryset=User.objects.none(), empty_label=None)
    checkout_token = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["student"].queryset = eligible_students(actor)

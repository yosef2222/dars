from django import forms
from django.utils.translation import gettext_lazy as _

from .models import Result


class DecisionForm(forms.Form):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    action = forms.ChoiceField(choices=[(action, action) for action in ("propose", "confirm", "dispute", "resolve")], widget=forms.HiddenInput)
    result = forms.ChoiceField(label=_("Lesson result"), choices=[("", "---------"), *Result.choices], required=False)
    note = forms.CharField(label=_("Explanation"), max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 4}))


class CorrectionForm(forms.Form):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    request_token = forms.UUIDField(widget=forms.HiddenInput)
    result = forms.ChoiceField(label=_("Corrected lesson result"), choices=Result.choices)
    note = forms.CharField(label=_("Reason for correction"), max_length=2000, widget=forms.Textarea(attrs={"rows": 4}))
    acknowledge = forms.BooleanField(label=_("I reviewed the evidence and understand the effect on the paid lesson and teacher balance."), required=False)

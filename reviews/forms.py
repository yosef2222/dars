from django import forms
from django.utils.translation import gettext_lazy as _

from .models import ReviewStatus


class ReviewForm(forms.Form):
    rating = forms.TypedChoiceField(label=_("Your rating"), coerce=int, choices=[("", _("Choose a rating")), *[(i, str(i)) for i in range(5, 0, -1)]], empty_value=None)
    text = forms.CharField(label=_("Your review"), max_length=2000, widget=forms.Textarea(attrs={"rows": 5}))


class ModerationForm(forms.Form):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    decision = forms.ChoiceField(label=_("Publication decision"), choices=[(ReviewStatus.PUBLISHED, _("Publish review")), (ReviewStatus.HIDDEN, _("Hide review"))])
    note = forms.CharField(label=_("Reason for this decision"), max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))


class ReportForm(forms.Form):
    reason = forms.CharField(label=_("What should support check?"), max_length=2000, widget=forms.Textarea(attrs={"rows": 4}))


class ReportResponseForm(forms.Form):
    response = forms.CharField(label=_("Response to the reporter"), max_length=2000, widget=forms.Textarea(attrs={"rows": 4}))

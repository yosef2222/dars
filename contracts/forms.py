from decimal import Decimal

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from core.uploads import check_upload
from core.dates import market_today
from .models import ContractTemplate


def check_money(amount, currency):
    decimals = {"OMR": 3, "AED": 2}
    if currency not in decimals or amount <= 0 or amount != amount.quantize(Decimal(10) ** -decimals[currency]):
        raise ValidationError(_("Use a positive amount with the precision allowed by the currency."))
    return amount


class ContractForm(forms.Form):
    template = forms.ModelChoiceField(label=_("Agreement template"), queryset=ContractTemplate.objects.filter(enabled=True))
    rate_per_lesson = forms.DecimalField(label=_("Teacher fee per lesson"), min_value=Decimal("0.001"), max_digits=10, decimal_places=3)
    lesson_minutes = forms.IntegerField(label=_("Lesson duration, minutes"), min_value=15, max_value=180, initial=50)
    starts_on = forms.DateField(label=_("Start date"), initial=market_today, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    ends_on = forms.DateField(label=_("End date"), required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["rate_per_lesson"].help_text = _("Currency: %(currency)s") % {"currency": settings.PLATFORM_CURRENCY}

    def clean_rate_per_lesson(self):
        return check_money(self.cleaned_data["rate_per_lesson"], settings.PLATFORM_CURRENCY)

    def clean(self):
        data = super().clean()
        if data.get("ends_on") and data.get("starts_on") and data["ends_on"] < data["starts_on"]:
            self.add_error("ends_on", _("End date must not be before the start date."))
        return data


class SignedCopyForm(forms.Form):
    file = forms.FileField(label=_("Signed agreement PDF"), help_text=_("Upload the signed copy after checking both parties' signatures."))

    def clean_file(self):
        return check_upload(self.cleaned_data["file"], pdf_only=True)


class EndContractForm(forms.Form):
    reason = forms.CharField(label=_("Reason for ending the agreement"), max_length=2000, widget=forms.Textarea(attrs={"rows": 2, "dir": "auto"}))


class AcceptContractForm(forms.Form):
    confirm = forms.BooleanField(label=_("I have read this version and agree to its stated fee and lesson duration."))

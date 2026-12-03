from decimal import Decimal

from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from contracts.forms import check_money
from .models import Program, Subject


class CatalogFilterForm(forms.Form):
    subject = forms.ModelChoiceField(label=_("Subject"), queryset=Subject.objects.filter(published=True), required=False, empty_label=_("All subjects"))
    program = forms.ModelChoiceField(label=_("Program"), queryset=Program.objects.filter(published=True, subject__published=True), required=False, empty_label=_("All programs"))
    language = forms.ChoiceField(label=_("Teaching language"), required=False, choices=[("", _("Any language")), ("ar", _("Arabic")), ("en", _("English"))])
    q = forms.CharField(label=_("Teacher name"), max_length=100, required=False)


class OfferingForm(forms.Form):
    teacher = forms.ModelChoiceField(label=_("Teacher"), queryset=User.objects.filter(teaching_application__status="approved", is_active=True))
    program = forms.ModelChoiceField(label=_("Program"), queryset=Program.objects.filter(published=True, subject__published=True))
    price = forms.DecimalField(label=_("Student price per lesson"), min_value=Decimal("0.001"), max_digits=10, decimal_places=3)
    published = forms.BooleanField(label=_("Published"), required=False, initial=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["price"].help_text = _("Currency: %(currency)s") % {"currency": settings.PLATFORM_CURRENCY}

    def clean_price(self):
        return check_money(self.cleaned_data["price"], settings.PLATFORM_CURRENCY)

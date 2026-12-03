from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import AvailabilitySlot
from .services import available_slots


class AvailabilityForm(forms.Form):
    starts_at = forms.DateTimeField(label=_("Start date and time"), input_formats=["%Y-%m-%dT%H:%M"], widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local", "dir": "ltr"}))
    lesson_minutes = forms.IntegerField(label=_("Lesson duration, minutes"), min_value=15, max_value=180, initial=50)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["starts_at"].help_text = _("Enter the time in %(zone)s.") % {"zone": timezone.get_current_timezone_name()}


class SlotChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, slot):
        start, end = timezone.localtime(slot.starts_at), timezone.localtime(slot.ends_at)
        end_format = "%d.%m.%Y %H:%M" if start.date() != end.date() else "%H:%M"
        offset = f" ({start:%z} / {end:%z})" if start.utcoffset() != end.utcoffset() else ""
        return f"{start:%d.%m.%Y %H:%M} — {end.strftime(end_format)}{offset}"


class BookingForm(forms.Form):
    slot = SlotChoiceField(label=_("Available time"), queryset=AvailabilitySlot.objects.none(), empty_label=_("Choose a time"))
    request_token = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, credit, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slot"].queryset = available_slots(credit)


class CancellationForm(forms.Form):
    reason = forms.CharField(label=_("Reason for cancellation"), max_length=1000, widget=forms.Textarea(attrs={"rows": 3, "dir": "auto"}))

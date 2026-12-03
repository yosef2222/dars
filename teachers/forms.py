from django import forms
from django.utils.translation import gettext_lazy as _

from catalog.models import Subject
from core.uploads import check_upload
from .models import ApplicationDocument, ApplicationStatus, TeacherApplication

TEACHING_LANGUAGES = [("ar", _("Arabic")), ("en", _("English"))]
COUNTRIES = [("OM", _("Oman")), ("AE", _("United Arab Emirates")), ("SA", _("Saudi Arabia")), ("EG", _("Egypt")), ("JO", _("Jordan")), ("QA", _("Qatar")), ("BH", _("Bahrain")), ("KW", _("Kuwait")), ("XX", _("Other country"))]


class ApplicationForm(forms.ModelForm):
    teaching_languages = forms.MultipleChoiceField(label=_("Teaching languages"), choices=TEACHING_LANGUAGES, required=False, widget=forms.CheckboxSelectMultiple)
    subjects = forms.ModelMultipleChoiceField(label=_("Subjects"), queryset=Subject.objects.filter(published=True), required=False, widget=forms.CheckboxSelectMultiple)
    country = forms.ChoiceField(label=_("Country of residence"), choices=COUNTRIES)
    experience_years = forms.IntegerField(label=_("Years of teaching experience"), min_value=0, max_value=60)

    class Meta:
        model = TeacherApplication
        fields = ("public_name", "biography", "education", "experience_years", "teaching_languages", "subjects", "legal_name", "address", "country")
        widgets = {
            "public_name": forms.TextInput(attrs={"dir": "auto"}),
            "biography": forms.Textarea(attrs={"rows": 4, "dir": "auto"}),
            "education": forms.Textarea(attrs={"rows": 3, "dir": "auto"}),
            "legal_name": forms.TextInput(attrs={"dir": "auto"}),
            "address": forms.Textarea(attrs={"rows": 2, "dir": "auto"}),
        }


class DocumentForm(forms.Form):
    kind = forms.ChoiceField(label=_("Document type"), choices=ApplicationDocument.Kind.choices)
    file = forms.FileField(label=_("Supporting document"), help_text=_("PDF, JPEG or PNG, up to 10 MB. Documents stay private."))

    def clean_file(self):
        return check_upload(self.cleaned_data["file"])


class ReviewForm(forms.Form):
    decision = forms.ChoiceField(label=_("Decision"), choices=[(ApplicationStatus.APPROVED, _("Approve application")), (ApplicationStatus.CHANGES_REQUESTED, _("Request changes")), (ApplicationStatus.REJECTED, _("Reject application"))])
    note = forms.CharField(label=_("Review comment"), required=False, max_length=2000, widget=forms.Textarea(attrs={"rows": 3, "dir": "auto"}))

    def clean(self):
        data = super().clean()
        if data.get("decision") in (ApplicationStatus.CHANGES_REQUESTED, ApplicationStatus.REJECTED) and not data.get("note", "").strip():
            self.add_error("note", _("Explain what must change or why the application is rejected."))
        return data

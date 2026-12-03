from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.roles import has_role
from contracts.forms import ContractForm
from core.http import private_download, require_reviewer
from .forms import ApplicationForm, DocumentForm, ReviewForm
from .models import ApplicationDocument, ApplicationStatus, TeacherApplication
from .services import add_document, own_application, retire_document, review_application, save_draft, submit_application


def context(application, form=None, upload_form=None):
    return {"application": application, "form": form if form is not None else ApplicationForm(instance=application),
        "upload_form": upload_form if upload_form is not None else DocumentForm(),
        "documents": application.documents.filter(active=True), "reviews": application.reviews.select_related("reviewer")}


@login_required
def application_view(request):
    application = own_application(request.user)
    form = ApplicationForm(request.POST or None, instance=application)
    if request.method == "POST":
        if not application.editable:
            raise PermissionDenied
        if form.is_valid():
            try:
                save_draft(request.user, form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Application details saved. Add documents, then submit for review."))
                return redirect("teaching_application")
    return render(request, "teachers/application.html", context(application, form))


@login_required
@require_POST
def upload_document(request):
    application = own_application(request.user)
    form = DocumentForm(request.POST, request.FILES)
    if form.is_valid():
        try:
            add_document(request.user, form.cleaned_data["kind"], form.cleaned_data["file"])
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Document uploaded privately."))
            return redirect("teaching_application")
    return render(request, "teachers/application.html", context(application, upload_form=form), status=400)


@login_required
@require_POST
def remove_document(request, document_id):
    document = get_object_or_404(ApplicationDocument, pk=document_id)
    if document.application.teacher_id != request.user.pk:
        raise PermissionDenied
    try:
        retire_document(request.user, document_id)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("teaching_application")


@login_required
@require_POST
def submit(request):
    own_application(request.user)
    try:
        submit_application(request.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, _("Application submitted. We will review this version and your documents."))
    return redirect("teaching_application")


@login_required
def download_document(request, document_id):
    document = get_object_or_404(ApplicationDocument.objects.select_related("application"), pk=document_id)
    if document.application.teacher_id != request.user.pk and not has_role(request.user, "administrator"):
        raise PermissionDenied
    extension = document.file.name.rsplit(".", 1)[-1]
    return private_download(request, document, document.file, f"supporting-document.{extension}", document.content_type)


@login_required
def review_queue(request):
    require_reviewer(request.user)
    applications = TeacherApplication.objects.exclude(status=ApplicationStatus.DRAFT).select_related("teacher").order_by("submitted_at")
    return render(request, "teachers/review_queue.html", {"applications": applications})


@login_required
def review_detail(request, application_id):
    require_reviewer(request.user)
    application = get_object_or_404(TeacherApplication.objects.select_related("teacher"), pk=application_id)
    form = ReviewForm(request.POST if request.method == "POST" and request.POST.get("action") == "decide" else None)
    if request.method == "POST":
        if request.POST.get("action") == "begin":
            decision, note = ApplicationStatus.UNDER_REVIEW, ""
        elif request.POST.get("action") == "decide" and form.is_valid():
            decision, note = form.cleaned_data["decision"], form.cleaned_data["note"]
        else:
            decision = None
        if decision:
            try:
                review_application(request.user, application.pk, decision, note)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Review decision saved."))
                return redirect("application_review", application_id=application.pk)
    return render(request, "teachers/review_detail.html", {
        **context(application), "review_form": form, "contract_form": ContractForm(),
        "revisions": application.revisions.all(), "agreements": application.teacher.teaching_contracts.all(),
    })

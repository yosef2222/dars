from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.roles import has_role
from core.http import private_download, require_reviewer
from teachers.models import TeacherApplication
from .forms import AcceptContractForm, ContractForm, EndContractForm, SignedCopyForm
from .models import Contract
from .services import activate_contract, agree_contract, end_contract, generate_contract, record_signed_copy


def visible_contract(user, contract_id):
    contract = get_object_or_404(Contract.objects.select_related("teacher", "template"), pk=contract_id)
    if contract.teacher_id != user.pk and not has_role(user, "administrator"):
        raise PermissionDenied
    return contract


@login_required
def agreement_list(request):
    return render(request, "contracts/list.html", {"agreements": Contract.objects.filter(teacher=request.user)})


@login_required
def detail(request, contract_id):
    contract = visible_contract(request.user, contract_id)
    return render_detail(request, contract)


def render_detail(request, contract, **forms):
    return render(request, "contracts/detail.html", {"agreement": contract, "is_owner": contract.teacher_id == request.user.pk,
        "accept_form": forms.get("accept_form", AcceptContractForm()), "signed_form": forms.get("signed_form", SignedCopyForm()),
        "end_form": forms.get("end_form", EndContractForm())})


@login_required
@require_POST
def generate(request, application_id):
    require_reviewer(request.user)
    application = get_object_or_404(TeacherApplication, pk=application_id)
    form = ContractForm(request.POST)
    if form.is_valid():
        try:
            contract = generate_contract(request.user, application.teacher_id, form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Agreement generated from the approved application."))
            return redirect("agreement_detail", contract_id=contract.pk)
    messages.error(request, _("Agreement could not be generated. Check the form details."))
    return render(request, "contracts/generate.html", {"form": form, "application": application}, status=400)


@login_required
@require_POST
def accept(request, contract_id):
    contract = visible_contract(request.user, contract_id)
    form = AcceptContractForm(request.POST)
    if form.is_valid():
        try:
            agree_contract(request.user, contract_id)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Your agreement to this version has been recorded."))
            return redirect("agreement_detail", contract_id=contract_id)
    return render_detail(request, contract, accept_form=form)


@login_required
@require_POST
def signed_copy(request, contract_id):
    require_reviewer(request.user)
    contract = visible_contract(request.user, contract_id)
    form = SignedCopyForm(request.POST, request.FILES)
    if form.is_valid():
        try:
            record_signed_copy(request.user, contract_id, form.cleaned_data["file"])
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Signed copy recorded. The agreement can now be activated."))
            return redirect("agreement_detail", contract_id=contract_id)
    return render_detail(request, contract, signed_form=form)


@login_required
@require_POST
def activate(request, contract_id):
    require_reviewer(request.user)
    get_object_or_404(Contract, pk=contract_id)
    try:
        activate_contract(request.user, contract_id)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, _("Agreement activated. Eligible offerings can now appear in the catalog."))
    return redirect("agreement_detail", contract_id=contract_id)


@login_required
@require_POST
def end(request, contract_id):
    require_reviewer(request.user)
    contract = visible_contract(request.user, contract_id)
    form = EndContractForm(request.POST)
    if form.is_valid():
        try:
            end_contract(request.user, contract_id, form.cleaned_data["reason"])
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Agreement ended. It no longer qualifies a teacher for the catalog."))
            return redirect("agreement_detail", contract_id=contract_id)
    return render_detail(request, contract, end_form=form)


@login_required
def download(request, contract_id, kind):
    if kind not in ("generated", "signed"):
        from django.http import Http404
        raise Http404
    contract = visible_contract(request.user, contract_id)
    field = contract.signed_copy if kind == "signed" else contract.document
    if not field:
        from django.http import Http404
        raise Http404
    return private_download(request, contract, field, f"agreement-{str(contract.pk)[:8]}-{kind}.pdf", "application/pdf")

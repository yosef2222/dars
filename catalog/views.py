from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _

from core.http import require_reviewer
from reviews.services import public_reviews, with_ratings
from django.core.paginator import Paginator
from .forms import CatalogFilterForm, OfferingForm
from .models import TeacherOffering
from .services import public_offerings, save_offering


def catalog(request):
    form = CatalogFilterForm(request.GET)
    offerings = with_ratings(public_offerings())
    if form.is_valid():
        data = form.cleaned_data
        if data.get("subject"):
            offerings = offerings.filter(program__subject=data["subject"])
        if data.get("program"):
            offerings = offerings.filter(program=data["program"])
        if data.get("language"):
            offerings = offerings.filter(teacher__teaching_application__teaching_languages__contains=[data["language"]])
        if data.get("q"):
            offerings = offerings.filter(teacher__teaching_application__public_name__icontains=data["q"])
    else:
        offerings = offerings.none()
    return render(request, "catalog/list.html", {"filter_form": form, "offerings": offerings})


def teacher_card(request, teacher_id):
    offerings = with_ratings(public_offerings().filter(teacher_id=teacher_id))
    first = offerings.first()
    if first is None:
        from django.http import Http404
        raise Http404
    application = first.teacher.teaching_application
    return render(request, "catalog/teacher.html", {"application": application, "offerings": offerings, "rating": first,
        "reviews": Paginator(public_reviews().filter(teacher_id=teacher_id), 10).get_page(request.GET.get("page"))})


@login_required
def manage(request):
    require_reviewer(request.user)
    form = OfferingForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            save_offering(request.user, form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Catalog offering saved."))
            return redirect("manage_catalog")
    return render(request, "catalog/manage.html", {"form": form, "offerings": TeacherOffering.objects.select_related("teacher__teaching_application", "program__subject"), "visible_offering_ids": set(public_offerings().values_list("pk", flat=True))})

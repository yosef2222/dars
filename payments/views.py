import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from catalog.services import public_offerings
from .forms import PurchaseForm
from .models import LessonCredit, Order
from .providers import require_demo
from .services import create_order, eligible_students, receive_notification, reconcile_order, simulate_payment, visible_orders
from scheduling.services import managed_credits


def payment_context():
    return {"demo_payments": settings.DEBUG and settings.PAYMENTS_MODE == "demo"}


@login_required
def checkout(request, offering_id):
    offering = get_object_or_404(public_offerings(), pk=offering_id)
    students = eligible_students(request.user)
    form = PurchaseForm(request.POST or None, actor=request.user, initial={"checkout_token": uuid.uuid4()})
    if request.method == "POST" and form.is_valid():
        try:
            order = create_order(request.user, offering.pk, form.cleaned_data["student"].pk, form.cleaned_data["checkout_token"])
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("purchase_detail", order_id=order.pk)
    return render(request, "payments/checkout.html", {"offering": offering, "form": form, "can_purchase": students.exists(), **payment_context()})


@login_required
def purchases(request):
    orders = visible_orders(request.user)
    credits = LessonCredit.objects.filter(order__in=orders).select_related("order__student")
    return render(request, "payments/list.html", {"orders": orders, "credits": credits, "available_count": credits.filter(status="available").count(), "bookable_credit_ids": set(managed_credits(request.user).filter(status="available").values_list("pk", flat=True)), **payment_context()})


@login_required
def detail(request, order_id):
    order = get_object_or_404(visible_orders(request.user), pk=order_id)
    return render(request, "payments/detail.html", {"order": order, "is_purchaser": order.purchaser_id == request.user.pk, "can_book": managed_credits(request.user).filter(order=order, status="available").exists(), **payment_context()})


@login_required
@require_POST
def simulate(request, order_id):
    get_object_or_404(Order, pk=order_id, purchaser=request.user, is_demo=True)
    try:
        simulate_payment(request.user, order_id, request.POST.get("outcome"))
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    return redirect("purchase_detail", order_id=order_id)


@login_required
@require_POST
def reconcile(request, order_id):
    get_object_or_404(Order, pk=order_id, purchaser=request.user)
    try:
        updated = reconcile_order(request.user, order_id)
        messages.info(request, _("Payment status checked.") if updated else _("No completed payment has been confirmed yet."))
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    return redirect("purchase_detail", order_id=order_id)


@csrf_exempt
@require_POST
def demo_callback(request):
    # Exemption applies only to authenticated provider notifications, never checkout.
    try:
        require_demo()
    except ValidationError:
        raise Http404 from None
    if int(request.META.get("CONTENT_LENGTH") or 0) > 8192:
        return JsonResponse({"accepted": False}, status=400)
    try:
        accepted = receive_notification(request.body, request.headers.get("Signature", ""))
    except ValidationError:
        return JsonResponse({"accepted": False}, status=400)
    return JsonResponse({"accepted": accepted}, status=200 if accepted else 400)

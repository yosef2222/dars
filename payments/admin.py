from django.contrib import admin

from core.admin import WorkflowReadOnlyAdmin
from .models import CreditEntry, DemoSale, LessonCredit, Order, PaymentAttempt, PaymentReceipt


@admin.register(Order)
class OrderAdmin(WorkflowReadOnlyAdmin):
    list_display = ["id", "purchaser", "student", "amount", "currency", "status", "is_demo"]
    list_filter = ["status", "is_demo"]


for model in (PaymentAttempt, PaymentReceipt, LessonCredit, CreditEntry, DemoSale):
    admin.site.register(model, WorkflowReadOnlyAdmin)

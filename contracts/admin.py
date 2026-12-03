from django.contrib import admin

from core.admin import WorkflowReadOnlyAdmin
from .models import Contract, ContractTemplate


@admin.register(ContractTemplate)
class TemplateAdmin(admin.ModelAdmin):
    list_display = ("title", "version", "language", "enabled")

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(Contract, WorkflowReadOnlyAdmin)

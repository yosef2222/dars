from django.contrib import admin
from django.db.models import FileField


class WorkflowReadOnlyAdmin(admin.ModelAdmin):
    def get_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields if not isinstance(field, FileField)]

    def get_readonly_fields(self, request, obj=None):
        return self.get_fields(request, obj)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

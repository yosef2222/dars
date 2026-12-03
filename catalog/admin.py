from django.contrib import admin

from core.admin import WorkflowReadOnlyAdmin
from .models import Program, Subject, TeacherOffering

admin.site.register(Subject)
admin.site.register(Program)
admin.site.register(TeacherOffering, WorkflowReadOnlyAdmin)

from django.contrib import admin

from core.admin import WorkflowReadOnlyAdmin
from .models import AccessEvent, Classroom


for model in (Classroom, AccessEvent):
    admin.site.register(model, WorkflowReadOnlyAdmin)

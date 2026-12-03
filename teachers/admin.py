from django.contrib import admin

from core.admin import WorkflowReadOnlyAdmin
from .models import ApplicationDocument, ApplicationReview, ApplicationRevision, TeacherApplication

admin.site.register((TeacherApplication, ApplicationDocument, ApplicationReview, ApplicationRevision), WorkflowReadOnlyAdmin)

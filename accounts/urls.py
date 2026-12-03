from django.contrib.auth import views as auth
from django.urls import path, reverse_lazy

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("language/", views.language, name="language"),
    path("register/", views.register, name="register"),
    path("login/", views.AccountLoginView.as_view(), name="login"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("account/", views.dashboard, name="dashboard"),
    path("account/profile/", views.profile, name="profile"),
    path("account/learners/", views.learners, name="learners"),
    path("account/teacher/", views.teacher_dashboard, name="teacher_dashboard"),
    path("account/invitation/<str:token>/", views.accept_invitation, name="accept_invitation"),
    path("account/password/", auth.PasswordChangeView.as_view(template_name="registration/password_form.html", success_url=reverse_lazy("password_change_done")), name="password_change"),
    path("account/password/done/", auth.PasswordChangeDoneView.as_view(template_name="registration/password_change_done.html"), name="password_change_done"),
    path("password-reset/", auth.PasswordResetView.as_view(template_name="registration/password_reset_form.html", email_template_name="emails/password_reset.txt", subject_template_name="emails/password_reset_subject.txt"), name="password_reset"),
    path("password-reset/sent/", auth.PasswordResetDoneView.as_view(template_name="registration/password_reset_done.html"), name="password_reset_done"),
    path("reset/<uidb64>/<token>/", auth.PasswordResetConfirmView.as_view(template_name="registration/password_reset_confirm.html"), name="password_reset_confirm"),
    path("reset/complete/", auth.PasswordResetCompleteView.as_view(template_name="registration/password_reset_complete.html"), name="password_reset_complete"),
]


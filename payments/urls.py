from django.urls import path

from . import views


urlpatterns = [
    path("", views.purchases, name="purchases"),
    path("checkout/<int:offering_id>/", views.checkout, name="purchase_checkout"),
    path("callbacks/demo/", views.demo_callback, name="demo_payment_callback"),
    path("<uuid:order_id>/", views.detail, name="purchase_detail"),
    path("<uuid:order_id>/simulate/", views.simulate, name="purchase_simulate"),
    path("<uuid:order_id>/reconcile/", views.reconcile, name="purchase_reconcile"),
]

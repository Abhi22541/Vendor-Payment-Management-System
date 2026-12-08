from django.urls import path

from . import views

urlpatterns = [
    path("dashboard/", views.DashboardView.as_view(), name="report-dashboard"),
    path("monthly/", views.MonthlyReportView.as_view(), name="report-monthly"),
    path("vendor-wise/", views.VendorReportView.as_view(), name="report-vendor-wise"),
    path("payments/", views.PaymentRegisterView.as_view(), name="report-payments"),
]

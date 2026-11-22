from django.urls import path

from . import views

app_name = "manage"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("readings/", views.readings, name="readings"),
    path("accruals/", views.accruals, name="accruals"),
    path("accruals/new/", views.accrual_create, name="accrual_create"),
    path("accruals/<int:pk>/", views.accrual_detail, name="accrual_detail"),
    path("accruals/<int:pk>/recalc/", views.accrual_recalc, name="accrual_recalc"),
    path("accruals/<int:pk>/issue/", views.accrual_issue, name="accrual_issue"),
    path("accruals/<int:pk>/lines/", views.accrual_add_line, name="accrual_add_line"),
    path("accruals/<int:pk>/payments/", views.payment_create, name="payment_create"),
    path("documents/<int:pk>/", views.document_view, name="document_view"),
    path("tenants/", views.tenants, name="tenants"),
    path("tenants/<int:pk>/max-link/", views.tenant_max_link, name="tenant_max_link"),
    path("max-link/", views.my_max_link, name="my_max_link"),
]

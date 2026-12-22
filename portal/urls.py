from django.urls import path

from . import views

app_name = "portal"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("contracts/", views.contract_list, name="contracts"),
    path("contracts/<int:pk>/", views.contract_detail, name="contract_detail"),
    path("accruals/", views.accrual_list, name="accruals"),
    path("accruals/<int:pk>/", views.accrual_detail, name="accrual_detail"),
    path("readings/", views.reading_list, name="readings"),
    path("readings/new/", views.reading_create, name="reading_create"),
    path("documents/", views.document_list, name="documents"),
    path("documents/<int:pk>/", views.document_view, name="document_view"),
    path("payments/", views.payment_create, name="payment_create"),
    path("max/", views.max_link, name="max_link"),
    path("notifications/", views.notifications, name="notifications"),
    path("team/", views.team, name="team"),
    path("team/new/", views.team_create, name="team_create"),
    path("team/<int:pk>/edit/", views.team_edit, name="team_edit"),
    path("team/<int:pk>/delete/", views.team_delete, name="team_delete"),
]

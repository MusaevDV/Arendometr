from django.urls import path

from . import views

app_name = "manage"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),

    path("landlords/", views.landlords, name="landlords"),
    path("landlords/<int:pk>/edit/", views.landlord_edit, name="landlord_edit"),

    path("team/", views.team, name="team"),
    path("team/new/", views.team_create, name="team_create"),
    path("team/<int:pk>/edit/", views.team_edit, name="team_edit"),
    path("team/<int:pk>/delete/", views.team_delete, name="team_delete"),

    path("buildings/", views.buildings, name="buildings"),
    path("buildings/new/", views.building_create, name="building_create"),
    path("buildings/<int:pk>/", views.building_detail, name="building_detail"),
    path("buildings/<int:pk>/edit/", views.building_edit, name="building_edit"),
    path("buildings/<int:pk>/passport/", views.building_passport, name="building_passport"),
    path(
        "buildings/<int:building_pk>/land-plots/new/",
        views.land_plot_create,
        name="land_plot_create",
    ),
    path(
        "buildings/<int:building_pk>/land-plots/<int:pk>/edit/",
        views.land_plot_edit,
        name="land_plot_edit",
    ),
    path(
        "buildings/<int:building_pk>/land-plots/<int:pk>/delete/",
        views.land_plot_delete,
        name="land_plot_delete",
    ),
    path(
        "buildings/<int:building_pk>/documents/new/",
        views.building_document_create,
        name="building_document_create",
    ),
    path(
        "buildings/<int:building_pk>/documents/<int:pk>/edit/",
        views.building_document_edit,
        name="building_document_edit",
    ),
    path(
        "buildings/<int:building_pk>/documents/<int:pk>/delete/",
        views.building_document_delete,
        name="building_document_delete",
    ),

    path("premises/", views.premises, name="premises"),
    path("premises/new/", views.premise_create, name="premise_create"),
    path("premises/<int:pk>/edit/", views.premise_edit, name="premise_edit"),

    path("tenants/", views.tenants, name="tenants"),
    path("tenants/new/", views.tenant_create, name="tenant_create"),
    path("dadata/inn/", views.inn_lookup, name="inn_lookup"),
    path("dadata/address/", views.address_suggest, name="address_suggest"),
    path("dadata/party/", views.party_suggest, name="party_suggest"),
    path("dadata/bank/", views.bank_lookup, name="bank_lookup"),
    path("tenants/<int:pk>/", views.tenant_detail, name="tenant_detail"),
    path("tenants/<int:pk>/edit/", views.tenant_edit, name="tenant_edit"),
    path("tenants/<int:pk>/account/", views.tenant_create_account, name="tenant_create_account"),
    path("tenants/<int:pk>/max-link/", views.tenant_max_link, name="tenant_max_link"),

    path("contracts/", views.contracts, name="contracts"),
    path("contracts/new/", views.contract_create, name="contract_create"),
    path("contracts/<int:pk>/", views.contract_detail, name="contract_detail"),
    path("contracts/<int:pk>/edit/", views.contract_edit, name="contract_edit"),
    path(
        "contracts/<int:contract_pk>/equipment/new/",
        views.contract_equipment_create,
        name="contract_equipment_create",
    ),
    path(
        "contracts/<int:contract_pk>/equipment/<int:pk>/edit/",
        views.contract_equipment_edit,
        name="contract_equipment_edit",
    ),
    path(
        "contracts/<int:contract_pk>/equipment/<int:pk>/delete/",
        views.contract_equipment_delete,
        name="contract_equipment_delete",
    ),

    path("equipment/", views.equipment, name="equipment"),
    path("equipment/new/", views.equipment_create, name="equipment_create"),
    path("equipment/<int:pk>/edit/", views.equipment_edit, name="equipment_edit"),
    path("equipment/<int:pk>/archive/", views.equipment_archive, name="equipment_archive"),

    path("services/", views.services, name="services"),
    path("services/new/", views.service_create, name="service_create"),
    path("services/<int:pk>/edit/", views.service_edit, name="service_edit"),
    path("services/<int:pk>/tariffs/", views.service_tariffs, name="service_tariffs"),

    path("meters/", views.meters, name="meters"),
    path("meters/new/", views.meter_create, name="meter_create"),
    path("meters/<int:pk>/edit/", views.meter_edit, name="meter_edit"),
    path("building-meters/new/", views.building_meter_create, name="building_meter_create"),
    path(
        "building-meters/<int:pk>/edit/",
        views.building_meter_edit,
        name="building_meter_edit",
    ),

    path("readings/", views.readings, name="readings"),
    path("building-charges/", views.building_charges, name="building_charges"),

    path("accruals/", views.accruals, name="accruals"),
    path("accruals/generate/", views.accrual_generate, name="accrual_generate"),
    path("accruals/new/", views.accrual_create, name="accrual_create"),
    path("accruals/<int:pk>/", views.accrual_detail, name="accrual_detail"),
    path("accruals/<int:pk>/recalc/", views.accrual_recalc, name="accrual_recalc"),
    path("accruals/<int:pk>/issue/", views.accrual_issue, name="accrual_issue"),
    path("accruals/<int:pk>/lines/", views.accrual_add_line, name="accrual_add_line"),
    path("accruals/<int:pk>/payments/", views.payment_create, name="payment_create"),

    path("payments/", views.payments, name="payments"),
    path("payments/new/", views.payment_new, name="payment_new"),
    path("payment-requests/<int:pk>/confirm/", views.payment_request_confirm, name="payment_request_confirm"),
    path("payment-requests/<int:pk>/reject/", views.payment_request_reject, name="payment_request_reject"),
    path("receivables/", views.receivables, name="receivables"),
    path("receivables/export.csv", views.receivables_export, name="receivables_export"),

    path("payables/", views.payables, name="payables"),
    path("payables/new/", views.payable_create, name="payable_create"),
    path("payables/<int:pk>/", views.payable_detail, name="payable_detail"),
    path("payables/<int:pk>/edit/", views.payable_edit, name="payable_edit"),
    path("payables/<int:pk>/payments/", views.payable_payment_create, name="payable_payment_create"),
    path("payables/<int:pk>/delete/", views.payable_delete, name="payable_delete"),
    path("suppliers/", views.suppliers, name="suppliers"),
    path("suppliers/new/", views.supplier_create, name="supplier_create"),
    path("suppliers/<int:pk>/edit/", views.supplier_edit, name="supplier_edit"),
    path("suppliers/<int:pk>/delete/", views.supplier_delete, name="supplier_delete"),
    path("taxes/", views.taxes, name="taxes"),
    path("taxes/new/", views.tax_create, name="tax_create"),
    path("taxes/<int:pk>/edit/", views.tax_edit, name="tax_edit"),
    path("taxes/<int:pk>/pay/", views.tax_pay, name="tax_pay"),
    path("taxes/<int:pk>/delete/", views.tax_delete, name="tax_delete"),

    path("reports/", views.reports, name="reports"),
    path("reports/accruals.csv", views.report_accruals_csv, name="report_accruals_csv"),
    path("reports/payments.csv", views.report_payments_csv, name="report_payments_csv"),
    path("reports/payables.csv", views.report_payables_csv, name="report_payables_csv"),
    path("reports/taxes.csv", views.report_taxes_csv, name="report_taxes_csv"),

    path("documents/", views.documents, name="documents"),
    path("documents/<int:pk>/", views.document_view, name="document_view"),
    path("documents/<int:pk>/send-email/", views.document_send_email, name="document_send_email"),
    path("documents/<int:pk>/send-max/", views.document_send_max, name="document_send_max"),

    path("max-link/", views.my_max_link, name="my_max_link"),
]

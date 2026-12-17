from django.urls import path

from . import exports, views

app_name = "cancellations"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("cases/", views.case_list, name="case_list"),
    path("cases/new/", views.case_create, name="case_create"),
    path("cases/new/preview/", views.case_preview, name="case_preview"),
    path("cases/new/portal-search/", views.portal_search, name="portal_search"),
    path("cases/new/add-insurer/", views.insurer_quick_add, name="insurer_quick_add"),
    path("cases/<int:pk>/", views.case_detail, name="case_detail"),
    path("cases/<int:pk>/edit/", views.case_edit, name="case_edit"),
    path("cases/<int:pk>/send/", views.case_send, name="case_send"),
    path("cases/<int:pk>/close/", views.case_close, name="case_close"),
    path("cases/<int:pk>/undo-auto-confirm/", views.case_undo_auto_confirm, name="case_undo_auto_confirm"),
    path("cases/<int:pk>/portal-check/", views.case_portal_check, name="case_portal_check"),
    path("cases/<int:pk>/portal-certificate/", views.case_portal_certificate, name="case_portal_certificate"),
    path("cases/<int:pk>/follow-up/", views.case_follow_up, name="case_follow_up"),
    path("cases/<int:pk>/documents/", views.document_upload, name="document_upload"),
    path("documents/<int:doc_id>/", views.document_download, name="document_download"),
    path("emails/<int:email_id>/review/", views.email_review, name="email_review"),
    path("unmatched/", views.unmatched_list, name="unmatched_list"),
    path("unmatched/<int:email_id>/", views.unmatched_detail, name="unmatched_detail"),
    path("unmatched/dismiss/", views.unmatched_dismiss, name="unmatched_dismiss"),
    path("insurers/", views.insurer_list, name="insurer_list"),
    path("insurers/new/", views.insurer_create, name="insurer_create"),
    path("insurers/<int:pk>/", views.insurer_edit, name="insurer_edit"),
    path("settings/", views.settings_page, name="settings"),
    path("settings/access/<int:pk>/", views.settings_access, name="settings_access"),
    path("settings/add/", views.settings_add_member, name="settings_add_member"),
    path("exports/confirmed-cancellations.csv", exports.confirmed_csv, name="confirmed_csv"),
    path("api/confirmed-cancellations/", exports.confirmed_api, name="confirmed_api"),
]

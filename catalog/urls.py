from django.urls import path
from . import views
from . import seo
from .about import about
from .datasets import datasets

urlpatterns = [
    path("datasets/", datasets, name="datasets"),
    path("about/", about, name="about"),
    path("google3a1cb70bd95cafaf.html", seo.google_verification, name="google_verification"),
    path("yandex_83a0510fbae1f714.html", seo.yandex_verification, name="yandex_verification"),
    path("robots.txt", seo.robots_txt, name="robots"),
    path("sitemap.xml", seo.sitemap_xml, name="sitemap"),
    path("", views.index, name="index"),
    path("missing-data/", views.missing_data, name="missing_data"),
    path("missing-data/<slug:field>/", views.missing_data_field, name="missing_data_field"),
    path("images/<int:pk>/", views.detail, name="detail"),
    path("images/<int:pk>/ai/analyze/", views.queue_ai_analysis, name="queue_ai_analysis"),
    path("images/<int:pk>/ai/<int:job_id>/apply/", views.apply_ai_suggestions, name="apply_ai_suggestions"),
    path("images/<int:pk>/ai/<int:job_id>/reject/", views.reject_ai_suggestions, name="reject_ai_suggestions"),
    path("images/<int:pk>/history/", views.record_history, name="record_history"),
    path("images/<int:pk>/history/<int:history_id>/restore/", views.restore_record_metadata, name="restore_record_metadata"),
    path("images/<int:pk>/edit/", views.edit_record, name="edit_record"),
    path("images/<int:pk>/replace-image/", views.replace_record_image, name="replace_record_image"),
    path("images/<int:pk>/remove-image/", views.remove_record_image, name="remove_record_image"),
    path("images/<int:pk>/delete/", views.delete_record, name="delete_record"),
    path("images/<int:pk>/segments/preview/", views.segment_preview, name="segment_preview"),
    path("images/<int:pk>/segments/", views.segment_create, name="segment_create"),
    path("images/<int:pk>/segments/<int:segment_id>/edit/", views.segment_edit, name="segment_edit"),
    path("images/<int:pk>/segments/<int:segment_id>/delete/", views.segment_delete, name="segment_delete"),
    path("upload/", views.upload, name="upload"),
    path("imports/", views.imports, name="imports"),
    path("imports/status/", views.import_status, name="import_status"),
    path("moderators/", views.moderators, name="moderators"),
]

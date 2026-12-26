from django.contrib import admin
from .models import AIAnalysisJob, ImageRecord, ImageRecordHistory, ImageSegment, ImportJob


@admin.register(ImageRecord)
class ImageRecordAdmin(admin.ModelAdmin):
    list_display = ("original_path", "category", "subcategory", "concept", "style", "has_image")
    exclude = ("secondary_subject",)
    search_fields = ("original_path", "description", "source", "concept")
    list_filter = ("category", "subcategory", "style")

    @admin.display(boolean=True, description="Файл")
    def has_image(self, obj):
        return bool(obj.image)


@admin.register(ImportJob)
class ImportJobAdmin(admin.ModelAdmin):
    list_display = ("url", "status", "completed", "total", "created_at")
    readonly_fields = ("created_at", "finished_at")


@admin.register(AIAnalysisJob)
class AIAnalysisJobAdmin(admin.ModelAdmin):
    list_display = ("image_record", "status", "model_name", "attempts", "created_at")
    list_filter = ("status", "model_name")
    search_fields = ("image_record__original_path",)
    readonly_fields = (
        "image_record", "requested_by", "reviewed_by", "image_sha256", "model_name",
        "prompt_version", "status", "attempts", "next_attempt_at", "suggestions",
        "original_values", "accepted_fields", "error", "created_at", "finished_at", "reviewed_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ImageSegment)
class ImageSegmentAdmin(admin.ModelAdmin):
    list_display = ("image_record", "description", "created_at")
    search_fields = ("image_record__original_path", "description")


@admin.register(ImageRecordHistory)
class ImageRecordHistoryAdmin(admin.ModelAdmin):
    list_display = ("record_path", "action", "actor_name", "created_at")
    search_fields = ("record_path", "actor_name")
    list_filter = ("action",)
    readonly_fields = ("record_id", "record_path", "actor", "actor_name", "action", "before", "after", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

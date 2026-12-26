from django.conf import settings
from django.db import models


class ImageRecord(models.Model):
    original_path = models.CharField("Путь в датасете", max_length=500, unique=True)
    category = models.CharField("Категория", max_length=200, blank=True)
    subcategory = models.CharField("Подкатегория", max_length=200, blank=True)
    concept = models.CharField("Концепт", max_length=200, blank=True)
    description = models.TextField("Описание", blank=True)
    secondary_subject = models.TextField("Второстепенный субъект", blank=True)
    style = models.CharField("Стиль изображения", max_length=200, blank=True)
    exif = models.JSONField("EXIF", default=dict, blank=True)
    extra_info = models.TextField("Дополнительная информация", blank=True)
    source = models.TextField("Источник", blank=True)
    image = models.FileField("Оригинал", upload_to="originals/", blank=True)
    thumbnail = models.ImageField("Миниатюра", upload_to="thumbs/", blank=True)
    sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    size_bytes = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["original_path"]

    def __str__(self):
        return self.original_path

    def save(self, *args, **kwargs):
        if self.style.strip().casefold() == "фото":
            self.style = "Фотография"
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = set(kwargs["update_fields"]) | {"style"}
        super().save(*args, **kwargs)

    @property
    def filename(self):
        return self.original_path.rsplit("/", 1)[-1]

    @property
    def has_descriptive_metadata(self):
        return any(str(getattr(self, field) or "").strip() for field in (
            "category", "subcategory", "concept", "description",
            "secondary_subject", "style", "extra_info", "source",
        ))

    @property
    def display_image_url(self):
        if not self.image:
            return ""
        if self.image.name.lower().endswith((".tif", ".tiff")) and self.thumbnail:
            return self.thumbnail.url
        return self.image.url


class ImageSegment(models.Model):
    image_record = models.ForeignKey(ImageRecord, on_delete=models.CASCADE, related_name="segments")
    description = models.TextField("Описание сегмента")
    mask = models.ImageField("Маска сегмента", upload_to="segments/")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.image_record.original_path}: {self.description[:80]}"


class ImageRecordHistory(models.Model):
    ACTIONS = [
        ("metadata_updated", "Карточка изменена"),
        ("metadata_restored", "Поля карточки восстановлены"),
        ("image_uploaded", "Изображение загружено"),
        ("image_replaced", "Изображение заменено"),
        ("image_removed", "Изображение удалено"),
        ("card_deleted", "Карточка удалена"),
        ("segment_created", "Сегмент добавлен"),
        ("segment_updated", "Сегмент изменён"),
        ("segment_deleted", "Сегмент удалён"),
    ]
    record_id = models.PositiveBigIntegerField(db_index=True)
    record_path = models.CharField(max_length=500)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    actor_name = models.CharField(max_length=150)
    action = models.CharField(max_length=24, choices=ACTIONS)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.record_path}: {self.get_action_display()}"


class ImportJob(models.Model):
    STATUS_CHOICES = [("pending", "Ожидает"), ("running", "Загружается"), ("done", "Готово"), ("failed", "Ошибка")]
    url = models.URLField(max_length=2000)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="pending")
    total = models.PositiveIntegerField(default=0)
    completed = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class AIAnalysisJob(models.Model):
    STATUS_CHOICES = [
        ("pending", "Ожидает"), ("running", "Анализируется"),
        ("done", "Готово к проверке"), ("failed", "Ошибка"),
        ("stale", "Изображение изменилось"), ("applied", "Принято"),
        ("rejected", "Отклонено"),
    ]
    image_record = models.ForeignKey(ImageRecord, on_delete=models.CASCADE, related_name="ai_jobs")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="requested_ai_jobs")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_ai_jobs")
    image_sha256 = models.CharField(max_length=64)
    model_name = models.CharField(max_length=150)
    prompt_version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="pending")
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    suggestions = models.JSONField(default=dict, blank=True)
    original_values = models.JSONField(default=dict, blank=True)
    accepted_fields = models.JSONField(default=list, blank=True)
    error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [models.UniqueConstraint(
            fields=["image_record", "image_sha256"],
            condition=models.Q(status__in=["pending", "running"]),
            name="one_active_ai_job_per_image",
        )]

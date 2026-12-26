from .models import ImageRecordHistory


METADATA_FIELDS = (
    "original_path", "category", "subcategory", "concept", "description",
    "secondary_subject", "style", "extra_info", "source", "exif",
)


def metadata_snapshot(record):
    return {field: getattr(record, field) for field in METADATA_FIELDS}


def image_snapshot(record):
    return {
        "image": record.image.name,
        "sha256": record.sha256,
        "width": record.width,
        "height": record.height,
        "size_bytes": record.size_bytes,
    }


def log_change(record, actor, action, before=None, after=None):
    before, after = before or {}, after or {}
    if before == after and action != "card_deleted":
        return None
    return ImageRecordHistory.objects.create(
        record_id=record.pk,
        record_path=record.original_path,
        actor=actor if actor and actor.is_authenticated else None,
        actor_name=actor.get_username() if actor and actor.is_authenticated else "Система",
        action=action,
        before=before,
        after=after,
    )

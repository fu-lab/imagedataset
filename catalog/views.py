import json
import uuid
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import Group
from django.contrib.auth.decorators import permission_required
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.functions import Trim
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .ai import AI_FIELDS, FIELD_LABELS, PROMPT_VERSION, api_configured
from .forms import ImageRecordForm
from .history import METADATA_FIELDS, image_snapshot, log_change, metadata_snapshot
from .models import AIAnalysisJob, ImageRecord, ImageRecordHistory, ImageSegment, ImportJob
from .segmentation import SegmentationError, clear_segments, predict_mask
from .seo import public_url, record_metadata
from .services import MAX_IMAGE_BYTES, normalize_path, remove_image, save_image, validate_public_https_url


MISSING_FIELDS = (
    ("category", "Категория"),
    ("subcategory", "Подкатегория"),
    ("concept", "Концепт"),
    ("description", "Описание"),
    ("style", "Стиль изображения"),
    ("extra_info", "Дополнительная информация"),
    ("source", "Источник"),
)
SEARCH_FIELDS = (
    "original_path", "category", "subcategory", "concept", "description",
    "style", "extra_info", "source",
)


def records_missing(field):
    return ImageRecord.objects.alias(field_text=Trim(field)).filter(
        Q(field_text="") | Q(**{f"{field}__isnull": True})
    )


def catalog_return_url(value):
    if not value or len(value) > 2048:
        return "/"
    try:
        parsed = urlsplit(value)
    except ValueError:
        return "/"
    allowed_paths = {"/"} | {
        reverse("missing_data_field", kwargs={"field": field})
        for field, _ in MISSING_FIELDS
    }
    if parsed.scheme or parsed.netloc or parsed.path not in allowed_paths or parsed.fragment:
        return "/"
    return parsed.path + ("?" + parsed.query if parsed.query else "")


def redirect_to_detail(pk, return_to):
    if return_to == "/":
        return redirect("detail", pk=pk)
    return redirect(reverse("detail", kwargs={"pk": pk}) + "?" + urlencode({"return_to": return_to}))


def index(request):
    records = ImageRecord.objects.all()
    folders = sorted({
        path.split("/", 1)[0]
        for path in ImageRecord.objects.values_list("original_path", flat=True)
        if "/" in path
    }, key=str.casefold)
    folder = request.GET.get("folder", "").strip()
    if folder in folders:
        records = records.filter(original_path__startswith=f"{folder}/")
    else:
        folder = ""
    query = request.GET.get("q", "").strip()[:120]
    if query:
        words = [word.casefold() for word in query.split()]
        matching_ids = [
            row[0] for row in records.values_list("pk", *SEARCH_FIELDS)
            if all(any(word in str(value or "").casefold() for value in row[1:]) for word in words)
        ]
        records = records.filter(pk__in=matching_ids)
    categories = list(ImageRecord.objects.annotate(option=Trim("category")).exclude(option="").order_by("option").values_list("option", flat=True).distinct())
    subcategories = list(ImageRecord.objects.annotate(option=Trim("subcategory")).exclude(option="").order_by("option").values_list("option", flat=True).distinct())
    category = request.GET.get("category", "").strip()[:200]
    subcategory = request.GET.get("subcategory", "").strip()[:200]
    if category in categories:
        records = records.alias(category_text=Trim("category")).filter(category_text=category)
    else:
        category = ""
    if subcategory in subcategories:
        records = records.alias(subcategory_text=Trim("subcategory")).filter(subcategory_text=subcategory)
    else:
        subcategory = ""
    status = request.GET.get("status", "")
    if status == "missing":
        records = records.filter(image="")
    elif status == "ready":
        records = records.exclude(image="")
    else:
        status = ""
    style = request.GET.get("style", "")
    if style:
        records = records.filter(style=style)
    stats = {"total": ImageRecord.objects.count(), "ready": ImageRecord.objects.exclude(image="").count()}
    stats["missing"] = stats["total"] - stats["ready"]
    page = Paginator(records, 24).get_page(request.GET.get("page"))
    page_numbers = range(max(1, page.number - 2), min(page.paginator.num_pages, page.number + 2) + 1)
    styles = ImageRecord.objects.exclude(style="").values_list("style", flat=True).distinct().order_by("style")
    pagination_filters = {"q": query, "folder": folder, "category": category,
                          "subcategory": subcategory, "style": style, "status": status}
    pagination_query = urlencode({key: value for key, value in pagination_filters.items() if value})
    pagination_prefix = "?" + (pagination_query + "&" if pagination_query else "") + "page="
    carousel_items = []
    if not request.GET:
        catalog_pages = {
            pk: position // 24 + 1
            for position, pk in enumerate(ImageRecord.objects.order_by("original_path").values_list("pk", flat=True))
        }
        color_records = ImageRecord.objects.filter(
            original_path__startswith="01/", extra_info="Цветная"
        ).exclude(original_path="01/001.jpeg").exclude(image="").exclude(thumbnail="").only("id", "original_path", "concept", "thumbnail")
        carousel_items = [
            {
                "thumbnail": record.thumbnail.url,
                "target": f"/?page={catalog_pages[record.pk]}#card-{record.pk}",
                "label": f"{record.original_path} — {record.concept}" if record.concept else record.original_path,
            }
            for record in color_records
        ]
    return render(request, "catalog/index.html", {
        "page": page, "page_numbers": page_numbers, "stats": stats, "query": query,
        "style": style, "styles": styles, "folder": folder, "folders": folders,
        "category": category, "categories": categories,
        "subcategory": subcategory, "subcategories": subcategories,
        "status": status, "pagination_prefix": pagination_prefix,
        "carousel_items": carousel_items,
        "seo_title": "Каталог изображений | Цифровая культура" if page.number == 1 else f"Каталог изображений — страница {page.number} | Цифровая культура",
        "seo_description": "Коллекция изображений проекта «Цифровая культура»: описания, классификация и источники." if page.number == 1 else f"Каталог изображений проекта «Цифровая культура», страница {page.number}.",
        "seo_noindex": bool(set(request.GET) - {"page"}),
        "canonical_url": public_url(reverse("index") + (f"?page={page.number}" if page.number > 1 else "")) if not (set(request.GET) - {"page"}) else "",
    })


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
def missing_data(request):
    fields = [
        {"slug": field, "label": label, "count": records_missing(field).count()}
        for field, label in MISSING_FIELDS
    ]
    return render(request, "catalog/missing_data.html", {"fields": fields})


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
def missing_data_field(request, field):
    label = dict(MISSING_FIELDS).get(field)
    if label is None:
        raise Http404("Поле не найдено")
    page = Paginator(records_missing(field), 24).get_page(request.GET.get("page"))
    page_numbers = range(max(1, page.number - 2), min(page.paginator.num_pages, page.number + 2) + 1)
    return render(request, "catalog/missing_data_field.html", {
        "field": field,
        "label": label,
        "page": page,
        "page_numbers": page_numbers,
    })


def detail(request, pk):
    record = ImageRecord.objects.filter(pk=pk).first()
    if record is None:
        if "return_to" in request.GET:
            messages.info(request, "Карточка уже удалена или недоступна")
            return redirect(catalog_return_url(request.GET.get("return_to")))
        raise Http404("Карточка не найдена")
    return_to = catalog_return_url(request.GET.get("return_to"))
    return_label = "К списку «Нет данных»" if return_to.startswith("/missing-data/") else "К каталогу"
    next_pk = ImageRecord.objects.filter(pk__gt=record.pk).order_by("pk").values_list("pk", flat=True).first()
    next_url = reverse("detail", kwargs={"pk": next_pk}) + "?" + urlencode({"return_to": return_to}, safe="/") if next_pk else None
    seo_title, seo_description, seo_image_alt = record_metadata(record)
    ai_job = None
    ai_rows = []
    if request.user.has_perm("catalog.change_imagerecord"):
        ai_job = record.ai_jobs.first()
        if ai_job and ai_job.status == "done" and ai_job.image_sha256 == record.sha256:
            ai_rows = [
                {"field": field, "label": FIELD_LABELS[field],
                 "current": getattr(record, field), "suggested": ai_job.suggestions.get(field, "")}
                for field in AI_FIELDS if ai_job.suggestions.get(field, "")
            ]
    return render(request, "catalog/detail.html", {
        "record": record,
        "segments": record.segments.all(),
        "form": ImageRecordForm(instance=record),
        "return_to": return_to,
        "return_label": return_label,
        "next_url": next_url,
        "ai_available": api_configured(),
        "ai_job": ai_job,
        "ai_rows": ai_rows,
        "seo_title": seo_title,
        "seo_description": seo_description,
        "seo_image_alt": seo_image_alt,
        "seo_noindex": not record.image and not record.has_descriptive_metadata,
        "canonical_url": public_url(reverse("detail", kwargs={"pk": record.pk})),
    })


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def queue_ai_analysis(request, pk):
    record = get_object_or_404(ImageRecord, pk=pk)
    return_to = catalog_return_url(request.POST.get("return_to"))
    if not api_configured():
        messages.error(request, "API Qwen пока не настроен")
    elif not record.image or not record.sha256:
        messages.error(request, "Сначала загрузите изображение")
    elif AIAnalysisJob.objects.filter(image_record=record, image_sha256=record.sha256,
                                      status__in=("pending", "running")).exists():
        messages.info(request, "Анализ этого изображения уже выполняется")
    elif AIAnalysisJob.objects.filter(created_at__date=timezone.localdate()).count() >= settings.QWEN_DAILY_JOB_LIMIT:
        messages.error(request, "Дневной лимит запросов к модели достигнут")
    else:
        try:
            AIAnalysisJob.objects.create(
                image_record=record, requested_by=request.user, image_sha256=record.sha256,
                model_name=settings.QWEN_MODEL, prompt_version=PROMPT_VERSION,
                original_values={field: getattr(record, field) for field in AI_FIELDS},
            )
        except IntegrityError:
            messages.info(request, "Анализ этого изображения уже выполняется")
        else:
            messages.success(request, "Изображение добавлено в очередь анализа")
    return redirect_to_detail(pk, return_to)


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def apply_ai_suggestions(request, pk, job_id):
    return_to = catalog_return_url(request.POST.get("return_to"))
    selected = set(request.POST.getlist("fields"))
    if not selected or not selected.issubset(AI_FIELDS):
        messages.error(request, "Выберите поля для заполнения")
        return redirect_to_detail(pk, return_to)
    with transaction.atomic():
        record = get_object_or_404(ImageRecord.objects.select_for_update(), pk=pk)
        job = get_object_or_404(AIAnalysisJob.objects.select_for_update(), pk=job_id, image_record=record)
        if job.status != "done" or not record.image or job.image_sha256 != record.sha256:
            messages.error(request, "Изображение или результат анализа изменились. Обновите страницу")
        elif any(not job.suggestions.get(field) or getattr(record, field) != job.original_values.get(field)
                 for field in selected):
            messages.error(request, "Поля карточки изменились после анализа. Запустите анализ заново")
        else:
            before = metadata_snapshot(record)
            for field in selected:
                setattr(record, field, job.suggestions[field])
            try:
                record.full_clean()
            except ValidationError:
                messages.error(request, "Модель предложила недопустимое значение поля")
            else:
                record.save(update_fields=[*selected, "updated_at"])
                log_change(record, request.user, "metadata_updated", before, metadata_snapshot(record))
                job.status = "applied"
                job.accepted_fields = sorted(selected)
                job.reviewed_by = request.user
                job.reviewed_at = timezone.now()
                job.save(update_fields=["status", "accepted_fields", "reviewed_by", "reviewed_at"])
                messages.success(request, "Выбранные предложения сохранены в карточке")
    return redirect_to_detail(pk, return_to)


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def reject_ai_suggestions(request, pk, job_id):
    return_to = catalog_return_url(request.POST.get("return_to"))
    job = get_object_or_404(AIAnalysisJob, pk=job_id, image_record_id=pk)
    if job.status == "done":
        job.status = "rejected"
        job.reviewed_by = request.user
        job.reviewed_at = timezone.now()
        job.save(update_fields=["status", "reviewed_by", "reviewed_at"])
        messages.success(request, "Предложения отклонены")
    return redirect_to_detail(pk, return_to)


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
def record_history(request, pk):
    record = get_object_or_404(ImageRecord, pk=pk)
    return_to = catalog_return_url(request.GET.get("return_to"))
    detail_url = reverse("detail", kwargs={"pk": pk}) + "?" + urlencode({"return_to": return_to})
    entries = Paginator(ImageRecordHistory.objects.filter(record_id=pk), 20).get_page(request.GET.get("page"))
    field_labels = {field: str(ImageRecord._meta.get_field(field).verbose_name) for field in METADATA_FIELDS}
    for entry in entries:
        entry.changes = [
            (field_labels[field], entry.before.get(field), entry.after.get(field))
            for field in METADATA_FIELDS
            if field in entry.before or field in entry.after
            if entry.before.get(field) != entry.after.get(field)
        ]
        entry.can_restore = entry.action in ("metadata_updated", "metadata_restored") and all(
            field in entry.before for field in METADATA_FIELDS
        )
    return render(request, "catalog/history.html", {"record": record, "entries": entries, "return_to": return_to, "detail_url": detail_url})


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def restore_record_metadata(request, pk, history_id):
    revision = get_object_or_404(ImageRecordHistory, pk=history_id, record_id=pk)
    if revision.action not in ("metadata_updated", "metadata_restored") or not all(
        field in revision.before for field in METADATA_FIELDS
    ):
        raise Http404("Эта запись не содержит предыдущую версию полей")
    try:
        with transaction.atomic():
            record = get_object_or_404(ImageRecord.objects.select_for_update(), pk=pk)
            before = metadata_snapshot(record)
            for field in METADATA_FIELDS:
                setattr(record, field, revision.before[field])
            record.full_clean()
            record.save()
            log_change(record, request.user, "metadata_restored", before, metadata_snapshot(record))
    except (ValidationError, IntegrityError):
        messages.error(request, "Не удалось восстановить поля: проверьте путь и значения карточки")
    else:
        messages.success(request, "Поля карточки восстановлены")
    history_url = reverse("record_history", kwargs={"pk": pk})
    return redirect(history_url + "?" + urlencode({"return_to": catalog_return_url(request.POST.get("return_to"))}))


def segment_request_data(request):
    if len(request.body) > 4096:
        raise ValueError("Слишком длинный запрос")
    data = json.loads(request.body)
    if not isinstance(data, dict):
        raise ValueError("Некорректный запрос")
    return data


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def segment_preview(request, pk):
    record = get_object_or_404(ImageRecord, pk=pk)
    if not record.image or not record.thumbnail:
        return JsonResponse({"error": "В карточке нет изображения"}, status=400)
    try:
        data = segment_request_data(request)
        if data.get("image_sha256") != record.sha256:
            return JsonResponse({"error": "Изображение изменилось. Обновите страницу"}, status=409)
        mask = predict_mask(record, data.get("points"), data.get("box"), data.get("mode", "model"))
    except (ValueError, json.JSONDecodeError, SegmentationError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    import base64
    return JsonResponse({"mask": "data:image/png;base64," + base64.b64encode(mask).decode("ascii")})


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def segment_create(request, pk):
    record = get_object_or_404(ImageRecord, pk=pk)
    if not record.image or not record.thumbnail:
        return JsonResponse({"error": "В карточке нет изображения"}, status=400)
    try:
        data = segment_request_data(request)
        description = data.get("description", "")
        if not isinstance(description, str) or not 1 <= len(description.strip()) <= 2000:
            raise ValueError("Введите описание сегмента (до 2000 знаков)")
        if data.get("image_sha256") != record.sha256:
            return JsonResponse({"error": "Изображение изменилось. Обновите страницу"}, status=409)
        mask = predict_mask(record, data.get("points"), data.get("box"), data.get("mode", "model"))
        record.refresh_from_db()
        if data.get("image_sha256") != record.sha256:
            return JsonResponse({"error": "Изображение изменилось. Обновите страницу"}, status=409)
        segment = ImageSegment(image_record=record, description=description.strip())
        segment.mask.save(f"{uuid.uuid4().hex}.png", ContentFile(mask), save=True)
        log_change(record, request.user, "segment_created", {}, {"id": segment.pk, "description": segment.description})
    except (ValueError, json.JSONDecodeError, SegmentationError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"id": segment.pk, "mask_url": segment.mask.url}, status=201)


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def segment_edit(request, pk, segment_id):
    segment = get_object_or_404(ImageSegment, pk=segment_id, image_record_id=pk)
    description = request.POST.get("description", "").strip()
    if not 1 <= len(description) <= 2000:
        messages.error(request, "Введите описание сегмента (до 2000 знаков)")
    else:
        before = {"id": segment.pk, "description": segment.description}
        segment.description = description
        segment.save(update_fields=["description"])
        log_change(segment.image_record, request.user, "segment_updated", before, {"id": segment.pk, "description": description})
        messages.success(request, "Описание сегмента сохранено")
    return redirect_to_detail(pk, catalog_return_url(request.POST.get("return_to")))


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def segment_delete(request, pk, segment_id):
    segment = get_object_or_404(ImageSegment, pk=segment_id, image_record_id=pk)
    log_change(segment.image_record, request.user, "segment_deleted", {"id": segment.pk, "description": segment.description}, {})
    if segment.mask:
        segment.mask.delete(save=False)
    segment.delete()
    messages.success(request, "Сегмент удалён")
    return redirect_to_detail(pk, catalog_return_url(request.POST.get("return_to")))


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def edit_record(request, pk):
    record = get_object_or_404(ImageRecord, pk=pk)
    before = metadata_snapshot(record)
    form = ImageRecordForm(request.POST, instance=record)
    if form.is_valid():
        with transaction.atomic():
            record = form.save()
            log_change(record, request.user, "metadata_updated", before, metadata_snapshot(record))
        messages.success(request, "Карточка сохранена")
    else:
        messages.error(request, "Проверьте поля карточки: " + "; ".join(form.errors.get_json_data().keys()))
    return redirect_to_detail(pk, catalog_return_url(request.POST.get("return_to")))


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def replace_record_image(request, pk):
    record = get_object_or_404(ImageRecord, pk=pk)
    file = request.FILES.get("image")
    if not file:
        messages.error(request, "Выберите изображение для загрузки")
    elif file.size > MAX_IMAGE_BYTES:
        messages.error(request, "Файл больше 25 МБ")
    else:
        try:
            before = image_snapshot(record)
            changed = save_image(record, file.read())
            if changed:
                log_change(record, request.user, "image_replaced" if before["image"] else "image_uploaded", before, image_snapshot(record))
            messages.success(request, "Изображение загружено" if changed else "Это изображение уже загружено")
        except ValueError as exc:
            messages.error(request, str(exc))
    return redirect_to_detail(pk, catalog_return_url(request.POST.get("return_to")))


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def remove_record_image(request, pk):
    return_to = catalog_return_url(request.POST.get("return_to"))
    record = ImageRecord.objects.filter(pk=pk).first()
    if record is None:
        messages.info(request, "Карточка уже удалена или недоступна")
        return redirect(return_to)
    before = image_snapshot(record)
    if remove_image(record):
        log_change(record, request.user, "image_removed", before, image_snapshot(record))
        if not record.has_descriptive_metadata:
            log_change(record, request.user, "card_deleted", metadata_snapshot(record), {})
            record.delete()
            messages.success(request, "Изображение и пустая карточка удалены")
            return redirect(return_to)
        messages.success(request, "Изображение удалено. Карточка и описание сохранены")
    else:
        messages.info(request, "В этой карточке нет изображения")
    return redirect_to_detail(pk, return_to)


@login_required
@permission_required("catalog.change_imagerecord", raise_exception=True)
@require_POST
def delete_record(request, pk):
    return_to = catalog_return_url(request.POST.get("return_to"))
    record = ImageRecord.objects.filter(pk=pk).first()
    if record is None:
        messages.info(request, "Карточка уже удалена или недоступна")
        return redirect(return_to)
    if record.image or record.thumbnail:
        messages.error(request, "Сначала удалите изображение из карточки")
        return redirect_to_detail(pk, return_to)
    clear_segments(record)
    log_change(record, request.user, "card_deleted", metadata_snapshot(record), {})
    record.delete()
    messages.success(request, "Карточка удалена")
    return redirect(return_to)


@login_required
@permission_required("catalog.add_imagerecord", raise_exception=True)
@require_POST
def upload(request):
    file = request.FILES.get("file")
    if not file:
        return JsonResponse({"error": "Файл не выбран"}, status=400)
    if file.size > MAX_IMAGE_BYTES:
        return JsonResponse({"error": "Файл больше 25 МБ"}, status=400)
    try:
        path = normalize_path(request.POST.get("path") or file.name)
        record, _ = ImageRecord.objects.get_or_create(original_path=path)
        before = image_snapshot(record)
        if save_image(record, file.read()):
            log_change(record, request.user, "image_replaced" if before["image"] else "image_uploaded", before, image_snapshot(record))
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"id": record.pk, "path": record.original_path, "url": record.thumbnail.url})


@login_required
@permission_required("catalog.add_importjob", raise_exception=True)
def imports(request):
    if request.method == "POST":
        url = request.POST.get("url", "").strip()
        try:
            validate_public_https_url(url)
            ImportJob.objects.create(url=url)
            messages.success(request, "Импорт добавлен в очередь")
            return redirect("imports")
        except ValueError as exc:
            messages.error(request, str(exc))
    jobs = ImportJob.objects.all()[:20]
    return render(request, "catalog/imports.html", {"jobs": jobs})


@login_required
@permission_required("catalog.view_importjob", raise_exception=True)
def import_status(request):
    jobs = list(ImportJob.objects.all()[:20].values("id", "url", "status", "total", "completed", "error"))
    return JsonResponse({"jobs": jobs})


@login_required
def moderators(request):
    if not request.user.is_superuser:
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        user.groups.add(Group.objects.get(name="Модераторы"))
        messages.success(request, f"Модератор {user.username} создан")
        return redirect("moderators")
    group = Group.objects.get(name="Модераторы")
    people = get_user_model().objects.filter(groups=group).order_by("username")
    return render(request, "catalog/moderators.html", {"form": form, "people": people})

import hashlib
import io
import ipaddress
import socket
import uuid
from pathlib import Path
from urllib.parse import urlparse

import requests
from django.core.files.base import ContentFile
from PIL import ExifTags, Image, UnidentifiedImageError

from .models import ImageRecord
from .history import image_snapshot, log_change
from .segmentation import clear_segments

MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_PIXELS = 100_000_000
ALLOWED_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "TIFF": "tif"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}


def normalize_path(path):
    path = str(path or "").replace("\\", "/").strip("/")
    parts = [p for p in path.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("Некорректный путь файла")
    if parts[0] == "02" or len(parts) == 1:
        return "02/" + parts[-1] if len(parts) == 1 else "/".join(parts)
    return "/".join(parts)


def save_image(record, data):
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Файл больше 25 МБ")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format
            if fmt not in ALLOWED_FORMATS or probe.width * probe.height > MAX_PIXELS:
                raise ValueError("Неподдерживаемое или слишком большое изображение")
            probe.verify()
        with Image.open(io.BytesIO(data)) as im:
            width, height = im.size
            exif = {}
            for tag, value in im.getexif().items():
                key = ExifTags.TAGS.get(tag, str(tag))
                if isinstance(value, (str, int, float)):
                    exif[str(key)] = value
            thumb = im.copy()
            thumb.thumbnail((640, 640))
            if thumb.mode not in ("RGB", "L"):
                thumb = thumb.convert("RGB")
            out = io.BytesIO()
            thumb.save(out, format="JPEG", quality=82, optimize=True)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError("Не удалось прочитать изображение") from exc

    digest = hashlib.sha256(data).hexdigest()
    if record.sha256 == digest and record.image:
        return False
    old_image = record.image.name
    old_thumb = record.thumbnail.name
    token = uuid.uuid4().hex
    record.image.save(f"{token}.{ALLOWED_FORMATS[fmt]}", ContentFile(data), save=False)
    record.thumbnail.save(f"{token}.jpg", ContentFile(out.getvalue()), save=False)
    record.sha256 = digest
    record.width = width
    record.height = height
    record.size_bytes = len(data)
    record.exif = exif
    record.save()
    clear_segments(record)
    if old_image:
        record.image.storage.delete(old_image)
    if old_thumb:
        record.thumbnail.storage.delete(old_thumb)
    return True


def remove_image(record):
    if not record.image and not record.thumbnail:
        return False
    old_image = record.image.name
    old_thumb = record.thumbnail.name
    image_storage = record.image.storage
    thumb_storage = record.thumbnail.storage
    record.image = ""
    record.thumbnail = ""
    record.sha256 = ""
    record.width = 0
    record.height = 0
    record.size_bytes = 0
    record.exif = {}
    record.save(update_fields=["image", "thumbnail", "sha256", "width", "height", "size_bytes", "exif", "updated_at"])
    clear_segments(record)
    if old_image:
        image_storage.delete(old_image)
    if old_thumb:
        thumb_storage.delete(old_thumb)
    return True


def validate_public_https_url(url):
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError("Нужна публичная ссылка HTTPS")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("Адрес ссылки не найден") from exc
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("Ссылка ведёт на закрытый адрес")
    return parsed


def download_direct_image(url):
    validate_public_https_url(url)
    with requests.get(url, stream=True, timeout=(10, 45), allow_redirects=False) as response:
        response.raise_for_status()
        if response.is_redirect:
            raise ValueError("Прямая ссылка не должна перенаправлять")
        data = bytearray()
        for chunk in response.iter_content(256 * 1024):
            data.extend(chunk)
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError("Файл больше 25 МБ")
        return bytes(data)


def cloud_mail_items(url):
    parsed = urlparse(url)
    if parsed.hostname != "cloud.mail.ru" or parsed.scheme != "https":
        return None
    parts = parsed.path.strip("/").split("/")
    if len(parts) < 3 or parts[0] != "public":
        raise ValueError("Неверная публичная ссылка Облака Mail")
    weblink = "/".join(parts[1:3])
    pending = [("", weblink)]
    visited = set()
    items = []
    total_bytes = 0
    folder_name = ""
    while pending:
        prefix, folder_link = pending.pop(0)
        if folder_link in visited or len(visited) >= 1000:
            raise ValueError("Некорректная структура публичной папки")
        visited.add(folder_link)
        response = requests.get("https://cloud.mail.ru/api/v2/folder", params={"weblink": folder_link}, timeout=30)
        response.raise_for_status()
        payload = response.json()
        body = payload.get("body", {})
        if payload.get("status") != 200 or body.get("kind") != "folder":
            raise ValueError("Публичная папка не найдена")
        if not folder_name:
            folder_name = body["name"]
        for item in body["list"]:
            relative_path = prefix + "/" + item["name"] if prefix else item["name"]
            if item.get("kind") == "folder":
                pending.append((relative_path, item["weblink"]))
            elif item.get("kind") == "file" and Path(item.get("name", "")).suffix.lower() in IMAGE_SUFFIXES:
                items.append({**item, "relative_path": relative_path})
                total_bytes += item.get("size", 0)
                if len(items) > 1000 or total_bytes > 5 * 1024**3:
                    raise ValueError("Превышен лимит импорта: 1000 файлов или 5 ГБ")
    if not items:
        raise ValueError("В публичной папке нет поддерживаемых изображений")
    return folder_name, items


def download_cloud_mail_file(weblink):
    if ".." in weblink or ":" in weblink or weblink.startswith("/") or "\\" in weblink:
        raise ValueError("Некорректный путь в облаке")
    for attempt in range(3):
        dispatcher = requests.get("https://cloud.mail.ru/api/v2/dispatcher", timeout=20).json()
        base = dispatcher["body"]["weblink_get"][0]["url"].rstrip("/")
        with requests.get(base + "/" + weblink, stream=True, timeout=(15, 90)) as response:
            if response.status_code in (403, 404) and attempt < 2:
                continue
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(256 * 1024):
                data.extend(chunk)
                if len(data) > MAX_IMAGE_BYTES:
                    raise ValueError("Файл больше 25 МБ")
            return bytes(data)
    raise ValueError("Файл в облаке недоступен")


def import_url_job(job):
    parsed = validate_public_https_url(job.url)
    cloud = cloud_mail_items(job.url)
    if cloud:
        folder_name, items = cloud
        job.total = len(items)
        job.save(update_fields=["total"])
        errors = []
        for item in items:
            try:
                path = normalize_path(folder_name + "/" + item["relative_path"])
                record, _ = ImageRecord.objects.get_or_create(original_path=path)
                if not record.image:
                    before = image_snapshot(record)
                    if save_image(record, download_cloud_mail_file(item["weblink"])):
                        log_change(record, None, "image_uploaded", before, image_snapshot(record))
            except Exception as exc:
                errors.append(f"{item.get('name', '?')}: {exc}")
            job.completed += 1
            job.save(update_fields=["completed"])
        if errors:
            raise ValueError("; ".join(errors[:15]))
    else:
        filename = parsed.path.rsplit("/", 1)[-1] or "image.jpg"
        record, _ = ImageRecord.objects.get_or_create(original_path=normalize_path(filename))
        before = image_snapshot(record)
        if save_image(record, download_direct_image(job.url)):
            log_change(record, None, "image_replaced" if before["image"] else "image_uploaded", before, image_snapshot(record))
        job.total = job.completed = 1
        job.save(update_fields=["total", "completed"])

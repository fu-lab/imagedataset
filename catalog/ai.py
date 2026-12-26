"""Qwen image-analysis adapter. Model output is always a moderator-reviewed draft."""

import base64
import io
import json
from urllib.parse import urlsplit

import requests
from django.conf import settings
from PIL import Image, ImageOps


PROMPT_VERSION = 1
AI_FIELDS = (
    "category", "subcategory", "concept", "description",
    "style", "extra_info",
)
FIELD_LABELS = {
    "category": "Категория", "subcategory": "Подкатегория",
    "concept": "Концепт", "description": "Описание",
    "style": "Стиль изображения", "extra_info": "Дополнительная информация",
    "visible_text": "Текст на изображении",
}
MAX_LENGTHS = {
    "category": 200, "subcategory": 200, "concept": 200,
    "description": 4000,
    "style": 200, "extra_info": 2000, "visible_text": 2000,
}


class AIServiceError(Exception):
    pass


class AITransientError(AIServiceError):
    pass


def api_configured():
    try:
        parsed = urlsplit(settings.QWEN_API_BASE_URL)
        return bool(
            settings.QWEN_API_KEY and parsed.scheme == "https" and parsed.hostname
            and not parsed.username and not parsed.password and not parsed.query
            and not parsed.fragment and parsed.port in (None, 443)
        )
    except ValueError:
        return False


def image_data_url(record):
    try:
        with record.image.storage.open(record.image.name, "rb") as source:
            with Image.open(source) as image:
                image = ImageOps.exif_transpose(image)
                image.thumbnail((1536, 1536))
                if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                    rgba = image.convert("RGBA")
                    background = Image.new("RGB", rgba.size, "white")
                    background.paste(rgba, mask=rgba.getchannel("A"))
                    image = background
                elif image.mode != "RGB":
                    image = image.convert("RGB")
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=85, optimize=True)
    except (OSError, ValueError) as exc:
        raise AIServiceError("Не удалось подготовить изображение") from exc
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def response_schema():
    properties = {key: {"type": "string", "maxLength": limit} for key, limit in MAX_LENGTHS.items()}
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def clean_suggestions(value):
    if not isinstance(value, dict):
        raise AIServiceError("Модель вернула некорректный ответ")
    cleaned = {}
    for key, limit in MAX_LENGTHS.items():
        text = value.get(key, "")
        if not isinstance(text, str):
            raise AIServiceError("Модель вернула некорректный ответ")
        cleaned[key] = text.strip()[:limit]
    if cleaned["style"].casefold() == "фото":
        cleaned["style"] = "Фотография"
    if cleaned["style"] and cleaned["style"] not in ("Фотография", "Рисунок"):
        cleaned["style"] = ""
    return cleaned


def analyze_image(record):
    if not api_configured():
        raise AIServiceError("API Qwen не настроен")
    categories = list(record.__class__.objects.exclude(category="").values_list("category", flat=True).distinct()[:100])
    subcategories = list(record.__class__.objects.exclude(subcategory="").values_list("subcategory", flat=True).distinct()[:100])
    instruction = (
        "Опиши изображение для культурного датасета на русском языке. "
        "Верни JSON по заданной схеме. Если признак не виден, оставь пустую строку. "
        "Не угадывай автора, источник, дату, место, национальность или личность людей. "
        "Описание должно говорить только о видимых деталях. "
        "Стиль: Фотография или Рисунок. "
        "В visible_text перепиши только отчётливо читаемый текст. "
        f"Используй категории из списка, если подходят: {json.dumps(categories, ensure_ascii=False)}. "
        f"Возможные подкатегории: {json.dumps(subcategories, ensure_ascii=False)}."
    )
    payload = {
        "model": settings.QWEN_MODEL,
        "temperature": 0,
        "max_tokens": 1200,
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "image_metadata", "schema": response_schema(),
        }},
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": instruction},
            {"type": "image_url", "image_url": {"url": image_data_url(record)}},
        ]}],
    }
    try:
        response = requests.post(
            settings.QWEN_API_BASE_URL + "/chat/completions",
            headers={"Authorization": f"Bearer {settings.QWEN_API_KEY}", "Content-Type": "application/json"},
            json=payload, timeout=(10, 90), allow_redirects=False,
        )
    except (requests.Timeout, requests.ConnectionError) as exc:
        raise AITransientError("Сервер модели временно недоступен") from exc
    if response.status_code == 429 or response.status_code >= 500:
        raise AITransientError(f"Сервер модели ответил HTTP {response.status_code}")
    if response.status_code != 200:
        raise AIServiceError(f"API модели отклонил запрос (HTTP {response.status_code})")
    if len(response.content) > 1024 * 1024:
        raise AIServiceError("Ответ модели слишком велик")
    try:
        content = response.json()["choices"][0]["message"]["content"]
        return clean_suggestions(json.loads(content))
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AIServiceError("Модель вернула некорректный ответ") from exc

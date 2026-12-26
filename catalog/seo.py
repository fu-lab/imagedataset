import re
from xml.etree import ElementTree

from django.conf import settings
from django.http import HttpResponse
from django.urls import reverse
from django.utils.text import Truncator

from .models import ImageRecord


SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
IMAGE_NS = "http://www.google.com/schemas/sitemap-image/1.1"
YANDEX_VERIFICATION_TOKEN = "83a0510fbae1f714"


def public_url(path):
    return f"{settings.PUBLIC_SITE_URL}{path}"


def clean_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def record_metadata(record):
    subject = next((text for text in (
        clean_text(record.concept), clean_text(record.description),
        clean_text(record.subcategory), clean_text(record.category),
    ) if text), record.filename)
    title = f"{Truncator(subject.rstrip('.')).chars(75)} — {record.original_path} | Цифровая культура"
    parts = [clean_text(record.description)] if clean_text(record.description) else []
    if not parts:
        parts = [clean_text(value) for value in (
            record.concept, record.subcategory, record.category,
        ) if clean_text(value)]
    source = clean_text(record.source)
    if source and source not in parts:
        parts.append(f"Источник: {source}")
    parts.append(f"Файл {record.original_path} в коллекции «Цифровая культура».")
    description = Truncator(". ".join(part.rstrip(".") for part in parts) + ".").chars(220)
    image_alt = Truncator(subject.rstrip(".")).chars(140)
    return title, description, image_alt


def robots_txt(request):
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        "Clean-param: return_to /images/\n\n"
        f"Sitemap: {public_url(reverse('sitemap'))}\n"
    )
    return HttpResponse(content, content_type="text/plain; charset=utf-8")


def yandex_verification(request):
    response = HttpResponse(
        '<html>\n    <head>\n        <meta http-equiv="Content-Type" content="text/html; charset=UTF-8">\n'
        f'    </head>\n    <body>Verification: {YANDEX_VERIFICATION_TOKEN}</body>\n</html>\n',
        content_type="text/html; charset=utf-8",
    )
    response["X-Robots-Tag"] = "noindex"
    return response


def google_verification(request):
    content = (settings.BASE_DIR / "google3a1cb70bd95cafaf.html").read_bytes()
    return HttpResponse(content, content_type="text/html; charset=utf-8")


def sitemap_xml(request):
    ElementTree.register_namespace("", SITEMAP_NS)
    ElementTree.register_namespace("image", IMAGE_NS)
    root = ElementTree.Element(f"{{{SITEMAP_NS}}}urlset")

    def add_url(path, lastmod=None, image_path=None):
        item = ElementTree.SubElement(root, f"{{{SITEMAP_NS}}}url")
        ElementTree.SubElement(item, f"{{{SITEMAP_NS}}}loc").text = public_url(path)
        if lastmod:
            ElementTree.SubElement(item, f"{{{SITEMAP_NS}}}lastmod").text = lastmod
        if image_path:
            image = ElementTree.SubElement(item, f"{{{IMAGE_NS}}}image")
            ElementTree.SubElement(image, f"{{{IMAGE_NS}}}loc").text = public_url(image_path)

    add_url(reverse("index"))
    add_url(reverse("about"))
    add_url(reverse("datasets"))
    page_count = (ImageRecord.objects.count() + 23) // 24
    for page_number in range(2, page_count + 1):
        add_url(f"{reverse('index')}?page={page_number}")
    for record in ImageRecord.objects.all().iterator(chunk_size=500):
        if record.image or record.has_descriptive_metadata:
            add_url(
                reverse("detail", kwargs={"pk": record.pk}),
                record.updated_at.date().isoformat(),
                record.display_image_url or None,
            )
    response = HttpResponse(
        ElementTree.tostring(root, encoding="utf-8", xml_declaration=True),
        content_type="application/xml; charset=utf-8",
    )
    response["Cache-Control"] = "public, max-age=3600"
    return response


class PrivatePageRobotsMiddleware:
    PRIVATE_PREFIXES = (
        "/admin/", "/login/", "/logout/", "/password/",
        "/missing-data/", "/upload/", "/imports/", "/moderators/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        path = request.path_info
        if path.startswith(self.PRIVATE_PREFIXES) or re.fullmatch(r"/images/\d+/history(?:/.*)?/", path):
            response["X-Robots-Tag"] = "noindex, nofollow"
        return response

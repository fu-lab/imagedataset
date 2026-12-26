import re
from urllib.parse import urlencode

from django import template
from django.urls import reverse
from django.utils.html import escape, format_html
from django.utils.safestring import mark_safe

register = template.Library()
SOURCE_NAME = re.compile(r"\b(01[4-9]|02[0-9]|03[0-4])\.jpeg\b")
SOURCE_QUERY = urlencode(
    {"return_to": "/?q=&folder=02&category=&subcategory=&style=&status="},
    safe="/",
)


@register.filter
def ornament_source_links(description, original_path):
    if not original_path.startswith(("11/", "12/", "13/")):
        return description

    parts = []
    cursor = 0
    for match in SOURCE_NAME.finditer(description):
        parts.append(escape(description[cursor:match.start()]))
        url = reverse("detail", kwargs={"pk": int(match[1])})
        parts.append(format_html('<a href="{}?{}">{}</a>', url, SOURCE_QUERY, match[0]))
        cursor = match.end()
    parts.append(escape(description[cursor:]))
    return mark_safe("".join(parts))

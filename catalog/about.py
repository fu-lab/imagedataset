from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe
from .seo import public_url


@require_safe
def about(request):
    return render(request, "catalog/about.html", {
        "seo_title": "О проекте — Цифровая культура",
        "seo_description": "О проекте «Цифровая культура»: коллекция изображений, описания и источники, изучение марийской культуры и подготовка исследовательских датасетов.",
        "canonical_url": public_url(reverse("about")),
    })

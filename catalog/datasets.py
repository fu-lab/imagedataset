import json
from pathlib import Path
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe
from .seo import public_url

@require_safe
def datasets(request):
    release=json.loads(Path(__file__).with_name('dataset_release.json').read_text())
    return render(request,'catalog/datasets.html',{'release':release,'size_mb':round(release['bytes']/1024/1024,1),'archive_url':'/media/datasets/'+release['filename'],'seo_title':'Датасет «Марийский орнамент» — Цифровая культура','seo_description':'Датасет из папок 02, 12 и 13: изображения, разметка сегментов и инструкция по дообучению YOLO11n-seg.','canonical_url':public_url(reverse('datasets'))})

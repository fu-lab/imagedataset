"""GPU segmentation client and full-resolution line-art region selection."""

import base64
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class SegmentationError(ValueError):
    pass


def predict_mask(record, points, box=None, mode="model"):
    if mode not in ("model", "ink"):
        raise SegmentationError("Некорректный режим выделения")
    if box is not None or mode == "ink":
        return predict_region(record, points, box, mode)

    payload = json.dumps({"thumbnail": record.thumbnail.name, "points": points}).encode("utf-8")
    request = Request("http://127.0.0.1:8765/predict", data=payload, headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=25) as response:
            result = json.load(response)
    except HTTPError as exc:
        try:
            reason = json.load(exc).get("error", "Некорректный запрос")
        except (ValueError, OSError):
            reason = "Некорректный запрос"
        raise SegmentationError(reason) from exc
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise SegmentationError("Сервис выделения временно недоступен") from exc
    try:
        raw = base64.b64decode(result["mask"], validate=True)
        import io
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as mask:
            histogram = mask.convert("RGBA").getchannel("A").histogram()
            coverage = 1 - histogram[0] / (mask.width * mask.height)
        if coverage > .85:
            raise SegmentationError("Выделение захватило почти весь лист. Обведите объект рамкой; для орнамента включите «Штрихи на белом фоне».")
        return raw
    except SegmentationError:
        raise
    except (KeyError, ValueError, OSError) as exc:
        raise SegmentationError("Сервис вернул некорректную маску") from exc


def clear_segments(record):
    for segment in record.segments.all():
        if segment.mask:
            segment.mask.delete(save=False)
        segment.delete()


def predict_region(record, points, box, mode):
    """Full-resolution region selection; never include pixels outside the supplied box."""
    import io
    import math
    from pathlib import Path
    from PIL import Image, ImageChops
    if (not isinstance(box, list) or len(box) != 4
            or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1 for v in box)
            or box[0] >= box[2] or box[1] >= box[3]):
        raise SegmentationError("Обведите нужный орнамент рамкой")
    if not isinstance(points, list) or len(points) > 12:
        raise SegmentationError("Допустимо до 12 точек")
    for p in points:
        if (not isinstance(p, dict) or type(p.get("x")) not in (int, float)
                or type(p.get("y")) not in (int, float)
                or not 0 <= p["x"] <= 1 or not 0 <= p["y"] <= 1 or p.get("label") not in (0, 1)):
            raise SegmentationError("Некорректная точка")
    try:
        with record.image.open("rb") as stream:
            source = Image.open(stream)
            if source.width * source.height > 20000000:
                raise SegmentationError("Изображение слишком большое для выделения рамкой")
            source = source.convert("RGBA")
            white = Image.new("RGBA", source.size, "white")
            white.alpha_composite(source)
            source = white.convert("RGB")
    except SegmentationError:
        raise
    except (OSError, ValueError) as exc:
        raise SegmentationError("Для рамки нужен растровый оригинал PNG или JPEG") from exc
    w, h = source.size
    bounds = (int(box[0]*w), int(box[1]*h), min(w, math.ceil(box[2]*w)), min(h, math.ceil(box[3]*h)))
    crop = source.crop(bounds)
    if min(crop.size) < 4:
        raise SegmentationError("Рамка слишком маленькая")
    if mode == "ink":
        # Preserve disconnected hatching and holes. No dilation or connected-component filtering.
        r, g, b = crop.split()
        darkest = ImageChops.darker(ImageChops.darker(r, g), b)
        alpha = darkest.point(lambda v: 110 if v < 220 else 0)
        if not alpha.getbbox():
            raise SegmentationError("В рамке не найдены штрихи. Выберите область рисунка")
    else:
        selected = []
        for p in points:
            x, y = p["x"]*w, p["y"]*h
            if not bounds[0] <= x < bounds[2] or not bounds[1] <= y < bounds[3]:
                raise SegmentationError("Точки должны находиться внутри рамки")
            selected.append({"x": (x-bounds[0])/crop.width, "y": (y-bounds[1])/crop.height, "label": p["label"]})
        if not any(p["label"] == 1 for p in selected):
            selected.insert(0, {"x": .5, "y": .5, "label": 1})
        if len(selected)>12:
            raise SegmentationError("Добавьте точку внутри объекта")
        encoded = io.BytesIO()
        crop.save(encoded, format="PNG")
        token = Path("/etc/sam2-proxy/token").read_text().strip()
        body = json.dumps({"image": base64.b64encode(encoded.getvalue()).decode(), "points": selected}).encode()
        if len(body)>12000000:
            raise SegmentationError("Выберите рамку меньшего размера")
        req = Request("http://127.0.0.1:9876/predict", data=body,
                      headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
        try:
            with urlopen(req, timeout=25) as response:
                result = json.load(response)
            with Image.open(io.BytesIO(base64.b64decode(result["mask"], validate=True))) as mask:
                if mask.size != crop.size:
                    raise ValueError("Mask size mismatch")
                alpha = mask.convert("RGBA").getchannel("A")
        except (OSError, ValueError, KeyError) as exc:
            raise SegmentationError("Сервис выделения временно недоступен") from exc
    region = Image.new("RGBA", crop.size, (231,58,43,0))
    region.putalpha(alpha)
    canvas = Image.new("RGBA", (w,h))
    canvas.paste(region, bounds[:2])
    output = io.BytesIO()
    canvas.save(output, format="PNG")
    return output.getvalue()

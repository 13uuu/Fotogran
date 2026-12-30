"""Локальная реставрация. Движок загружается только по запросу пользователя."""
import ctypes as ct
from functools import lru_cache
import math
import os
from pathlib import Path
from weakref import finalize

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent
LIB = ROOT if (ROOT / "portrait.dll").exists() else ROOT / "build"
ASSETS = LIB / "assets" if os.name == "nt" else LIB


@lru_cache(maxsize=1)
def _engine():
    win = os.name == "nt"
    runtime = ct.CDLL(str(LIB / ("onnxruntime.dll" if win else "libonnxruntime.so")))
    runtime.OrtGetApiBase.restype = ct.c_void_p
    bridge = ct.CDLL(str(LIB / ("portrait.dll" if win else "portrait.so")))
    bridge.open_model.argtypes = [ct.c_void_p, ct.c_wchar_p if win else ct.c_char_p, ct.c_int, ct.c_char_p]
    bridge.open_model.restype = ct.c_void_p
    bridge.close_model.argtypes = [ct.c_void_p]
    bridge.close_model.restype = None
    bridge.predict.argtypes = [ct.c_void_p, ct.c_int, ct.c_char_p, ct.c_int, ct.c_int,
                               ct.c_void_p, ct.c_size_t, ct.c_char_p]
    return runtime, bridge


class _Model:
    def __init__(self, kind):
        runtime, self.bridge = _engine()
        self.kind = kind
        path = ASSETS / ("yunet.onnx", "gfpgan.onnx", "general.onnx")[kind]
        error = ct.create_string_buffer(512)
        self.handle = self.bridge.open_model(runtime.OrtGetApiBase(),
            str(path) if os.name == "nt" else os.fsencode(path), min(4, os.cpu_count() or 1), error)
        if not self.handle:
            raise RuntimeError(f"Мия не загрузила {path.name}. {error.value.decode(errors='replace')}")
        finalize(self, self.bridge.close_model, self.handle)

    def __call__(self, image):
        if image.mode != "RGB":
            raise ValueError("Требуется RGB")
        width, height = image.size
        if self.kind == 2:
            width, height = width*4, height*4
        result = bytearray(width*height*3 if self.kind else 8400*12*4)
        buf = (ct.c_ubyte * len(result)).from_buffer(result)
        error = ct.create_string_buffer(512)
        if not self.bridge.predict(self.handle, self.kind, image.tobytes(), *image.size, buf, len(result), error):
            raise RuntimeError("Ошибка реставрации. " + error.value.decode(errors="replace"))
        if self.kind == 0:
            return memoryview(result).cast("f")
        return Image.frombytes("RGB", (width, height), result)


_model = lru_cache(maxsize=3)(_Model)


def _faces(image):
    """YuNet. Оставляем одно уверенное предсказание на пару глаз."""
    scale = 640 / max(image.size)
    size = tuple(max(1, round(n*scale)) for n in image.size)
    frame = Image.new("RGB", (640, 640))
    frame.paste(image.resize(size, Image.Resampling.LANCZOS))
    scores = _model(0)(frame)
    candidates = []
    offset = 0
    for step in (8, 16, 32):
        cols = 640 // step
        for i in range(cols*cols):
            index = offset+i
            score = scores[index] * scores[8400+index]
            if score < 0.75**2:
                continue
            start = 16800 + 10*index
            points = [complex(i%cols + scores[j], i//cols + scores[j+1]) * step/scale
                      for j in range(start, start+10, 2)]
            eyes = abs(points[1]-points[0])
            if eyes >= 12 and all(0 <= p.real < image.width and 0 <= p.imag < image.height for p in points):
                candidates.append((score, points, eyes))
        offset += cols*cols
    seen = []
    for _, points, eyes in sorted(candidates, key=lambda x: -x[0]):
        center = (points[0]+points[1])/2
        if all(abs(center-c) > max(eyes, d)*0.7 for c, d in seen):
            seen.append((center, eyes))
            yield points


# Центры глаз, нос и уголки рта из шаблона facexlib для GFPGAN.
_TEMPLATE = (192.98+239.95j, 318.90+240.19j, 256.63+314.02j, 201.26+371.41j, 313.09+371.15j)


def _alignment(points):
    """Подобие z -> a*z + b без зеркального отражения и деформации лица."""
    center = sum(_TEMPLATE)/5
    target = sum(points)/5
    a = sum((p-target)*(q-center).conjugate() for p, q in zip(points, _TEMPLATE))
    a /= sum(abs(q-center)**2 for q in _TEMPLATE)
    b = target - a*center
    # Не подставляем фронтальное лицо в профиль или при неверной разметке.
    if abs(a) < 0.08 or max(abs(a*q+b-p) for p, q in zip(points, _TEMPLATE)) > 32*abs(a):
        return None
    return a, b


def _warp(image, size, a, b):
    return image.transform(size, Image.Transform.AFFINE,
                           (a.real, -a.imag, b.real, a.imag, a.real, b.imag),
                           Image.Resampling.BICUBIC)


def _match_tone(prediction, reference, radius):
    blur = ImageFilter.GaussianBlur(radius)
    change = ImageChops.subtract(reference.filter(blur), prediction.filter(blur), offset=128)
    return ImageChops.add(prediction, change, offset=-128)


def _match_features(reference, candidate):
    """Сравниваем контуры при разной резкости и освещении. Шаг равен 4 пикселям лица."""
    def contours(image):
        small = image.convert("L").reduce(4).filter(ImageFilter.GaussianBlur(1.2))
        return ImageChops.subtract(small, small.filter(ImageFilter.GaussianBlur(4)), offset=128)

    def normalized(image):
        values = image.tobytes()
        mean = sum(values) / len(values)
        norm = math.sqrt(max(1, math.sumprod(values, values) - len(values)*mean*mean))
        return values, mean, norm

    target = contours(candidate)
    w, h = target.size
    area = (5, 5, w-5, h-5)
    src, avg, norm = normalized(contours(reference).crop(area))
    best = -2
    for y in range(-5, 6):
        for x in range(-5, 6):
            tile, m, n = normalized(target.crop((5+x, 5+y, w-5+x, h-5+y)))
            score = (math.sumprod(src, tile) - len(src)*avg*m) / (norm*n)
            if x == y == 0:
                center = score
            if score > best:
                best, shift = score, math.hypot(x, y)
    return center, best-center, shift


def _features_aligned(original, prediction):
    """Проверяем одно и то же лицо до переноса деталей на исходный снимок."""
    def landmarks(image):
        return min(_faces(image), key=lambda pts: abs(pts[2]-_TEMPLATE[2]), default=None)

    before, after = landmarks(original), landmarks(prediction)
    if not before or not after:
        return False
    if any(abs(p-q) > 18 or abs(p-t) > 40 for p, q, t in zip(before, after, _TEMPLATE)):
        return False

    # Отдельно проверяем глаза, уголки и середину рта на локальный сдвиг.
    for point in (before[0], before[1], before[3], before[4], (before[3]+before[4])/2):
        x, y = round(point.real), round(point.imag)
        box = (x-68, y-68, x+68, y+68)
        features = _match_features(original.crop(box), prediction.crop(box))
        # Логистическая регрессия из tools/train_alignment.py, порог вероятности 0,5.
        score = 6.18366941 + math.sumprod(features, (4.81306007, -1.34343705, -4.71071825))
        if features[0] < 0.55 or score < 0:
            return False
    return True


def _restore_face(source, output, a, b):
    crop = _warp(source, (512, 512), a, b)
    prediction = _model(1)(crop)
    if not _features_aligned(crop, prediction):
        return  # Оставляем общую реставрацию кадра без подмены черт лица.
    prediction = _match_tone(prediction, _warp(output, (512, 512), a, b), 14)
    # Применяем мягкую маску только внутри портрета. Трансформируем лишь
    # его прямоугольник, чтобы не выделять весь кадр для каждого человека.
    mask = Image.new("L", (512, 512))
    ImageDraw.Draw(mask).ellipse((99, 55, 413, 459), fill=184)
    mask = mask.filter(ImageFilter.GaussianBlur(25))
    center = a*(256+256j)+b
    radius = 256*abs(a)
    x = max(0, math.floor(center.real-radius))
    y = max(0, math.floor(center.imag-radius))
    size = min(output.width-x, math.ceil(2*radius)), min(output.height-y, math.ceil(2*radius))
    inverse = 1/a, (complex(x, y)-b)/a
    output.paste(_warp(prediction, size, *inverse), (x, y), _warp(mask, size, *inverse))


def _scene(source, progress):
    # Ограничиваем рабочее разрешение и обрабатываем с запасом по краям
    # каждой плитки. Пиксели из запаса в итоговый кадр не попадают.
    scale = min(0.65, 768 / max(source.size))
    w, h = (max(1, round(n*scale)) for n in source.size)
    small = source.resize((w, h), Image.Resampling.LANCZOS)
    output = Image.new("RGB", (4*w, 4*h))
    step, margin = 256, 24
    for y in range(0, h, step):
        for x in range(0, w, step):
            left, top = max(x-margin, 0), max(y-margin, 0)
            right, bottom = min(x+step, w), min(y+step, h)
            tile = small.crop((left, top, min(right+margin, w), min(bottom+margin, h)))
            enhanced = _model(2)(tile)
            box = (x-left, y-top, right-left, bottom-top)
            output.paste(enhanced.crop(tuple(i*4 for i in box)), (4*x, 4*y))
            if progress:
                progress((y*w + right*(bottom-y))/(w*h))
    return output.resize(source.size, Image.Resampling.LANCZOS)


def restore_photo(source, base, progress):
    faces = [t for points in _faces(source) if (t := _alignment(points))]
    split = 0.6 if faces else 1.0
    scene = _scene(source, (lambda t: progress(0.95*t*split)) if progress else None)
    # Сохраняем исходную тональность и часть настоящей фактуры.
    scene = _match_tone(scene, base, min(18, max(4, max(source.size)/140)))
    weight = min(0.68, 0.68 * 2400/max(source.size))
    output = Image.blend(base, scene, weight)
    del scene
    for i, transform in enumerate(faces, 1):
        _restore_face(source, output, *transform)
        if progress:
            progress(0.95 * (split + (1-split)*i/len(faces)))
    if progress:
        progress(1.0)
    return output

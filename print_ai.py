"""Мягкое увеличение фото для печати с локальной субпиксельной сетью."""

from concurrent.futures import ThreadPoolExecutor
import ctypes
from functools import lru_cache
import os
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageStat

ROOT = Path(__file__).resolve().parent
MODEL = ROOT / "assets" / "print.sr"
LIBRARY = ROOT / ("print_sr.dll" if os.name == "nt" else "print_sr.so")
STRIPE_PIXELS = 256 * 1024


def auto_increase(size):
    """Добавляем около 1000 пикселей по длинной стороне, бережно к небольшим снимкам."""
    return min(50, max(5, round(100_000 / max(size))))


def print_size(size, percent):
    if not 0 <= percent <= 50:
        raise ValueError("Увеличение для печати должно быть от 0 до 50 %")
    return tuple((n * (100 + percent) + 50) // 100 for n in size)


@lru_cache(maxsize=2)
def _model(deblur=False):
    weights = ctypes.c_float * 1428
    path = MODEL.with_name("deblur.sr") if deblur else MODEL
    data = path.read_bytes()
    if len(data) != ctypes.sizeof(weights):
        raise ValueError("Повреждена модель для печати")
    predict = ctypes.CDLL(str(LIBRARY)).predict
    predict.argtypes = [ctypes.POINTER(ctypes.c_float), ctypes.c_char_p,
                        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
                        ctypes.c_size_t, ctypes.c_void_p]
    predict.restype = None
    return predict, weights.from_buffer_copy(data)


def _details(gray, size, progress, *, deblur=False):
    predict, weights = _model(deblur)
    w, h = gray.size
    rows = max(1, STRIPE_PIXELS // w)
    src = gray.tobytes()
    dst = bytearray(4*w*h)
    buf = (ctypes.c_ubyte * len(dst)).from_buffer(dst)

    def stripe(top):
        bottom = min(top+rows, h)
        predict(weights, src, w, h, top, bottom, buf)
        return bottom

    # CDLL освобождает GIL. Для каждого пикселя доступно полное окружение 5×5.
    workers = min(4, os.cpu_count() or 1)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for bottom in pool.map(stripe, range(0, h, rows)):
            if progress:
                progress(bottom / h)
    detail = Image.frombuffer("L", (2*w, 2*h), dst, "raw", "L", 0, 1)
    return detail.resize(size, Image.Resampling.LANCZOS)


def _softness(gray):
    # Отношение контраста на двух масштабах. Лёгкое сглаживание подавляет
    # одиночный шум и не даёт ему замаскировать размытие.
    if min(gray.size) < 16:
        return 0
    sample = gray.filter(ImageFilter.GaussianBlur(0.65))

    def contrast(radius):
        diff = ImageChops.difference(sample, sample.filter(ImageFilter.GaussianBlur(radius)))
        return ImageStat.Stat(diff).rms[0]

    wide = contrast(3)
    if wide < 1:
        return 0
    return min(1, max(0, (0.32 - contrast(1)/wide) / 0.18))


def enhance(pixels, percent, progress=None):
    if not percent:
        return pixels
    size = print_size(pixels.size, percent)
    gray = pixels.convert("L")
    if pixels.mode == "RGBA":
        # Скрытые цвета полностью прозрачных пикселей не должны попадать в сеть.
        gray = Image.composite(gray, Image.new("L", pixels.size, 128), pixels.getchannel("A"))
    softness = _softness(gray)
    share = 0.6 if softness else 0.8
    detail = _details(gray, size, (lambda t: progress(share*t)) if progress else None)
    if softness:
        # Вторая сеть оценивает более широкие контуры. Обе карты совмещены
        # с сеткой итогового снимка, включая нечётные размеры.
        scale = 1.25 + 2.0 * softness**3
        coarse = gray.resize(tuple(round(n/scale) for n in gray.size), Image.Resampling.LANCZOS)
        correction = _details(coarse, size, (lambda t: progress(share+0.2*t)) if progress else None,
                              deblur=True)
        # Подавляем слабые поправки и ступеньки, вызванные блоками JPEG.
        correction = correction.filter(ImageFilter.GaussianBlur(0.56 * scale))
        amount = min(1.0, 1.45 * softness)
        correction = correction.point([128 + round((max(0, v-136) + min(0, v-120)) * amount)
                                       for v in range(256)])
        detail = ImageChops.add(detail, correction, offset=-128)
        del correction, coarse
    del gray
    result = pixels.resize(size, Image.Resampling.LANCZOS)
    # Сдерживаем ореолы на резких границах. Для малых увеличений эффект слабее.
    gain = min(0.85, 0.45 + percent / 60)
    limit = 16 + round(8 * softness)
    values = [128 + max(-limit, min(limit, round((v-128)*gain/4))) for v in range(256)]
    w, h = size
    rows = max(1, STRIPE_PIXELS // w)
    for top in range(0, h, rows):
        bottom = min(top+rows, h)
        box = (0, top, w, bottom)
        delta = detail.crop(box).point(values)
        block = result.crop(box)
        if block.mode == "RGBA":
            delta = Image.composite(delta, Image.new("L", delta.size, 128), block.getchannel("A"))
        change = delta.convert(block.mode)
        if block.mode == "RGBA":
            change.putalpha(128)
        result.paste(ImageChops.add(block, change, offset=-128), box)
        if progress:
            progress(0.8 + 0.2 * bottom / h)
    return result

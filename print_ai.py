"""Мягкое увеличение фото для печати с локальной субпиксельной сетью."""

from concurrent.futures import ThreadPoolExecutor
import ctypes
from functools import lru_cache
import os
from pathlib import Path

from PIL import Image, ImageChops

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


@lru_cache(maxsize=1)
def _model():
    weights = ctypes.c_float * 1428
    data = MODEL.read_bytes()
    if len(data) != ctypes.sizeof(weights):
        raise ValueError("Повреждена модель для печати")
    predict = ctypes.CDLL(str(LIBRARY)).predict
    predict.argtypes = [ctypes.POINTER(ctypes.c_float), ctypes.c_char_p,
                        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
                        ctypes.c_size_t, ctypes.c_void_p]
    predict.restype = None
    return predict, weights.from_buffer_copy(data)


def _details(gray, size, progress):
    predict, weights = _model()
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
                progress(0.8 * bottom / h)
    detail = Image.frombuffer("L", (2*w, 2*h), dst, "raw", "L", 0, 1)
    return detail.resize(size, Image.Resampling.LANCZOS)


def enhance(pixels, percent, progress=None):
    if not percent:
        return pixels
    size = print_size(pixels.size, percent)
    gray = pixels.convert("L")
    if pixels.mode == "RGBA":
        # Скрытые цвета полностью прозрачных пикселей не должны попадать в сеть.
        gray = Image.composite(gray, Image.new("L", pixels.size, 128), pixels.getchannel("A"))
    detail = _details(gray, size, progress)
    del gray
    result = pixels.resize(size, Image.Resampling.LANCZOS)
    # Сдерживаем ореолы на резких границах. Для малых увеличений эффект слабее.
    gain = min(0.85, 0.45 + percent / 60)
    values = [128 + max(-16, min(16, round((v-128)*gain/4))) for v in range(256)]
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

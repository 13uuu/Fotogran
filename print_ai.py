"""Локальная коррекция деталей без изменения разрешения."""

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


def _reduce_noise(pixels, gray):
    # Медиана высокочастотного отклика мало зависит от одиночных сильных границ.
    if min(gray.size) < 16:
        return pixels, gray
    kernel = ImageFilter.Kernel((3, 3), (1, -2, 1, -2, 4, -2, 1, -2, 1), scale=3, offset=128)
    high = gray.filter(kernel).crop((1, 1, gray.width-1, gray.height-1))
    noise = ImageStat.Stat(high.point([abs(i-128) for i in range(256)])).median[0]
    if noise <= 4:
        return pixels, gray
    # Смягчаем зерно на ровных участках. Там, где контраст выше уровня
    # шума (волосы, трава, контуры), маска оставляет исходные пиксели.
    low = gray.filter(ImageFilter.GaussianBlur(0.9))
    texture = ImageChops.difference(gray, low).filter(ImageFilter.BoxBlur(3))
    if ImageStat.Stat(texture).median[0] > 0.7 * noise:
        return pixels, gray
    strength = min(0.9, (noise-4)/12)
    mask = texture.point([round(255*strength*max(0, min(1, (0.85 - v/noise)*3)))
                          for v in range(256)])
    if pixels.mode == "RGBA":
        mask = ImageChops.multiply(mask, pixels.getchannel("A"))
        smooth = pixels.convert("RGBa").filter(ImageFilter.GaussianBlur(0.9)).convert("RGBA")
        smooth.putalpha(pixels.getchannel("A"))
    else:
        smooth = pixels.filter(ImageFilter.GaussianBlur(0.9))
    return Image.composite(smooth, pixels, mask), Image.composite(low, gray, mask)


def enhance(pixels, progress=None):
    size = pixels.size
    gray = pixels.convert("L")
    if pixels.mode == "RGBA":
        # Скрытые цвета полностью прозрачных пикселей не должны попадать в сеть.
        gray = Image.composite(gray, Image.new("L", pixels.size, 128), pixels.getchannel("A"))
    pixels, gray = _reduce_noise(pixels, gray)
    softness = _softness(gray)
    share = 0.6 if softness else 0.8
    detail = _details(gray, size, (lambda t: progress(share*t)) if progress else None)
    if softness:
        # Вторая сеть оценивает более широкие контуры. Обе карты совмещены
        # с сеткой итогового снимка, включая нечётные размеры.
        scale = 1.15 + 1.85 * softness**4
        coarse = gray.resize(tuple(round(n/scale) for n in gray.size), Image.Resampling.LANCZOS)
        correction = _details(coarse, size, (lambda t: progress(share+0.2*t)) if progress else None,
                              deblur=True)
        # Подавляем слабые поправки и ступеньки, вызванные блоками JPEG.
        correction = correction.filter(ImageFilter.GaussianBlur(0.38 * scale))
        amount = min(0.9, 1.5 * softness)
        correction = correction.point([128 + round((max(0, v-136) + min(0, v-120)) * amount)
                                       for v in range(256)])
        detail = ImageChops.add(detail, correction, offset=-128)
        del correction, coarse
    del gray
    result = pixels.copy()
    del pixels
    # На резких фото ограничиваем вмешательство. Нечёткие получают
    # более сильную коррекцию, но с ограничением ореолов у контуров.
    gain = 0.35 + 0.8 * softness
    limit = 6 + round(24 * softness)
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

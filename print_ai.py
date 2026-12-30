"""Локальная коррекция деталей без изменения разрешения."""

from concurrent.futures import ThreadPoolExecutor
import ctypes
from functools import lru_cache
import os
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageStat

ROOT = Path(__file__).resolve().parent
MODELS = {"print": ("refine", 1377), "deblur": ("restore", 7460), "jpeg": ("deblock", 1377),
          "recover": ("restore", 7460)}
LIBRARY = ROOT / ("print_sr.dll" if os.name == "nt" else "print_sr.so")
STRIPE_PIXELS = 256 * 1024


@lru_cache(maxsize=len(MODELS))
def _model(name):
    function, count = MODELS[name]
    weights = ctypes.c_float * count
    data = (ROOT / "assets" / f"{name}.sr").read_bytes()
    if len(data) != ctypes.sizeof(weights):
        raise ValueError("Повреждена модель для печати")
    predict = getattr(ctypes.CDLL(str(LIBRARY)), function)
    predict.argtypes = [ctypes.POINTER(ctypes.c_float), ctypes.c_char_p,
                        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
                        ctypes.c_size_t, ctypes.c_void_p]
    predict.restype = None
    return predict, weights.from_buffer_copy(data)


def _details(gray, size, progress, model):
    predict, weights = _model(model)
    upscale = model in ("deblur", "recover")
    w, h = gray.size
    rows = max(1, STRIPE_PIXELS // w)
    src = gray.tobytes()
    dst = bytearray((4 if upscale else 1)*w*h)
    buf = (ctypes.c_ubyte * len(dst)).from_buffer(dst)

    def stripe(top):
        bottom = min(top+rows, h)
        predict(weights, src, w, h, top, bottom, buf)
        return bottom

    # CDLL освобождает GIL. Для каждого пикселя доступно полное окружение.
    workers = min(4, os.cpu_count() or 1)
    if rows >= h:
        stripe(0)
        if progress:
            progress(1)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for bottom in pool.map(stripe, range(0, h, rows)):
                if progress:
                    progress(bottom / h)
    if not upscale:
        return Image.frombuffer("L", gray.size, dst, "raw", "L", 0, 1)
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
        return pixels, gray, False
    kernel = ImageFilter.Kernel((3, 3), (1, -2, 1, -2, 4, -2, 1, -2, 1), scale=3, offset=128)
    high = gray.filter(kernel).crop((1, 1, gray.width-1, gray.height-1))
    noise = ImageStat.Stat(high.point([abs(i-128) for i in range(256)])).median[0]
    if noise < 2:
        return pixels, gray, False
    # Смягчаем зерно на ровных участках. Там, где контраст выше уровня
    # шума (волосы, трава, контуры), маска оставляет исходные пиксели.
    low = gray.filter(ImageFilter.GaussianBlur(0.9))
    texture = ImageChops.difference(gray, low).filter(ImageFilter.BoxBlur(3))
    level = ImageStat.Stat(texture).median[0]
    # JPEG срезает высокие частоты, но равномерное зерно остаётся видно.
    if noise <= 4 and level >= 3:
        hist = texture.histogram()
        if sum(hist[level-1:level+2]) > 0.7 * gray.width * gray.height:
            noise = 2 * level + 4
    if noise <= 4 or level > 0.7 * noise:
        return pixels, gray, False
    strength = min(0.9, (noise-4)/12)
    mask = texture.point([round(255*strength*max(0, min(1, (0.85 - v/noise)*3)))
                          for v in range(256)])
    if pixels.mode == "RGBA":
        mask = ImageChops.multiply(mask, pixels.getchannel("A"))
        smooth = pixels.convert("RGBa").filter(ImageFilter.GaussianBlur(0.9)).convert("RGBA")
        smooth.putalpha(pixels.getchannel("A"))
    else:
        smooth = pixels.filter(ImageFilter.GaussianBlur(0.9))
    return Image.composite(smooth, pixels, mask), Image.composite(low, gray, mask), True


def _recovery_mask(gray, restore):
    """Ищем мягкие контуры локально, чтобы резкий фон не скрыл их."""
    if min(gray.size) < 48:
        return None
    sample = gray.filter(ImageFilter.GaussianBlur(0.94))

    edges = ImageChops.difference(gray, sample)
    if not restore:
        histogram = edges.histogram()
        # Не заменяем ветку для чистых снимков или резкой графики.
        if histogram[0] > gray.width*gray.height/2 or sum(histogram[26:]) > gray.width*gray.height*0.02:
            return None
    peaks = edges.point([255 if v >= 26 else 0 for v in range(256)]).reduce(22)
    del edges

    def contrast(radius):
        diff = ImageChops.difference(sample, sample.filter(ImageFilter.GaussianBlur(radius)))
        # Сохраняем точность в тенях и ограничиваем вклад точечных бликов.
        return diff.point([min(255, v*5) for v in range(256)]).reduce(22)

    fine, wide = contrast(1.15), contrast(3.8)
    weights = bytearray()
    soft = count = 0
    for a, b, peak in zip(fine.tobytes(), wide.tobytes(), peaks.tobytes()):
        ratio = a / max(b, 1)
        if b >= 15:
            count += 1
            if ratio < 0.192 and peak < 5:
                soft += 1
        weight = max(0, min(1, (0.26-ratio)*12))
        if restore:
            weight = 0.55 + 0.45*weight
        weights.append(round(255 * weight * max(0, 1 - peak/8)))
    if not restore and (soft < 4 or soft < 0.43*count):
        return None
    mask = Image.frombytes("L", fine.size, bytes(weights))
    return mask.resize(gray.size, Image.Resampling.BILINEAR,
                       box=(0, 0, gray.width/22, gray.height/22))


def _recover(pixels, gray, mask, progress, restore):
    # Из каждого фрагмента 9×9 сеть предсказывает четыре поправки яркости.
    # Опорное изображение и масштаб совпадают с использованными при обучении.
    low = gray.resize(tuple(n//2 for n in gray.size), Image.Resampling.LANCZOS)
    base = low.resize(gray.size, Image.Resampling.LANCZOS)
    # На крупных кадрах смаз может быть шире шага первой сети.
    # Смешиваем предсказания двух масштабов до применения локальной маски.
    two_scales = restore and min(gray.size) >= 512
    report = (lambda t: progress(t * 0.7)) if two_scales and progress else progress
    residual = _details(low, gray.size, report, "recover")
    if two_scales:
        coarse = gray.resize(tuple(n//3 for n in gray.size), Image.Resampling.LANCZOS)
        report = (lambda t: progress(0.7 + 0.3*t)) if progress else None
        wide = _details(coarse, gray.size, report, "deblur")
        residual = Image.blend(residual, wide, 0.35)
        del wide, coarse
    gain = 0.64 if restore else 0.48
    estimate = ImageChops.add(base, residual.point(
        [128 + round(v*gain) for v in range(-128, 128)]), offset=-128)
    del low, base, residual
    # Приглушаем цветное зерно. Прозрачные границы не размываем.
    if pixels.mode == "RGB":
        smooth = pixels.filter(ImageFilter.GaussianBlur(1.0))
        pixels = Image.composite(smooth, pixels, mask)
        gray = smooth.convert("L")
    delta = ImageChops.subtract(estimate, gray, offset=128)
    return pixels, Image.composite(delta, Image.new("L", gray.size, 128), mask)


def _restore_light(gray, detail, restore):
    """Вернуть контраст в тенях на масштабе, видимом и в уменьшенном фото."""
    radius = min(5, max(1, max(gray.size) / 900))
    smooth = gray.filter(ImageFilter.BoxBlur(radius))
    broad = smooth.filter(ImageFilter.GaussianBlur(radius * 6))
    # Подсветить тени при встречном свете. Игнорируем мелкие блики.
    hist = broad.histogram()
    area = gray.width * gray.height
    backlit = max(0, min(1, (sum(hist[226:])/area - 0.03)/0.045, sum(hist[:115])/(0.25*area)))
    if backlit:
        lift = backlit * (27 if restore else 12)
        curve = [128 + round(lift * max(0, 1 - ((v-98)/97)**2)) for v in range(256)]
        detail = ImageChops.add(detail, smooth.point(curve), offset=-128)
    # Слабые переходы проявляем, на резких границах сводим усиление к нулю.
    if restore:
        amount = min(0.78, max(gray.size) / 1600)
        curve = [128 + round(v * amount * max(0, min(1, (abs(v)-1)/5, (65-abs(v))/35)))
                 for v in range(-128, 128)]
        contrast = ImageChops.subtract(smooth, broad, offset=128).point(curve)
        detail = ImageChops.add(detail, contrast, offset=-128)
    return detail


def enhance(pixels, progress=None, quantization=None, restore=False):
    if not restore or min(pixels.size) < 128:
        return _enhance(pixels, progress, quantization, restore)
    # Цвет под прозрачными пикселями не должен влиять на видимые границы.
    if pixels.mode == "RGBA" and pixels.getchannel("A").getextrema()[0] < 255:
        return _enhance(pixels, progress, quantization, restore)

    from portrait import restore_photo
    source = pixels if pixels.mode == "RGB" else pixels.convert("RGB")
    base = _enhance(source, (lambda t: progress(t*0.15)) if progress else None, quantization, True)
    result = restore_photo(source, base, (lambda t: progress(0.15 + 0.85*t)) if progress else None)
    if pixels.mode == "RGBA":
        result.putalpha(255)
    return result


def _enhance(pixels, progress, quantization, restore):
    size = pixels.size
    gray = pixels.convert("L")
    if pixels.mode == "RGBA":
        # Скрытые цвета полностью прозрачных пикселей не должны попадать в сеть.
        gray = Image.composite(gray, Image.new("L", pixels.size, 128), pixels.getchannel("A"))
    pixels, gray, denoised = _reduce_noise(pixels, gray)
    # Шум и резкие фрагменты могут скрыть размытие в исходном масштабе.
    # На крупных контурах оцениваем его повторно и подбираем шаг сети.
    fine = _softness(gray)
    medium = _softness(gray.reduce(2))
    # При сильном размытии контуры различимы только на третьем масштабе.
    wide = _softness(gray.reduce(4))
    strength = max(fine, min(1, (medium-0.22)*2), (wide-0.55)*2)
    report = (lambda t: progress(0.8*t)) if progress else None
    # Первый коэффициент таблицы JPEG описывает шаг квантования средней
    # яркости блока 8×8. При крупном шаге резкость подчеркнула бы сетку.
    table = (quantization or {}).get(0)
    mask = None
    if medium < 0.60 and wide < 0.45 and (restore or strength < 0.52):
        mask = _recovery_mask(gray, restore)
    recovered = mask is not None
    if recovered:
        pixels, detail = _recover(pixels, gray, mask, report, restore)
        del mask
        gain, limit = 1, 26
    elif strength > 0.24:
        # При обучении радиус размытия составляет около одного шага сети.
        scale = 1.15 + 1.8 * medium + 5.25 * wide**2
        coarse = gray.resize(tuple(round(n/scale) for n in size), Image.Resampling.LANCZOS)
        detail = _details(coarse, size, report, "deblur")
        del coarse
        detail = detail.filter(ImageFilter.GaussianBlur(0.2 * scale))
        gain = min(0.82 if restore else 0.73, strength)
        limit = 6 + round(42 * strength)
    elif table and table[0] >= 8 and not denoised and (table[0] >= 11 or fine == 0):
        detail = _details(gray, size, report, "jpeg")
        gain, limit = 0.21, 16
    else:
        detail = _details(gray, size, report, "print")
        # Одинаково обрабатываем мягкие детали на больших и маленьких снимках.
        soft = min(1, fine * 12)
        gain = 0.04 if denoised else 0.13 * (1 + soft)
        limit = 6 + round(10 * soft)
    # Слабая поправка сети теряется при уменьшении фотографии для просмотра.
    # Добавляем локальный контраст лишь в этом случае. На резких границах
    # плавно уменьшаем поправку, чтобы не создавать светлых ореолов.
    detail = detail.point([128 + round(v * gain) for v in range(-128, 128)])
    correction = ImageStat.Stat(detail).stddev[0]
    if not restore and not denoised and correction < 3:
        radius = max(1, min(6, max(size) / 1150))
        smooth = gray.filter(ImageFilter.BoxBlur(radius))
        local = smooth.filter(ImageFilter.BoxBlur(radius * (15 if correction < 1 else 7)))
        # Отсекаем слабые перепады между блоками JPEG и однородными участками.
        amount = (3 - correction) * (0.04 if table and table[0] >= 5 else 0.11)
        curve = [128 + round(v * amount * max(0, min(1, (abs(v)-3)/6, (52-abs(v))/28)))
                 for v in range(-128, 128)]
        clarity = ImageChops.subtract(smooth, local, offset=128).point(curve)
        detail = ImageChops.add(detail, clarity, offset=-128)
        del smooth, local, clarity
    if min(size) >= 48 and (restore or recovered or strength > 0.24):
        detail = _restore_light(gray, detail, restore)
        if restore:
            limit = 48
    del gray
    result = pixels.copy()
    del pixels
    values = [128 + max(-limit, min(limit, v)) for v in range(-128, 128)]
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

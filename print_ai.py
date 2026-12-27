"""Локальное улучшение для печати. Для запуска модели достаточно Pillow."""

from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter

MODEL = Path(__file__).with_name("assets") / "print.lut"
GRID = 33
# Разности яркости в трёх направлениях. Ноль кодируется значением 128.
FILTERS = [
    ImageFilter.Kernel((3, 3), weights, scale=1, offset=128)
    for weights in (
        (0, 0, 0, -2, 4, -2, 0, 0, 0),
        (0, -2, 0, 0, 4, 0, 0, -2, 0),
        (-1, 0, -1, 0, 4, 0, -1, 0, -1),
    )
]


def auto_increase(size):
    """Добавляем около 1000 пикселей по длинной стороне, бережно к небольшим снимкам."""
    return min(50, max(5, round(100_000 / max(size))))


def print_size(size, percent):
    if not 0 <= percent <= 50:
        raise ValueError("Увеличение для печати должно быть от 0 до 50 %")
    return tuple((n * (100 + percent) + 50) // 100 for n in size)


def features(gray):
    return Image.merge("RGB", tuple(gray.filter(kernel) for kernel in FILTERS))


@lru_cache(maxsize=4)
def _model(percent):
    # Предсказания регрессора упакованы с шагом 1/16 уровня яркости.
    # Интерполяцию между узлами выполняет Pillow в нативном коде.
    gain = 0.4 + percent / 100
    table = []
    for value in MODEL.read_bytes():
        delta = (value - 128) / 16 * gain
        table.extend([(128 + delta) / 255] * 3)
    return ImageFilter.Color3DLUT(GRID, table)


def enhance(pixels, percent, progress=None):
    if not percent:
        return pixels
    size = print_size(pixels.size, percent)
    model = _model(percent)
    result = pixels.resize(size, Image.Resampling.LANCZOS)
    w, h = size
    # Полосы перекрываются на радиус свёртки. По периметру оставляем
    # исходную интерполяцию, поскольку там нет полного окружения 3×3.
    if min(size) < 3:
        return result
    # Яркость берём до внесения поправок, иначе на стыках повторно
    # использовалась бы уже обработанная строка.
    luminance = result.convert("L")
    rows = max(1, (512 * 1024) // w)
    for top in range(1, h-1, rows):
        bottom = min(top+rows, h-1)
        gray = luminance.crop((0, top-1, w, bottom+1))
        change = features(gray).filter(model).crop((1, 1, w-1, bottom-top+1))
        block = result.crop((1, top, w-1, bottom))
        if block.mode == "RGBA":
            change.putalpha(128)
        result.paste(ImageChops.add(block, change, offset=-128), (1, top))
        if progress:
            progress((bottom-1) / (h-2))
    return result

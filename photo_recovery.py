"""Чтение повреждённых снимков. Не меняет глобальные настройки декодеров Pillow."""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
import struct
import zlib

from PIL import Image, ImageOps

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8"
MAX_BYTES = 128 * 1024 * 1024
MAX_PIXELS = 40_000_000


@dataclass
class Recovery:
    image: Image.Image
    detail: str
    partial: bool = False


def _decode(data):
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "BMP", "WEBP", "HEIF")) as photo:
            if photo.width * photo.height > MAX_PIXELS:
                raise RuntimeError("Разрешение выше лимита в 40 Мп.")
            photo.load()
            return ImageOps.exif_transpose(photo)
    except Image.DecompressionBombError as error:
        raise RuntimeError("Разрешение выше лимита в 40 Мп.") from error
    except (OSError, SyntaxError, EOFError, IndexError, struct.error, ValueError, KeyError):
        return None


def _png_chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def _repair_png(data, partial):
    """Пересобираем поток PNG. Для оборванного IDAT оставляем только целые строки."""
    if len(data) < 33 or data[8:16] != b"\0\0\0\rIHDR":
        return None
    header = data[16:29]
    width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", header)
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if not channels or compression or filtering or not 0 < width*height <= MAX_PIXELS:
        return None
    palette = bytearray()
    compressed = bytearray()
    pos = 33
    while pos + 8 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, pos)
        pos += 8
        if kind == b"IDAT":
            compressed.extend(data[pos:pos+size])
        elif kind in (b"PLTE", b"tRNS") and size <= 768 and len(palette) < 1024:
            palette.extend(_png_chunk(kind, data[pos:pos+size]))
        elif kind == b"IEND":
            break
        pos += size + 4
    if not compressed:
        return None

    def rebuild(ihdr, pixels):
        return _decode(PNG + _png_chunk(b"IHDR", ihdr) + palette +
                       _png_chunk(b"IDAT", pixels) + _png_chunk(b"IEND", b""))

    if interlace:
        return None
    stride = 1 + (width * channels * depth + 7) // 8
    if depth not in (1, 2, 4, 8, 16) or stride * height > MAX_BYTES:
        return None
    stream = zlib.decompressobj()
    raw = bytearray()
    for pos in range(0, len(compressed), 16384):
        block = compressed[pos:pos+16384]
        if partial:
            previous = stream.copy()
        try:
            raw.extend(stream.decompress(block, stride*height+1-len(raw)))
        except zlib.error:
            if not partial:
                return None
            # В последнем повреждённом блоке могут остаться целые строки.
            for byte in block:
                try:
                    raw.extend(previous.decompress(bytes([byte]), stride*height+1-len(raw)))
                except zlib.error:
                    break
                if len(raw) > stride*height:
                    return None
            break
        if len(raw) > stride*height:
            return None
        if stream.eof:
            break
    rows = len(raw) // stride
    if not rows:
        return None
    if rows == height and stream.eof:
        photo = rebuild(header, compressed)
        if photo:
            return Recovery(photo, "Пересобрана структура PNG. Проверьте изображение.")
    elif partial:
        ihdr = header[:4] + struct.pack(">I", rows) + header[8:]
        photo = rebuild(ihdr, zlib.compress(memoryview(raw)[:rows*stride], 1))
        if photo:
            return Recovery(photo, f"Прочитано строк PNG — {rows} из {height}.", True)
    return None


def _flat(image):
    extrema = image.getextrema()
    if image.mode == "L":
        return extrema[0] == extrema[1]
    return all(lo == hi for lo, hi in extrema)


def _jpeg(data, partial):
    # Отсутствует маркер начала файла, но сам заголовок сохранился.
    if not data.startswith(JPEG):
        if data[2:3] == b"\xff":
            data = JPEG + data[2:]
        elif data.startswith(b"\xff"):
            data = JPEG + data
        else:
            return None
    scan = data.find(b"\xff\xda")
    if scan < 0:
        return None
    damaged = not data.rstrip(b"\0\r\n ").endswith(b"\xff\xd9") or b"\0"*512 in data[scan:]
    if damaged and not partial:
        return None
    photo = _decode(data + b"\xff\xd9" if damaged else data)
    if not photo:
        return None
    if damaged:
        # При пустом потоке libjpeg может заполнить весь кадр одним серым цветом.
        if _flat(photo):
            return None
        return Recovery(photo, "JPEG повреждён. На месте утраченных данных возможны полосы и серые области.", True)
    return Recovery(photo, "Восстановлен заголовок JPEG. Проверьте снимок.")


def _jpeg_header(reference):
    # Берём только параметры кодека до первого скана. Ни EXIF, ни пиксели образца не нужны.
    if reference:
        with reference.open("rb") as file:
            header = file.read(2*1024*1024)
    else:
        f = BytesIO()
        Image.new("RGB", (8, 8)).save(f, "JPEG", quality=90)
        header = f.getvalue()
    parts = {}
    pos = 2
    while header.startswith(JPEG) and pos+4 <= len(header) and header[pos] == 255:
        code = header[pos+1]
        size = int.from_bytes(header[pos+2:pos+4], "big")
        end = pos+2+size
        if size < 2 or end > len(header):
            break
        if code == 0xda:
            if all(key in parts for key in (0xc0, 0xdb, 0xc4)):
                parts[0xda] = header[pos:end]
                return parts, end
            break
        if code in (0xc0, 0xdb, 0xc4, 0xdd):
            parts.setdefault(code, bytearray()).extend(header[pos:end])
        pos = end
    raise ValueError("Для образца нужен обычный JPEG без прогрессивного сжатия с той же камеры.")


def _scan_offset(data):
    """Ищем начало последовательного JPEG. FF DA встречается и в случайных данных."""
    pattern = rb"\xff\xda\x00(?:\x0c\x03.{6}|\x08\x01..)\x00\x3f\x00"
    for index, match in enumerate(re.finditer(pattern, data, re.S)):
        if index >= 32:
            break
        scan = match.start()
        selectors = match[0][5:-3]
        if len(set(selectors[::2])) != data[scan+4] or any(v & 0xcc for v in selectors[1::2]):
            continue
        if match.end()+8 > len(data):
            continue
        # Вложенный снимок извлекается отдельно, только по разрешению пользователя.
        nesting = data.rfind(JPEG+b"\xff", 1, scan)
        if nesting < 0 or data.find(b"\xff\xd9", nesting, scan) >= 0:
            return scan
    return -1


def _looks_compressed(data, start):
    # Внутри потока JPEG после FF следует 00 либо маркер перезапуска.
    end = min(len(data), start+262144)
    escapes = data.count(b"\xff\x00", start, end)
    return escapes >= 4 and escapes*5 >= 4*data.count(255, start, end)


def _missing_scan(data, reference):
    """Если заголовок скана стёрт, ищем его границу по последней таблице JPEG."""
    frame = data.find(b"\xff\xc0\x00\x11\x08", 0, 2*1024*1024)
    if frame >= 0 and data[frame+9:frame+10] == b"\x03":
        pos = frame+19
        tables = 0
        while data[pos:pos+2] in (b"\xff\xc4", b"\xff\xdd"):
            length = int.from_bytes(data[pos+2:pos+4], "big")
            if not 4 <= length <= 1094:
                break
            tables += data[pos+1] == 0xc4
            pos += 2+length
        if tables and _looks_compressed(data, pos+14):
            ids = data[frame+10:frame+19:3]
            scan = b"\xff\xda\x00\x0c\x03"+bytes((ids[0], 0, ids[1], 17, ids[2], 17))+b"\0\x3f\0"
            return data[:pos]+scan+data[pos+14:]
    if reference:
        parts, start = _jpeg_header(reference)
        # Образец определяет смещение лишь при совпадении с границей стёртого заголовка.
        if (len(data) > start and data.count(0, 0, start) == start and data[start] != 0
                and _looks_compressed(data, start)):
            return JPEG + b"".join(parts.get(key, b"") for key in (0xdb, 0xc0, 0xc4, 0xdd, 0xda)) + data[start:]
    return None


def _rebuild_jpeg(data, reference, scan):
    if scan < 0:
        patched = _missing_scan(data, reference)
        if patched:
            result = _jpeg(patched, True)
            if result and not _flat(result.image):
                return Recovery(result.image, "Заново собран заголовок скана JPEG. Проверьте цвета и границы кадра.", True)
        return None
    start = scan+2+int.from_bytes(data[scan+2:scan+4], "big")
    if data.count(0, start) >= len(data)-start-2:
        return None
    components = data[scan+4]
    frame = data.rfind(b"\xff\xc0", 0, scan)
    if frame < 0 and not reference:
        return None
    parts, _ = _jpeg_header(reference)
    if frame >= 0:
        frame_size = 8+3*components
        if data[frame+2:frame+5] == bytes((0, frame_size, 8)):
            original = data[frame:frame+2+frame_size]
            if reference and original[5:9] != parts[0xc0][5:9]:
                raise ValueError("Размеры снимков различаются. Выберите JPEG такого же разрешения.")
            parts[0xc0] = original
        elif not reference:
            return None
    if len(parts[0xc0]) != 10+3*components:
        return None
    # По возможности сохраняем родные таблицы квантования непосредственно перед SOF.
    quant = data.find(b"\xff\xdb", max(0, frame-280), max(frame, 0))
    if quant >= 0:
        pos = quant
        available = set()
        while data.startswith(b"\xff\xdb", pos):
            length = int.from_bytes(data[pos+2:pos+4], "big")
            if length not in (67, 132, 197, 262):
                break
            available.update(data[pos+4:pos+length+2:65])
            pos += length+2
        if pos == frame and available.issuperset(parts[0xc0][12::3]):
            parts[0xdb] = data[quant:frame]
    # У оптимизированных JPEG таблицы Хаффмана уникальны для каждого кадра.
    huffman = data.find(b"\xff\xc4", max(0, frame), scan)
    if huffman >= 0:
        pos = huffman
        while data.startswith(b"\xff\xc4", pos):
            length = int.from_bytes(data[pos+2:pos+4], "big")
            if not 19 <= length <= 1094:
                break
            pos += length+2
        if pos == scan:
            parts[0xc4] = data[huffman:scan]
    header = JPEG + b"".join(parts.get(key, b"") for key in (0xdb, 0xc0, 0xc4, 0xdd))
    result = _jpeg(header + data[scan:], True)
    if not result or _flat(result.image):
        return None
    method = "по образцу" if reference else "со стандартными таблицами"
    return Recovery(result.image, f"JPEG собран {method}. Проверьте цвета, размеры и целостность кадра.", True)


def _embedded(data, partial):
    """В EXIF и некоторых RAW бывает несколько JPEG разного разрешения."""
    best = None
    start = 1
    for _ in range(16):
        start = data.find(b"\xff\xd8\xff", start)
        if start < 0:
            break
        end = data.find(b"\xff\xd9", start + 3)
        if end < 0:
            tail = _jpeg(data[start:], True) if partial else None
            if tail and not best:
                return Recovery(tail.image, "Найдена часть вложенного JPEG. Возможны серые области.", True)
            break
        photo = _decode(data[start:end+2])
        if photo and (not best or photo.width*photo.height > best.width*best.height):
            best = photo
        start += 3
    if best:
        return Recovery(best, "Извлечена встроенная JPEG-копия. Её разрешение может быть меньше оригинала.", True)


def recover(source: Path, partial: bool, embedded: bool, progress, reference: Path | None = None) -> Recovery:
    progress(4, "Читаю файл…")
    with source.open("rb") as file:
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Для восстановления выберите файл до 128 МБ.")
    zeros = data.count(0)
    if not data or zeros == len(data):
        raise RecoveryError("Файл пуст или содержит только нули. Нужна другая копия файла.", data, zeros, -1, partial, embedded, reference)
    progress(28, "Проверяю структуру снимка…")
    offset = data.find(PNG, 0, 65536)
    if offset > 0 and not data.startswith(JPEG):
        data = data[offset:]
        zeros = data.count(0)
    png = data.startswith(PNG) or data[12:16] == b"IHDR"
    jpeg = data.startswith(JPEG)
    if jpeg:
        result = _jpeg(data, partial)
        if result:
            if not result.partial:
                result.detail = "JPEG читается. Копия сохранена в PNG. Проверьте снимок."
            return result
    else:
        valid = True
        if png:
            try:
                with Image.open(BytesIO(data), formats=("PNG",)) as image:
                    image.verify()
                valid = _png_chunk(b"IEND", b"") in data
            except (OSError, ValueError, SyntaxError, EOFError, struct.error, Image.DecompressionBombError):
                valid = False
        if valid:
            photo = _decode(data)
            if photo:
                return Recovery(photo, "Снимок читается. Создана новая копия в PNG.")
    progress(48, "Восстанавливаю структуру файла…")
    result = _repair_png(data, partial) if png else None
    if not png and not jpeg:
        result = _jpeg(data, partial)
    if result:
        return result
    scan = -1 if png else _scan_offset(data)
    sample_error = None
    if not png:
        # Уцелели таблицы JPEG, но повреждено начало файла до них.
        table = data.find(b"\xff\xdb", 0, 65536)
        if table > 2 and data.find(b"\xff\xd8\xff", 1, table) == -1:
            result = _jpeg(JPEG + data[table:], partial)
            if result:
                return result
        if partial:
            progress(58, "Проверяю таблицы JPEG…")
            try:
                result = _rebuild_jpeg(data, reference, scan)
            except (OSError, ValueError) as error:
                # Неподходящий образец не мешает поиску встроенной копии.
                sample_error = str(error) if isinstance(error, ValueError) else "Не удалось прочитать образец."
            else:
                if result:
                    return result
    if embedded:
        progress(68, "Ищу встроенное изображение…")
        result = _embedded(data, partial)
        if result:
            return result
    if sample_error:
        hint = sample_error
    elif png:
        hint = "Не удалось прочитать строки PNG."
    elif not partial:
        hint = "Попробуйте включить сохранение уцелевшей части кадра."
    elif scan >= 0 and not reference:
        hint = "Сохранился заголовок скана JPEG. Добавьте исправный JPEG с той же камеры и тем же разрешением."
    elif scan >= 0:
        hint = "С образцом прочитать кадр не удалось. Попробуйте соседний снимок той же серии."
    elif _looks_compressed(data, len(data)//2):
        hint = "Есть фрагменты, похожие на JPEG, но начало скана не найдено. Нужна другая копия или диагностика."
    else:
        hint = "Не удалось подтвердить структуру JPEG или PNG. Скопируйте диагностику или проверьте другую копию."
    raise RecoveryError(hint, data, zeros, scan, partial, embedded, reference)


class RecoveryError(ValueError):
    """В отчёте только счётчики и смещения. Пути, EXIF и содержимое файлов исключены."""
    def __init__(self, hint, data, zeros, scan, partial, embedded, reference):
        total = len(data)
        # Только после всех попыток декодирования, включая поиск встроенной копии.
        full = total // 4096
        repetition = ""
        if full >= 32 and zeros < total:
            view = memoryview(data)
            unique = len({view[i:i+4096] for i in range(0, full*4096, 4096)})
            repetition = f"Разных блоков по 4096 байт={unique}/{full}\n"
            if unique*4 <= full:
                hint = (f"Из {full} блоков по 4 КиБ различаются только {unique}. "
                        "Снимок не прочитан. Поищите другую копию на исправном диске.")
        super().__init__(f"{total:,} байт · нулевых байтов {zeros/max(1, total):.1%}.\n{hint}")
        markers = (("SOI", JPEG+b"\xff"), ("DQT", b"\xff\xdb"), ("SOF0", b"\xff\xc0\x00\x11\x08"),
                   ("SOF2", b"\xff\xc2\x00\x11\x08"), ("DHT", b"\xff\xc4"), ("PNG", PNG))
        offsets = " ".join(f"{key}={data.find(code)}" for key, code in markers)
        escaped = data.count(b"\xff\0")
        scan_markers = data.count(b"\xff\xda")
        last_end = data.rfind(b"\xff\xd9")
        # Отдельные участки показывают, где могли сохраниться фрагменты потока.
        blocks = sum(_looks_compressed(data, pos) for pos in range(0, total, 262144))
        self.report = (
            f"Байт={total}, нулей={zeros}, FF={data.count(255)}, FF00={escaped}\n"
            f"{repetition}"
            f"Блоков с признаками JPEG (256 КиБ)={blocks}/{(total+262143)//262144}\n"
            f"Первые совпадения (-1 означает нет): {offsets}\n"
            f"FFDA={scan_markers}, SOS baseline={scan}, последний EOI={last_end}\n"
            f"Часть={int(partial)}, миниатюра={int(embedded)}, образец={int(reference is not None)}"
        )

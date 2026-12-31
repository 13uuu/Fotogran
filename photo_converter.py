"""Фотогрань — конвертер фотографий. Запуск: python photo_converter.py."""

from __future__ import annotations

import errno
import io
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from itertools import count
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Lock, Thread
from tkinter import filedialog, font, simpledialog, ttk

from PIL import Image, ImageCms, ImageDraw, ImageFilter, ImageGrab, ImageMath, ImageOps, ImageTk, features

import print_ai
import photo_recovery

try:
    import fotogran_updates
except ModuleNotFoundError as error:
    if error.name != "fotogran_updates":
        raise
    fotogran_updates = None

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except (ImportError, OSError):
    pillow_heif = None

APP_NAME = "Фотогрань"
APP_ID = "Fotogran.PhotoConverter"
APP_HEADING = "Конвертация фото"
APP_AUTHOR = "13uuu"
APP_SUPPORT = "OpenAI Codex"
APP_VERSION = "2.2.9"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
FORMATS = {
    "HEIC": ("HEIF", (".heic", ".heif"), {"quality": 90}),
    "JPEG": ("JPEG", (".jpg", ".jpeg", ".jpe"), {"quality": 92, "optimize": True}),
    "PNG": ("PNG", (".png",), {}),
    "WebP": ("WEBP", (".webp",), {"quality": 90, "method": 4}),
    "BMP": ("BMP", (".bmp",), {}),
    "PDF": ("PDF", (".pdf",), {"resolution": 300, "quality": 95, "subsampling": 0}),
}
INPUT_FORMATS = tuple(name for name in FORMATS if name != "PDF")
EXTENSION_FORMAT = {
    suffix: name for name in INPUT_FORMATS for suffix in FORMATS[name][1]
}
PHOTO_PATTERNS = tuple(
    f"*{suffix}" for extension in EXTENSION_FORMAT for suffix in (extension, extension.upper())
)
AUTO = "Авто"
DEFAULT_FOLDER = "Конвертация"
SAVE_FORMATS = tuple(
    name for name in FORMATS
    if (name != "HEIC" or pillow_heif is not None and pillow_heif.libheif_info().get("HEIF"))
    and (name != "WebP" or features.check("webp"))
)
WORKERS = min(3, os.cpu_count() or 1)
RESAMPLE = Image.Resampling.LANCZOS
LINK_UNAVAILABLE = {
    errno.EACCES, errno.EPERM, errno.ENOSYS, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP
}

DARK = {
    "bg": "#101115", "card": "#1c1d23", "edge": "#303139", "text": "#f6f7fc",
    "muted": "#adaebd", "button": "#2d2e37", "hover": "#393b49",
    "preview": "#14151b", "accent": "#5954df", "accent_hover": "#6964ee",
    "success": "#8fdaad", "warning": "#ffb397",
}
LIGHT = {
    "bg": "#f3f4f8", "card": "#ffffff", "edge": "#e0e1e9", "text": "#1b1c25",
    "muted": "#585b70", "button": "#edeff5", "hover": "#e2e5f1",
    "preview": "#f6f7fb", "accent": "#534ad6", "accent_hover": "#453bb8",
    "success": "#246941", "warning": "#9d3e2e",
}


def open_folder(directory: Path) -> None:
    """Открывает существующий каталог в системном файловом менеджере."""
    directory = directory.absolute()
    if not directory.is_dir():
        raise FileNotFoundError(f"Папка недоступна или перемещена.\n{directory}")
    if sys.platform == "win32":
        os.startfile(str(directory))
    else:
        command = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([command, str(directory)])


def windows_photo_folder(owner: tk.Tk, initial: Path) -> Path | None:
    import ctypes
    from ctypes import wintypes

    library = Path(__file__).with_name("FotogranFolders.dll")
    if not library.is_file():
        folder = filedialog.askdirectory(
            parent=owner, initialdir=str(initial), title="Выберите папку с фотографиями",
            mustexist=True,
        )
        return Path(folder) if folder else None

    choose = ctypes.WinDLL(str(library)).ChoosePhotoFolder
    choose.argtypes = (
        wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
    )
    choose.restype = ctypes.c_long
    pointer = ctypes.c_void_p()
    filters = ";".join(f"*{extension}" for extension in EXTENSION_FORMAT)
    window = int(str(owner.wm_frame()), 0)
    status = choose(window, str(initial), filters, ctypes.byref(pointer))
    if status < 0:
        status &= 0xFFFFFFFF
        if status == 0x800704C7:
            return None
        raise OSError(f"Не удалось открыть окно выбора папки · 0x{status:08X}")
    if not pointer.value:
        return None
    free = ctypes.windll.ole32.CoTaskMemFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    try:
        return Path(ctypes.wstring_at(pointer))
    finally:
        free(pointer)


def scan_folder(
    source: Path, output: Path, stop: Event
) -> tuple[list[Path], list[str]]:
    """Собирает изображения с сохранением путей относительно исходной папки."""
    problems: list[str] = []
    source_root = source.resolve()
    output_root = output.resolve()
    excluded = None
    if output_root != source_root and output_root.is_relative_to(source_root):
        excluded = output_root

    files: list[Path] = []
    for folder, dirs, names in os.walk(source, onerror=lambda error: problems.append(str(error))):
        if stop.is_set():
            break
        directory = Path(folder)
        relative = directory.relative_to(source)
        dirs[:] = sorted(
            (name for name in dirs if source_root / relative / name != excluded),
            key=str.casefold,
        )
        for name in sorted(names, key=str.casefold):
            if stop.is_set():
                break
            path = directory / name
            if path.suffix.lower() in EXTENSION_FORMAT:
                try:
                    if path.is_file():
                        files.append(path)
                except OSError as error:
                    problems.append(str(error))
    return files, problems


def preview_image(
    path: Path, bounds: tuple[int, int] = (1400, 1000), auto: bool = False, restore: bool = False,
    progress=None,
) -> tuple[Image.Image, tuple[int, int]]:
    with Image.open(path) as original:
        orientation = original.getexif().get(274)
        width, height = original.size
        size = (height, width) if orientation in (5, 6, 7, 8) else (width, height)
        # JPEG может уменьшить изображение ещё на этапе декодирования.
        if not auto:
            original.draft(original.mode, bounds)
        ImageOps.exif_transpose(original, in_place=True)
        if not auto:
            original.thumbnail(bounds, RESAMPLE)
        pixels, _ = prepare_pixels(original, keep_alpha=True)
        if auto:
            # Как при сохранении, оцениваем размытие в исходном разрешении.
            pixels = print_ai.enhance(pixels, progress, getattr(original, "quantization", None), restore)
            pixels.thumbnail(bounds, RESAMPLE)
        return pixels, size


def prepare_pixels(image: Image.Image, keep_alpha: bool) -> tuple[Image.Image, bytes | None]:
    icc = image.info.get("icc_profile")
    if image.mode.startswith("I;16"):
        samples = image.convert("I")
        gray = samples.point(lambda value: value / 257).convert("L")
        key = image.info.get("transparency")
        if isinstance(key, int):
            alpha = ImageMath.lambda_eval(
                lambda args: (args["samples"] != args["key"]) * 255, samples=samples, key=key
            )
            gray.putalpha(alpha.convert("L"))
        image = gray
    if image.mode in {"CMYK", "LAB", "L", "LA", "La"} and icc:
        try:
            srgb = ImageCms.createProfile("sRGB")
            base = image if image.mode in {"CMYK", "LAB"} else image.convert("L")
            pixels = ImageCms.profileToProfile(base, io.BytesIO(icc), srgb, outputMode="RGB")
            if image.has_transparency_data:
                pixels.putalpha(image.convert("RGBA").getchannel("A"))
            icc = ImageCms.ImageCmsProfile(srgb).tobytes()
        except (ImageCms.PyCMSError, OSError, ValueError):
            pixels = image.convert("RGBA" if image.has_transparency_data else "RGB")
            icc = None
    else:
        # Большие RGB/RGBA-снимки уже готовы для кодировщика.
        mode = "RGBA" if image.has_transparency_data else "RGB"
        pixels = image if image.mode == mode else image.convert(mode)
        if image.mode not in {"RGB", "RGBA", "RGBa", "P", "PA", "YCbCr"}:
            icc = None

    if not keep_alpha and pixels.mode == "RGBA":
        opaque = Image.new("RGB", pixels.size, "white")
        opaque.paste(pixels, mask=pixels.getchannel("A"))
        pixels = opaque
    return pixels, icc


def publish_file(temp: Path, destination: Path) -> Path:
    """Выбирает свободное имя, включая при одновременной записи."""
    use_link = sys.platform != "win32"
    for index in count(1):
        target = destination
        if index > 1:
            target = destination.with_name(f"{destination.stem} ({index}){destination.suffix}")
        try:
            if sys.platform == "win32":
                # В Windows rename завершается ошибкой, если имя занято.
                temp.rename(target)
                return target
            if use_link:
                try:
                    os.link(temp, target)
                    return target
                except OSError as error:
                    if error.errno not in LINK_UNAVAILABLE:
                        raise
                    use_link = False
            # Некоторые внешние диски не поддерживают жёсткие ссылки.
            writer = target.open("xb")
            try:
                with writer, temp.open("rb") as reader:
                    shutil.copyfileobj(reader, writer)
            except BaseException:
                target.unlink(missing_ok=True)
                raise
            return target
        except (FileExistsError, IsADirectoryError):
            continue


def conversion_destination(source: Path, relative: Path, output: Path, extension: str) -> Path:
    return output / relative.parent / (source.stem + extension)


def existing_outputs(
    files: tuple[Path, ...], base: Path, output: Path, extensions: tuple[str, ...],
    stop: Event | None = None,
) -> list[Path]:
    targets: dict[Path, set[str]] = {}
    for source in files:
        if stop is not None and stop.is_set():
            return []
        path = conversion_destination(source, source.relative_to(base), output, extensions[0])
        names = targets.setdefault(path.parent, set())
        names.update(path.with_suffix(extension).name.casefold() for extension in extensions)

    matches = []
    for directory, names in targets.items():
        if stop is not None and stop.is_set():
            return []
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if stop is not None and stop.is_set():
                        return []
                    if entry.name.casefold() in names and entry.is_file():
                        matches.append(directory / entry.name)
        except OSError:
            # Папка может ещё не существовать. Ошибки записи покажет отчёт обработки.
            continue
    return sorted(matches, key=lambda path: str(path).casefold())


def convert_image(
    source: Path, relative: Path, output: Path, target: str, auto: bool = False, progress=None,
    restore: bool = False,
) -> Path | None:
    encoder, extensions, defaults = FORMATS[target]
    with Image.open(source) as image:
        if not auto and image.format == encoder and source.suffix.lower() in extensions:
            image.load()
            return None

        ImageOps.exif_transpose(image, in_place=True)
        name = conversion_destination(source, relative, output, extensions[0])
        directory = name.parent
        pixels, icc = prepare_pixels(image, keep_alpha=target in {"PNG", "WebP", "HEIC"})
        options = defaults.copy()
        if auto:
            pixels = print_ai.enhance(pixels, progress, getattr(image, "quantization", None), restore)
            if target == "JPEG":
                # Сохраняем цветовую детализацию при повторном кодировании.
                options.update(quality=95, subsampling=0)
            if target in {"JPEG", "PNG", "BMP"} and image.info.get("dpi"):
                options["dpi"] = image.info["dpi"]
        if target == "PDF":
            # Pillow иначе подставляет в заголовок имя временного файла.
            options.update(title=source.stem, creator=APP_NAME)
        elif target != "BMP":
            if icc:
                options["icc_profile"] = icc
            if image.info.get("exif"):
                options["exif"] = image.info["exif"]
                if auto:
                    exif = image.getexif()
                    for fields, tags in ((exif, (256, 257)), (exif.get_ifd(0x8769), (40962, 40963))):
                        for tag, n in zip(tags, pixels.size):
                            if tag in fields:
                                fields[tag] = n
                    options["exif"] = exif.tobytes()
        if target == "WebP" and pixels.mode == "RGBA":
            options["exact"] = True

        # Сначала полностью кодируем во временный файл в той же папке.
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, suffix=".part", delete=False) as handle:
            temp = Path(handle.name)
        try:
            pixels.save(temp, format=encoder, **options)
            return publish_file(temp, name)
        finally:
            temp.unlink(missing_ok=True)


def make_app_icon() -> Image.Image:
    icon = Image.new("RGBA", (256, 256))
    draw = ImageDraw.Draw(icon)
    draw.rounded_rectangle((4, 4, 251, 251), radius=56, fill="#392f91")
    draw.rounded_rectangle((4, 4, 251, 239), radius=54, fill="#5954df")
    draw.rounded_rectangle((5, 5, 250, 239), radius=53, outline="#a79bfa", width=3)
    draw.rounded_rectangle((60, 53, 206, 170), radius=20, fill="#9b8cff")
    draw.rounded_rectangle(
        (41, 71, 185, 184), radius=19, fill="#34296c", outline="#f8f6ff", width=13
    )
    draw.ellipse((64, 94, 88, 118), fill="#f3edff")
    draw.polygon(
        [(56, 156), (86, 128), (104, 145), (133, 111), (171, 151), (171, 168), (56, 168)],
        fill="#c6bcff",
    )
    draw.ellipse((143, 143, 230, 230), fill="#211852", outline="#ad9fff", width=5)
    draw.line([(164, 186), (206, 186)], fill="#ffffff", width=11)
    draw.line([(188, 168), (206, 186), (188, 204)], fill="#ffffff", width=11, joint="curve")
    return icon


def register_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    try:
        set_app_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [wintypes.LPCWSTR]
        set_app_id.restype = ctypes.c_long
        set_app_id(APP_ID)
    except (AttributeError, OSError):
        pass


def set_caption_colors(window: tk.Tk | tk.Toplevel, palette: dict[str, str], dark: bool) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    try:
        # До создания системной рамки Tk возвращает здесь HWND клиентской области.
        hwnd = int(str(window.wm_frame()), 0)
        if not hwnd or hwnd == window.winfo_id():
            return False

        set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
        set_attribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        set_attribute.restype = ctypes.c_long

        # Атрибут 19 использовался ранними сборками Windows 10.
        enabled = wintypes.BOOL(dark)
        if set_attribute(hwnd, 20, ctypes.byref(enabled), ctypes.sizeof(enabled)) != 0:
            set_attribute(hwnd, 19, ctypes.byref(enabled), ctypes.sizeof(enabled))
        for attribute, hex_color in ((35, palette["bg"]), (36, palette["text"])):
            red, green, blue = bytes.fromhex(hex_color[1:])
            color = wintypes.DWORD(red | (green << 8) | (blue << 16))
            set_attribute(hwnd, attribute, ctypes.byref(color), ctypes.sizeof(color))

        redraw = ctypes.windll.user32.RedrawWindow
        redraw.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.HRGN, wintypes.UINT]
        redraw.restype = wintypes.BOOL
        redraw(hwnd, None, None, 0x0400 | 0x0100 | 0x0001)  # FRAME | UPDATENOW | INVALIDATE
    except (AttributeError, OSError, ValueError, tk.TclError):
        return False
    return True


def folder_entries(directory: Path) -> list[tuple[str, bool]]:
    entries = []
    with os.scandir(directory) as listing:
        for item in listing:
            try:
                if item.is_dir():
                    entries.append((item.name, True))
                elif item.is_file():
                    entries.append((item.name, False))
            except OSError:
                continue
    return sorted(entries, key=lambda item: (not item[1], item[0].casefold()))


class FolderPicker:
    def __init__(
        self, app: ConverterApp, title: str, initial: Path, *, allow_create: bool = False
    ) -> None:
        self.app = app
        self.dialog = app.create_dialog(title)
        self.dialog.geometry("800x454")
        self.dialog.minsize(630, 400)
        self.dialog.protocol("WM_DELETE_WINDOW", self.close)
        self.dialog.bind("<Escape>", lambda _event: self.close())
        self.dialog.bind("<Destroy>", self.on_destroy, add="+")
        self.directory: Path | None = None
        self.result: Path | None = None
        self.entries: dict[str, bool] = {}
        self.list_job: tuple[Path, Future] | None = None
        self.preview_job: tuple[str, Future] | None = None
        self.photo: ImageTk.PhotoImage | None = None
        self.timer: str | None = None
        self.location = tk.StringVar(self.dialog)
        self.status = tk.StringVar(self.dialog)
        self.preview_text = tk.StringVar(self.dialog, value="Выберите фотографию")

        body = ttk.Frame(self.dialog, style="Card.TFrame", padding=14)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, minsize=228)
        body.rowconfigure(1, weight=1)

        address = ttk.Frame(body, style="Card.TFrame")
        address.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        address.columnconfigure(3, weight=1)
        self.up_button = ttk.Button(address, text="Вверх", command=self.go_up, state="disabled")
        self.up_button.grid(row=0, column=0, padx=(0, 5))
        ttk.Button(address, text="Домой", command=lambda: self.navigate(Path.home())).grid(
            row=0, column=1, padx=(0, 7)
        )
        if sys.platform == "win32" and hasattr(os, "listdrives"):
            drives = ttk.Combobox(address, values=os.listdrives(), width=7, state="readonly")
            drives.set("Диски")
            drives.grid(row=0, column=2, padx=(0, 7))
            drives.bind("<<ComboboxSelected>>", lambda _event: self.navigate(Path(drives.get())))
        path_input = ttk.Entry(address, textvariable=self.location)
        path_input.grid(row=0, column=3, sticky="ew", padx=(0, 7))
        path_input.bind("<Return>", self.go_to_address)
        ttk.Button(address, text="Перейти", command=self.go_to_address).grid(row=0, column=4)

        listing = ttk.Frame(body, style="Card.TFrame")
        listing.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        listing.rowconfigure(0, weight=1)
        listing.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(listing, columns=("type",), selectmode="browse")
        self.tree.heading("#0", text="Имя", anchor="w")
        self.tree.heading("type", text="Тип / расширение", anchor="w")
        self.tree.column("#0", minwidth=150, width=270, stretch=True)
        self.tree.column("type", minwidth=90, width=125, stretch=False)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(listing, orient="horizontal", command=self.tree.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        self.tree.bind("<<TreeviewSelect>>", self.preview_selection)
        self.tree.bind("<Double-1>", self.open_selected)
        self.tree.bind("<Return>", self.open_selected)

        preview = ttk.Frame(body, style="Card.TFrame", width=236)
        preview.grid(row=1, column=1, sticky="nsew")
        preview.columnconfigure(0, weight=1)
        preview.rowconfigure(0, weight=1)
        self.picture = tk.Label(preview, background=app.palette["preview"], width=28, height=10)
        self.picture.grid(row=0, column=0, sticky="nsew")
        ttk.Label(preview, textvariable=self.preview_text, style="Note.TLabel",
                  wraplength=225, justify="left").grid(row=1, column=0, sticky="ew", pady=(7, 0))

        ttk.Label(body, textvariable=self.status, style="Note.TLabel", wraplength=710).grid(
            row=2, column=0, columnspan=2, sticky="ew", pady=(9, 8)
        )
        actions = ttk.Frame(body, style="Card.TFrame")
        actions.grid(row=3, column=0, columnspan=2, sticky="ew")
        actions.columnconfigure(1, weight=1)
        self.new_button = None
        if allow_create:
            self.new_button = ttk.Button(
                actions, text="Новая папка…", command=self.new_folder, state="disabled"
            )
            self.new_button.grid(row=0, column=0, sticky="w")
        ttk.Button(actions, text="Отмена", command=self.close).grid(row=0, column=2, padx=(0, 7))
        self.choose_button = ttk.Button(
            actions, text="Выбрать эту папку", command=self.confirm,
            style="Primary.TButton", state="disabled",
        )
        self.choose_button.grid(row=0, column=3, sticky="e")
        self.navigate(initial)

    def show(self) -> Path | None:
        self.dialog.deiconify()
        self.dialog.grab_set()
        self.tree.focus_set()
        self.poll()
        self.dialog.wait_window()
        return self.result

    def navigate(self, directory: Path) -> None:
        if self.list_job is not None:
            self.list_job[1].cancel()
        self.set_thumbnail("Загрузка папки…")
        self.location.set(str(directory))
        self.status.set("Читаем содержимое папки…")
        self.choose_button.state(["disabled"])
        if self.new_button is not None:
            self.new_button.state(["disabled"])
        self.list_job = directory, self.app.aux.submit(folder_entries, directory)

    def go_to_address(self, _event: tk.Event | None = None) -> str:
        address = self.location.get().strip()
        if address:
            try:
                path = Path(address).expanduser()
                if not path.is_absolute():
                    path = (self.directory or Path.home()) / path
                self.navigate(Path(os.path.abspath(path)))
            except (OSError, ValueError, RuntimeError) as error:
                self.status.set(str(error))
        return "break"

    def go_up(self) -> None:
        if self.directory is not None and self.directory != self.directory.parent:
            self.navigate(self.directory.parent)

    def open_selected(self, _event: tk.Event | None = None) -> str:
        selected = self.tree.selection()
        if self.directory is not None and self.list_job is None and selected and self.entries[selected[0]]:
            self.navigate(self.directory / selected[0])
        return "break"

    def new_folder(self) -> None:
        if self.directory is None or self.list_job is not None:
            return
        name = simpledialog.askstring("Новая папка", "Имя папки", parent=self.dialog)
        if not name:
            return
        name = name.strip()
        if not name or Path(name).name != name or name in (".", ".."):
            self.status.set("Укажите имя папки без пути")
            return
        path = self.directory / name
        try:
            path.mkdir()
        except OSError as error:
            self.status.set(f"Не удалось создать папку · {error}")
        else:
            self.navigate(path)

    def set_thumbnail(self, text: str) -> None:
        if self.preview_job is not None:
            self.preview_job[1].cancel()
        self.preview_job = None
        self.photo = None
        self.picture.configure(image="", width=28, height=10)
        self.preview_text.set(text)

    def preview_selection(self, _event: tk.Event | None = None) -> None:
        if self.list_job is not None or self.directory is None:
            return
        self.set_thumbnail("Выберите фотографию")
        selected = self.tree.selection()
        if not selected:
            return
        name = selected[0]
        if self.entries[name]:
            self.preview_text.set("Откройте папку двойным нажатием или клавишей Enter")
        elif Path(name).suffix.lower() in EXTENSION_FORMAT:
            self.preview_text.set(f"{name}\nЗагрузка предпросмотра…")
            self.preview_job = name, self.app.aux.submit(
                preview_image, self.directory / name, (228, 230)
            )
        else:
            self.preview_text.set(name)

    def render_folder(self, path: Path, items: list[tuple[str, bool]]) -> None:
        self.directory = path
        self.location.set(str(path))
        self.entries = dict(items)
        self.tree.delete(*self.tree.get_children())
        photos = []
        for name, is_folder in items:
            suffix = Path(name).suffix
            kind = "Папка" if is_folder else (suffix or "—")
            self.tree.insert("", "end", iid=name, text=name, values=(kind,))
            if not is_folder and suffix.lower() in EXTENSION_FORMAT:
                photos.append(name)
        self.status.set(f"Фото в папке · {len(photos)}" if items else "Папка пуста")
        self.set_thumbnail("Выберите фотографию")
        if photos:
            self.tree.selection_set(photos[0])
            self.tree.focus(photos[0])

    def poll(self) -> None:
        if self.list_job is not None and self.list_job[1].done():
            path, job = self.list_job
            self.list_job = None
            try:
                items = job.result()
            except (OSError, ValueError) as error:
                self.status.set(f"Не удалось открыть папку · {error}")
                self.set_thumbnail("Предпросмотр недоступен")
                if self.directory is not None:
                    self.location.set(str(self.directory))
            else:
                self.render_folder(path, items)
            if self.directory is not None:
                self.choose_button.state(["!disabled"])
                if self.new_button is not None:
                    self.new_button.state(["!disabled"])
                self.up_button.configure(
                    state="normal" if self.directory != self.directory.parent else "disabled"
                )
        if not self.cover and self.preview_job is not None and self.preview_job[1].done():
            name, job = self.preview_job
            self.preview_job = None
            if self.tree.selection() == (name,):
                try:
                    picture, (width, height) = job.result()
                except Exception:
                    self.preview_text.set(f"{name}\nНе удалось открыть изображение")
                else:
                    self.photo = ImageTk.PhotoImage(picture, master=self.dialog)
                    self.picture.configure(image=self.photo, width=0, height=0)
                    self.preview_text.set(f"{name}\n{width} × {height} пикс.")
        self.timer = self.dialog.after(65, self.poll)

    def confirm(self) -> None:
        if self.directory is not None and self.list_job is None:
            self.result = self.directory
            self.close()

    def close(self) -> None:
        self.dialog.destroy()

    def on_destroy(self, event: tk.Event) -> None:
        if event.widget is not self.dialog:
            return
        if self.timer is not None:
            self.dialog.after_cancel(self.timer)
        if self.list_job is not None:
            self.list_job[1].cancel()
        if self.preview_job is not None:
            self.preview_job[1].cancel()
        self.photo = None
        # Объекты Tk нужно освобождать в потоке интерфейса.
        del self.location, self.status, self.preview_text


@dataclass(frozen=True)
class BatchReport:
    total: int
    converted: int
    skipped: int
    errors: list[str]
    scan_errors: tuple[str, ...]
    elapsed: float
    format: str
    output: Path
    running: bool
    stopped: bool

    @property
    def processed(self) -> int:
        return self.converted + self.skipped + len(self.errors)

    @property
    def speed(self) -> float:
        return self.processed / max(self.elapsed, 0.1)


@dataclass
class Batch:
    files: tuple[Path, ...]
    base: Path
    output: Path
    format: str
    scan_errors: tuple[str, ...]
    auto: bool = False
    restore: bool = False
    started: float = field(default_factory=time.monotonic)
    workers: list[Future] = field(default_factory=list)
    stop: Event = field(default_factory=Event)
    lock: Lock = field(default_factory=Lock)
    errors: list[str] = field(default_factory=list)
    next_index: int = 0
    converted: int = 0
    skipped: int = 0
    detail_progress: float = 0.0

    def check_outputs(self) -> tuple[int, list[Path]]:
        encoder, extensions, _ = FORMATS[self.format]
        same = 0
        pending = []
        for path in self.files:
            if self.stop.is_set():
                return 0, []
            if path.suffix.lower() in extensions:
                # Сверяем заголовок без декодирования. Переименованный PNG
                # с расширением .jpg всё равно нужно преобразовать в JPEG.
                try:
                    with Image.open(path) as image:
                        if image.format == encoder:
                            same += 1
                            if not self.auto:
                                continue
                except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                    # О проблеме с конкретным файлом сообщит run_worker.
                    pass
            pending.append(path)
        duplicates = existing_outputs(tuple(pending), self.base, self.output, extensions, self.stop)
        return same, duplicates

    def set_detail_progress(self, fraction):
        # В режиме ИИ обрабатываем один файл за раз. Tk опрашивает его, не создавая событий
        # и не копируя изображения в поток интерфейса.
        self.detail_progress = fraction

    def run_worker(self) -> None:
        """Берёт следующий файл сразу после записи, независимо от таймера Tk."""
        while True:
            with self.lock:
                if self.stop.is_set() or self.next_index >= len(self.files):
                    return
                if self.auto:
                    self.detail_progress = 0.0
                path = self.files[self.next_index]
                self.next_index += 1
            try:
                result = convert_image(
                    path, path.relative_to(self.base), self.output, self.format,
                    self.auto, self.set_detail_progress, self.restore,
                )
            except Exception as error:
                with self.lock:
                    self.errors.append(f"{path}\n{error}")
            else:
                with self.lock:
                    if result is None:
                        self.skipped += 1
                    else:
                        self.converted += 1

    def report(self, *, running: bool) -> BatchReport:
        with self.lock:
            return BatchReport(
                len(self.files), self.converted, self.skipped, self.errors.copy(), self.scan_errors,
                time.monotonic() - self.started, self.format, self.output, running, self.stop.is_set(),
            )


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("screen", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


    SC_MINIMIZE, SC_MAXIMIZE = 0xF020, 0xF030

    def reveal_theme(cover, x, y, width, height):
        """Раскрываем новые цвета под единственным снимком старой темы."""
        gdi, user = ctypes.windll.gdi32, ctypes.windll.user32
        gdi.CreateRectRgn.restype = gdi.CreateEllipticRgn.restype = wintypes.HRGN
        hwnd = wintypes.HWND(cover.winfo_id())
        client = wintypes.HWND(cover.master.winfo_id())
        radius = math.hypot(max(x, width-x), max(y, height-y)) + 2

        def draw(t):
            r = round(radius * t)
            if not r or t >= 1:
                return
            hole = wintypes.HRGN(gdi.CreateEllipticRgn(x-r, y-r, x+r, y+r))
            if not hole:
                return
            region = wintypes.HRGN(gdi.CreateRectRgn(0, 0, width, height))
            ok = region and gdi.CombineRgn(region, region, hole, 4)  # RGN_DIFF
            gdi.DeleteObject(hole)
            # Успешный SetWindowRgn передаёт область в собственность Windows.
            if not ok or not user.SetWindowRgn(hwnd, region, True):
                if region:
                    gdi.DeleteObject(region)
                return
            # Закрашиваем только открывшиеся участки до следующего кадра.
            user.RedrawWindow(client, None, None, 0x0180)  # ALLCHILDREN | UPDATENOW

        transition(cover, 0.4, draw, cover.destroy)


    def bind_window_commands(app):
        # Команды от кнопок рамки и двойного клика по заголовку. Остальные
        # сообщения, включая восстановление с панели задач, обрабатывает Tk.
        root = app.root
        hwnd = wintypes.HWND(int(str(root.wm_frame()), 0))
        controls = ctypes.windll.comctl32
        word = ctypes.c_size_t
        proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                  word, ctypes.c_ssize_t, word, word)
        controls.DefSubclassProc.restype = ctypes.c_ssize_t
        controls.DefSubclassProc.argtypes = proc._argtypes_[:4]

        @proc
        def callback(handle, msg, wp, lp, ident, data):
            command = wp & 0xFFF0
            if msg == 0x0112:  # WM_SYSCOMMAND
                if command == SC_MAXIMIZE:
                    return 0
                if (command == SC_MINIMIZE and not app.closing and not app.viewer
                        and not ctypes.windll.user32.IsIconic(hwnd)):
                    app.minimize_requested = True
                    return 0
            return controls.DefSubclassProc(handle, msg, wp, lp)

        app.window_proc = callback
        controls.SetWindowSubclass(hwnd, callback, word(1), word(0))


def monitor_bounds(root, work=False):
    if sys.platform == "win32":
        user = ctypes.windll.user32
        user.MonitorFromWindow.restype = wintypes.HANDLE
        monitor = user.MonitorFromWindow(wintypes.HWND(root.winfo_id()), 2)
        info = MonitorInfo(ctypes.sizeof(MonitorInfo))
        if user.GetMonitorInfoW(wintypes.HANDLE(monitor), ctypes.byref(info)):
            rect = info.work if work else info.screen
            return rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def transition(widget, duration, draw, done=None):
    """Один переход на элемент. При задержке кадра учитываем реальное время."""
    timer = getattr(widget, "_transition", None)
    if timer:
        widget.after_cancel(timer)
    start = time.monotonic()

    def frame():
        widget._transition = None
        now = time.monotonic()
        t = min(1, (now - start) / duration)
        draw(t*t*(3 - 2*t))
        if t < 1:
            delay = max(1, 16 - int((time.monotonic() - now) * 1000))
            widget._transition = widget.after(delay, frame)
        elif done:
            done()

    frame()


def window_image(root):
    """Снимок клиентской области для перехода. На диск не записывается."""
    if not root.winfo_viewable():
        return None
    try:
        if sys.platform == "win32":
            return ImageGrab.grab(window=root.winfo_id())
        if root.tk.call("tk", "windowingsystem") == "x11":
            x, y = root.winfo_rootx(), root.winfo_rooty()
            return ImageGrab.grab((x, y, x + root.winfo_width(), y + root.winfo_height()),
                                  xdisplay=root.winfo_screen())
    except (OSError, ValueError, TypeError, ImportError):
        pass
    return None


def wave_mask(size, x, y, fraction):
    """Мягкая круговая граница от точки нажатия. Тот же переход работает назад."""
    w, h = size
    radius = math.hypot(max(x, w-x), max(y, h-y))
    mask = Image.new("L", (max(1, w//8), max(1, h//8)))
    r = fraction*(radius/8+10)-5
    if r > 0:
        ImageDraw.Draw(mask).ellipse((x/8-r, y/8-r, x/8+r, y/8+r), fill=255)
    return mask.filter(ImageFilter.GaussianBlur(2)).resize(size, Image.Resampling.BILINEAR)


class AISwitch(tk.Canvas):
    def __init__(self, parent, app, family):
        super().__init__(parent, width=1, height=39, highlightthickness=0,
                         takefocus=True, cursor="hand2")
        self.app = app
        self.enabled = False
        self.position = 0.0
        self.burst = None
        self.face = font.Font(root=app.root, family=family, size=12, weight="bold")
        for event in ("<Configure>", "<FocusIn>", "<FocusOut>"):
            self.bind(event, self.draw)
        for event in ("<Button-1>", "<space>", "<Return>", "<Left>", "<Right>"):
            self.bind(event, self.toggle)

    def toggle(self, event):
        self.focus_set()
        value = {"Left": False, "Right": True}.get(event.keysym, not self.enabled)
        self.set(value)
        return "break"

    def set(self, enabled, *, welcome=False):
        app = self.app
        if self.enabled == enabled or app.batch or app.sheet or app.cover or app.viewer or app.closing:
            return
        self.stop_burst()
        self.enabled = enabled
        start = self.position
        app.refresh_ai_preview()

        def slide(t):
            self.position = start + (int(enabled)-start)*t
            self.draw()

        def apply():
            if app.closing:
                return
            if enabled and welcome and not (app.sheet or app.batch or app.viewer or app.cover or app.menu):
                self.sparkle()

        transition(self, 0.16, slide, apply)

    def stop_burst(self, event=None):
        layer = self.burst
        if layer is None:
            return
        self.burst = None
        if getattr(layer, "_transition", None):
            layer.after_cancel(layer._transition)
        layer.destroy()
        if event and event.type == tk.EventType.ButtonPress:
            # Передаём клик настоящей кнопке под вспышкой.
            target = self.winfo_containing(event.x_root, event.y_root)
            if target:
                target.event_generate("<ButtonPress-1>", x=event.x_root-target.winfo_rootx(),
                                      y=event.y_root-target.winfo_rooty())

    def sparkle(self):
        root = self.app.root
        root.update_idletasks()
        image = window_image(root)
        if image is None:
            return
        # Небольшой участок вокруг включённого переключателя, без отдельного окна.
        radius = 110
        x = self.winfo_rootx() - root.winfo_rootx() + self.winfo_width() - 15 - radius
        y = self.winfo_rooty() - root.winfo_rooty() + self.winfo_height()//2 - radius
        base = image.crop((x, y, x+2*radius, y+2*radius)).convert("RGBA")
        layer = self.burst = tk.Label(root, borderwidth=0, highlightthickness=0)
        layer.photo = ImageTk.PhotoImage(base, master=root)
        layer.configure(image=layer.photo)
        layer.place(x=x, y=y)
        layer.bind("<Motion>", self.stop_burst)
        layer.bind("<ButtonPress-1>", self.stop_burst)
        colors = ((140, 230, 255), (196, 160, 255), (255, 215, 112), (255, 144, 206), (255, 255, 255))

        def frame(t):
            # Звёзды разлетаются с разной скоростью, замедляются и гаснут.
            sparks = Image.new("RGBA", (4*radius, 4*radius))
            draw = ImageDraw.Draw(sparks)
            c = 2*radius
            u = math.sqrt(t)
            ring = 22+118*u
            draw.ellipse((c-ring, c-ring, c+ring, c+ring),
                         outline=(185, 157, 255, round(220*(1-u)**4)), width=4)
            for i in range(26):
                angle = math.tau*i/26
                dx, dy = math.cos(angle), math.sin(angle)
                lag = (i%4)*.042
                phase = max(0, (u-lag)/(1-lag))
                distance = (104+i*43%88)*(1-(1-phase)**3)
                cx, cy = c+dx*distance, c+dy*distance+17*phase**2
                light = min(1, phase*5) * (1-phase**3)
                color = colors[i%len(colors)]
                size = (7+i*13%15)*light
                if phase < .5:
                    tail = 38*(1-2*phase)
                    draw.line((cx-dx*tail, cy-dy*tail, cx, cy), (*color, round(145*light)), 3)
                points = []
                for j in range(8):
                    length = size if j%2 == 0 else size*.28
                    a = angle + phase*1.6 + j*math.pi/4
                    points.append((cx+length*math.cos(a), cy+length*math.sin(a)))
                draw.polygon(points, fill=(*color, round(255*light)))
            layer.photo.paste(Image.alpha_composite(base, sparks.resize(base.size, RESAMPLE)))

        transition(layer, 1.25, frame, self.stop_burst)

    def draw(self, event=None):
        p = self.app.palette
        self.configure(background=p["card"])
        w = self.winfo_width()
        if w < 100:
            return
        self.delete("all")
        colors = (("#80dcff", "#b4a1ff", "#f7acdc") if self.app.dark
                  else ("#086c9a", "#6252cb", "#a33786"))
        for x, y, r, color in [(11, 21, 9, colors[0]), (20, 13, 4, colors[1])]:
            self.create_polygon(x, y-r, x+r*.3, y-r*.3, x+r, y, x+r*.3, y+r*.3,
                                x, y+r, x-r*.3, y+r*.3, x-r, y, x-r*.3, y-r*.3, fill=color)
        for i in range(2):
            self.create_text(30+i*self.face.measure("И"), 20, text="И", anchor="w",
                             font=self.face, fill=colors[i+1])
        tile = Image.new("RGB", (216, 120), p["card"])
        draw = ImageDraw.Draw(tile)
        if self.focus_get() == self:
            draw.rounded_rectangle((1, 1, 214, 118), 59, outline=p["accent_hover"], width=4)
        off = "#494b5b" if self.app.dark else "#c2c6d3"
        ramp = Image.linear_gradient("L").transpose(Image.Transpose.ROTATE_90).resize(tile.size)
        track = ImageOps.colorize(ramp, "#5554e4", "#a168ee")
        mask = Image.new("L", tile.size)
        ImageDraw.Draw(mask).rounded_rectangle((12, 12, 203, 107), 48, fill=255)
        tile.paste(Image.blend(Image.new("RGB", tile.size, off), track, self.position), mask=mask)
        x = 22 + round(96*self.position)
        draw.ellipse((x, 26, x+76, 102), fill="#77769d")
        draw.ellipse((x, 22, x+76, 98), fill="white")
        self.tile = ImageTk.PhotoImage(tile.resize((54, 30), RESAMPLE), master=self)
        self.create_image(w-27, 20, image=self.tile)


class FormatButton(ttk.Button):
    """Список внутри главного окна с управлением мышью и клавиатурой."""
    def __init__(self, parent, app, variable, values, changed=None):
        super().__init__(parent, textvariable=variable, style="Format.TButton",
                         width=8, command=self.open)
        self.app, self.variable, self.values = app, variable, values
        self.changed = changed
        for key in ("<Down>", "<Up>", "<Return>", "<F4>"):
            self.bind(key, self.open)

    def open(self, event=None):
        app = self.app
        if self.instate(["disabled"]) or app.menu or app.sheet or app.cover:
            return "break"
        root, p = app.root, app.palette
        box = tk.Canvas(root, bg=p["card"], highlightthickness=0, cursor="hand2")
        app.menu = box
        x = self.winfo_rootx() - root.winfo_rootx()
        y = self.winfo_rooty() - root.winfo_rooty() + self.winfo_height() + 4
        width = self.winfo_width()
        row = max(27, self.winfo_height()-3)
        height = row*len(self.values) + 10
        box.place(x=x, y=y, width=width, height=1)
        box.focus_set()
        box.grab_set()
        selected = self.values.index(self.variable.get())
        active = selected

        def highlight(index):
            nonlocal active
            active = index % len(self.values)
            bg = Image.new("RGB", (width*2, height*2), p["card"])
            draw = ImageDraw.Draw(bg)
            draw.rounded_rectangle((0, 0, width*2-1, height*2-1), 24, p["button"], p["edge"], 2)
            top = (5 + active*row)*2
            draw.rounded_rectangle((10, top, width*2-10, top+row*2), 16, p["accent"])
            box.tile = ImageTk.PhotoImage(bg.resize((width, height), RESAMPLE), master=root)
            box.delete("all")
            box.create_image(0, 0, image=box.tile, anchor="nw")
            for i, value in enumerate(self.values):
                cy = 5+(i+0.5)*row
                color = "white" if i == active else p["text"]
                box.create_text(13, cy, text=value, anchor="w", fill=color, font=(app.canvas_font[0], 10))
                if i == selected:
                    box.create_line(width-25, cy, width-21, cy+4, width-14, cy-4, fill=color, width=2)
            return "break"

        def finish(accept=False):
            if app.menu is not box or box.grab_current() != box:
                return "break"
            box.grab_release()
            self.focus_set()
            if accept:
                value = self.values[active]
                if value != self.variable.get():
                    self.variable.set(value)
                    if self.changed:
                        self.changed()
            current = box.winfo_height()

            def remove():
                app.menu = None
                box.destroy()

            transition(box, 0.13, lambda t: box.place_configure(height=max(1, round(current*(1-t)))), remove)
            return "break"

        def point(event):
            if 0 <= event.x < box.winfo_width() and 0 <= event.y < box.winfo_height():
                index = max(0, min(len(self.values)-1, (event.y-5)//row))
                if index != active:
                    highlight(index)
                if event.type == tk.EventType.ButtonPress:
                    return finish(True)
            elif event.type == tk.EventType.ButtonPress:
                return finish()
            return "break"

        highlight(selected)
        box.bind("<Up>", lambda e: highlight(active-1))
        box.bind("<Down>", lambda e: highlight(active+1))
        box.bind("<Home>", lambda e: highlight(0))
        box.bind("<End>", lambda e: highlight(-1))
        box.bind("<Motion>", point)
        box.bind("<Button-1>", point)
        for key in ("<Escape>", "<Tab>", "<FocusOut>"):
            box.bind(key, lambda e: finish())
        for key in ("<Return>", "<space>"):
            box.bind(key, lambda e: finish(True))
        transition(box, 0.17, lambda t: box.place_configure(height=max(1, round(height*t))))
        return "break"


class Sheet(tk.Frame):
    """Карточка поверх размытой рабочей области, без второго системного окна."""
    def __init__(self, app, title):
        self.app = app
        app.ai_switch.stop_burst()
        self.previous_focus = app.root.focus_get()
        self.closing = False
        self.on_decision = None
        p = app.palette
        image = window_image(app.root)
        self.backdrop = self.tint = None
        self.layer = layer = tk.Canvas(app.root, highlightthickness=0, bg=p["bg"])
        layer.place(x=0, y=0, relwidth=1, relheight=1)
        super().__init__(layer, bg=p["card"])
        app.sheet = self
        if image is not None:
            small = image.reduce(4).filter(ImageFilter.GaussianBlur(2.4))
            self.tint = Image.blend(small, Image.new("RGB", small.size, p["bg"]), 0.46)
            layer.create_image(0, 0, tags="blur", anchor="nw")
        self.header_height = 42 if title else 12
        self.surface = layer.create_image(0, 0, anchor="nw")
        self.surface_image = None
        self.title = layer.create_text(0, 0, text=title, fill=p["text"],
                                       font=(app.canvas_font[0], 12, "bold"), anchor="w")
        self.panel = layer.create_window(0, 0, window=self, anchor="n")
        layer.bind("<Configure>", self.layout)
        self.bind("<Configure>", self.layout)
        self.offset = 18

    def present(self, focus):
        self.layer.update_idletasks()
        self.layer.grab_set()
        focus.focus_set()
        def settle():
            # После перемещения карточки Tk/Windows иногда оставляет строку
            # пикселей у нижнего края. Обновляем фон один раз без нового размытия.
            if self.backdrop is not None:
                self.layer.itemconfigure("blur", image=self.backdrop)

        transition(self, 0.22, lambda t: self.layout(offset=18*(1-t)), settle)

    def layout(self, event=None, *, offset=None):
        if offset is not None:
            self.offset = offset
        layer = self.layer
        w, h = layer.winfo_width(), layer.winfo_height()
        x, y = w/2, h/2
        if self.tint is not None and event and event.widget == layer:
            self.backdrop = ImageTk.PhotoImage(self.tint.resize((w, h), Image.Resampling.BILINEAR),
                                               master=self.app.root)
            layer.itemconfigure("blur", image=self.backdrop)
        width = max(360, self.winfo_reqwidth()) + 20
        height = self.winfo_reqheight() + self.header_height + 12
        top = round(y - height/2 + self.offset)
        left = round(x - width/2)
        # При анимации только перемещаем готовую карточку.
        if (self.surface_image is None or self.surface_image.width() != width
                or self.surface_image.height() != height):
            p = self.app.palette
            tile = Image.new("RGBA", (width*3, height*3))
            ImageDraw.Draw(tile).rounded_rectangle(
                (0, 0, tile.width-1, tile.height-1), radius=60, fill=p["card"], outline=p["edge"], width=3,
            )
            self.surface_image = ImageTk.PhotoImage(tile.resize((width, height), RESAMPLE), master=self)
            layer.itemconfigure(self.surface, image=self.surface_image)
        layer.coords(self.surface, left, top)
        layer.coords(self.title, left+26, top+25)
        layer.coords(self.panel, x, top+self.header_height)

    def dismiss(self, accepted=False):
        if self.closing:
            return
        self.closing = True

        def finish():
            self.layer.destroy()
            if self.on_decision:
                self.on_decision(accepted)

        # Сначала Tk завершает таймер карточки. Только потом удаляем её
        # и запускаем следующий переход, чтобы не потерять его первый кадр.
        transition(self, 0.13, lambda t: self.layout(offset=14*t),
                   lambda: self.app.root.after_idle(finish))

    def destroy(self):
        if getattr(self, "_transition", None):
            self.after_cancel(self._transition)
        self.app.sheet = None
        self.backdrop = self.tint = self.surface_image = None
        super().destroy()
        if self.previous_focus and self.previous_focus.winfo_exists():
            self.previous_focus.focus_set()


class MiaSticker(ttk.Label):
    """Показывает один кадр WebP за раз. Все кадры имеют одинаковую длительность."""
    def __init__(self, sheet, name):
        super().__init__(sheet, style="Card.TLabel", image=sheet.app.brand_icon, takefocus=True)
        self.frames = None
        self.timer = None
        try:
            self.frames = Image.open(Path(__file__).with_name("assets") / name)
            self.frames.load()
            self.delay = self.frames.info["duration"] / 1000
        except (OSError, KeyError):
            return
        self.started = time.monotonic()
        self.play()

    def play(self):
        self.timer = None
        if self.master.closing:
            return
        if not self.winfo_toplevel().winfo_viewable():
            self.timer = self.after(150, self.play)
            return
        # При задержке интерфейса пропускаем просроченные кадры.
        index = int((time.monotonic() - self.started) / self.delay)
        try:
            self.frames.seek(index % self.frames.n_frames)
            if hasattr(self, "picture"):
                self.picture.paste(self.frames)
            else:
                self.picture = ImageTk.PhotoImage(self.frames, master=self)
                self.configure(image=self.picture)
        except (OSError, EOFError):
            return
        deadline = self.started + (index + 1) * self.delay
        self.timer = self.after(max(1, math.ceil((deadline - time.monotonic()) * 1000)), self.play)

    def destroy(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
        if self.frames is not None:
            self.frames.close()
        super().destroy()


class MiaWelcome(Sheet):
    def __init__(self, app):
        super().__init__(app, "")
        self.art = MiaSticker(self, "welcome.webp")
        self.art.pack(pady=(4, 2))
        ttk.Label(self, text="Привет, я Мия!", style="Heading.TLabel").pack()
        ttk.Label(
            self, text='Я научилась восстанавливать портреты без интернета. '
                       'А теперь любое фото можно сохранить в PDF. Попробуем?',
            style="Note.TLabel", justify="center", wraplength=304,
        ).pack(pady=(8, 18))
        self.start = ttk.Button(self, text="Поехали!", style="Primary.TButton",
                                command=lambda: self.dismiss(True))
        self.start.pack(ipadx=27, ipady=2, pady=(0, 14))
        self.start.bind("<Return>", lambda event: self.start.invoke())
        self.on_decision = lambda accepted: app.ai_switch.set(accepted, welcome=True)
        self.present(self.start)


class MiaProgress(Sheet):
    """Мия остаётся поверх окна до завершения фоновой задачи."""
    def __init__(self, app, *, preview=False):
        super().__init__(app, "")
        self.preview = preview
        self.art = MiaSticker(self, "thinking.webp")
        self.art.pack(pady=(0, 4))
        self.started = time.monotonic()
        title, note = "Мия улучшает фото", "Подготовка к печати…"
        if preview:
            title, note = "Мия готовит предпросмотр", "Хм... Думаю что можно тут сделать....."
        self.heading = ttk.Label(self, text=title, style="Heading.TLabel")
        self.heading.pack()
        self.caption = ttk.Label(self, text=note, style="Note.TLabel", justify="center", wraplength=320)
        self.caption.pack(pady=(5, 20 if preview else 0))
        if not preview:
            self.bar = tk.Canvas(self, width=270, height=8, bg=app.palette["card"], highlightthickness=0)
            self.bar.pack(pady=(15, 20))
            self.bar.create_line(4, 4, 266, 4, fill=app.palette["button"], width=6, capstyle="round")
            self.line = self.bar.create_line(4, 4, 4, 4, fill=app.palette["accent_hover"],
                                             width=6, capstyle="round")
            self.stop = ttk.Button(self, text="Остановить", command=app.cancel)
            self.stop.pack(pady=(0, 12))
        self.present(self.art)

    def dismiss(self, accepted=False):
        # Esc и системное закрытие не должны убирать карточку во время обработки.
        return

    def tick(self):
        if self.closing:
            return
        app = self.app
        elapsed = time.monotonic() - self.started
        busy = app.preview_job if self.preview else app.batch
        if self.preview and app.restore and busy:
            text = f"Реставрация на компьютере · {int(100*app.preview_progress)} %"
            if self.caption["text"] != text:
                self.caption.configure(text=text)
        if not busy and elapsed >= 3.0:
            super().dismiss()

    def refresh(self, report, batch):
        if not report.running:
            self.stop.state(["disabled"])
            self.bar.coords(self.line, 4, 4, 4+262*report.processed/report.total, 4)
            self.heading.configure(text="Обработка завершена" if not report.stopped else "Остановлено")
            self.caption.configure(text=f"Сохранено {report.converted}   ·   Ошибок {len(report.errors)}")
            return
        if report.stopped and not self.stop.instate(["disabled"]):
            self.stop.state(["disabled"])
            self.heading.configure(text="Завершаю текущее фото…")
        number = min(report.processed+1, report.total)
        fraction = batch.detail_progress
        stage = "Сохранение" if fraction == 1 else "Улучшение деталей"
        caption = f"Фото {number} из {report.total}     ·     {stage}"
        if self.caption["text"] != caption:
            self.caption.configure(text=caption)
        if report.processed or fraction:
            left, right = 0, min(1, (report.processed+fraction)/report.total)
        else:
            left = 0.37*(1-math.cos(4*time.monotonic()))
            right = left+0.26
        self.bar.coords(self.line, 4+262*left, 4, 4+262*right, 4)


def find_photo_copies(folder, source, stop):
    """Ищем читаемые совпадения имени. Содержимое исходного файла не требуется."""
    stem = source.stem.casefold()
    stems = {stem}
    if stem.startswith("img_"):
        number = stem[4:].removeprefix("e")
        if number.isdigit():
            stems.update(("img_" + number, "img_e" + number))
    matches = []
    skipped = 0

    def inaccessible(error):
        nonlocal skipped
        skipped += 1

    for directory, dirs, names in folder.walk(on_error=inaccessible):
        if stop.is_set():
            break
        dirs[:] = [name for name in dirs if not (directory / name).is_junction()]
        for name in names:
            if stop.is_set():
                break
            base, ext = os.path.splitext(name.casefold())
            if ext not in EXTENSION_FORMAT or not any(
                base == key or base.startswith((key+" ", key+"(", key+"_", key+"-")) for key in stems
            ):
                continue
            path = directory / name
            try:
                if path == source or path.is_symlink() or not path.is_file():
                    continue
                image, size = preview_image(path, bounds=(360, 165))
            except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
                skipped += 1
                continue
            matches.append((path, image.copy(), size))
            if len(matches) == 12:
                return matches, skipped
    return matches, skipped


def save_recovered(source, folder, partial, embedded, progress, reference=None):
    result = photo_recovery.recover(source, partial, embedded, progress, reference)
    progress(78, "Сохраняю копию в PNG…")
    pixels, icc = prepare_pixels(result.image, keep_alpha=True)
    pixels.info.clear()  # Не переносим битые метаданные.
    folder.mkdir(parents=True, exist_ok=True)
    name = folder / (source.stem[:160] + " — восстановлено.png")
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as handle:
        temp = Path(handle.name)
    try:
        pixels.save(temp, format="PNG", icc_profile=icc, compress_level=3)
        progress(93, "Проверяю сохранённый файл…")
        with Image.open(temp) as check:
            check.verify()
        size = pixels.size
        pixels.thumbnail((384, 160), RESAMPLE)
        path = publish_file(temp, name)
    finally:
        temp.unlink(missing_ok=True)
    result.image = pixels
    return path, size, result


class RecoverySheet(Sheet):
    TITLE = "Восстановление повреждённых фото"

    def __init__(self, app):
        super().__init__(app, self.TITLE)
        self.source = None
        self.reference = None
        self.folder = Path.home() / "Pictures" / "Восстановленные фото"
        self.partial = tk.BooleanVar(self, True)
        self.embedded = tk.BooleanVar(self, True)
        self.job = None
        self.search_stop = None
        self.result = None
        self.body = ttk.Frame(self, style="Card.TFrame", padding=(16, 8, 16, 12))
        self.body.pack(fill="both")
        self.form()
        self.present(self.choose)

    def destroy(self):
        # Освобождаем объекты Tk в потоке интерфейса до сборки циклических ссылок.
        self.partial = self.embedded = self.picture = None
        super().destroy()

    def reset(self):
        for widget in self.body.winfo_children():
            widget.destroy()
        self.picture = None

    def note(self, text, style="Note.TLabel"):
        label = ttk.Label(self.body, text=text, style=style, wraplength=410, justify="left")
        label.pack(fill="x", pady=5)
        return label

    def track(self, value):
        p = self.app.palette
        self.bar = tk.Canvas(self.body, width=410, height=10, highlightthickness=0, bg=p["card"])
        self.bar.pack(pady=(12, 6))
        self.bar.create_line(4, 5, 406, 5, fill=p["button"], width=7, capstyle="round")
        self.fill = self.bar.create_line(4, 5, 4+4.02*value, 5, fill=p["accent_hover"], width=7,
                                         capstyle="round", state="normal" if value else "hidden")

    def form(self):
        self.reset()
        if self.result:
            self.source = self.reference = None
        self.result = None
        self.matches = []
        self.choose = ttk.Button(self.body, text="Выбрать поврежденное фото", command=self.pick)
        self.choose.pack(fill="x")
        self.filename = self.note(short_path(self.source.name) if self.source else "Файл не выбран")
        ttk.Separator(self.body).pack(fill="x", pady=(8, 10))
        for choice, label in ((self.partial, "Сохранить уцелевшую часть кадра"),
                              (self.embedded, "Искать встроенную миниатюру")):
            ttk.Checkbutton(self.body, text=label, variable=choice, command=self.show_reference,
                            style="Recovery.TCheckbutton").pack(anchor="w", pady=3)
        self.sample = ttk.Button(self.body, command=self.pick_reference)
        self.sample.pack(fill="x", pady=(8, 0))
        self.show_reference()
        self.note("Образец нужен, если пропал заголовок JPEG. Подойдёт снимок с той же камеры и тем же разрешением.")
        self.note("Куда сохранить копию в PNG", "Card.TLabel")
        self.destination = ttk.Button(self.body, command=self.pick_folder)
        self.destination.pack(fill="x")
        self.show_folder()
        self.note("Возможны ошибки и потеря части кадра. Сохраните копию на исправный диск.")
        self.track(0)
        self.status = self.note("Можно начать" if self.source else "Ожидаю выбора файла")
        row = ttk.Frame(self.body, style="Card.TFrame")
        row.pack(fill="x", pady=(9, 0))
        ttk.Button(row, text="Закрыть", command=self.dismiss).pack(side="left")
        self.start = ttk.Button(row, text="Восстановить", style="Primary.TButton", command=self.run)
        self.start.pack(side="right")
        if not self.source:
            self.start.state(["disabled"])
        self.choose.focus_set()

    def pick(self):
        path = filedialog.askopenfilename(parent=self.app.root, title="Выберите поврежденное фото",
                                          filetypes=[("Все файлы", "*"), ("Фотографии", PHOTO_PATTERNS)])
        if path:
            self.source = Path(path)
            self.reference = None
            self.show_reference()
            self.filename.configure(text=short_path(self.source.name))
            self.status.configure(text="Можно начать")
            self.start.state(["!disabled"])
            self.start.focus_set()

    def show_reference(self):
        if not self.partial.get():
            self.reference = None
        label = "Добавить исправный JPEG как образец"
        if self.reference:
            label = "Убрать образец · " + short_path(self.reference.name, 25)
        self.sample.configure(text=label, state="normal" if self.partial.get() and self.source else "disabled")

    def pick_reference(self):
        if self.reference:
            self.reference = None
        else:
            path = filedialog.askopenfilename(parent=self.app.root, title="Исправный JPEG с той же камеры",
                                              filetypes=[("JPEG", ("*.jpg", "*.jpeg", "*.jpe")), ("Все файлы", "*")])
            if not path:
                return
            if Path(path) == self.source:
                self.status.configure(text="Выберите другой, исправный JPEG.")
                return
            self.reference = Path(path)
        self.status.configure(text="Можно начать")
        self.show_reference()

    def show_folder(self):
        text = short_path(self.folder)
        while len(text) > 5 and self.app.path_font.measure(text) > 350:
            text = text[:3] + "…" + text[5:]
        self.destination.configure(text=text)

    def pick_folder(self):
        path = filedialog.askdirectory(parent=self.app.root, title="Куда сохранить восстановленное фото",
                                       initialdir=str(self.folder), mustexist=True)
        if path:
            self.folder = Path(path)
            self.show_folder()

    def run(self):
        if self.job or not self.source or self.closing:
            return
        self.reset()
        self.art = MiaSticker(self, "doctor.webp")
        self.art.pack(before=self.body, pady=(2, 8))
        self.art.focus_set()
        ttk.Label(self.body, text="Мия восстанавливает фото", style="Heading.TLabel").pack()
        self.track(0)
        self.status = ttk.Label(self.body, style="Note.TLabel", text="Читаю файл…")
        self.status.pack(pady=5)
        self.started = time.monotonic()
        self.steps = SimpleQueue()
        self.stage = (0, "Читаю файл…")
        self.shown = 0
        self.next_step = 0
        steps = self.steps
        self.job = self.app.aux.submit(save_recovered, self.source, self.folder, self.partial.get(),
                                       self.embedded.get(), lambda value, text: steps.put((value, text)),
                                       self.reference)

    def tick(self):
        if self.job is None:
            return
        if self.search_stop is not None:
            self.finish_search()
            return
        elapsed = time.monotonic() - self.started
        if elapsed >= self.next_step and not self.steps.empty():
            self.stage = self.steps.get_nowait()
            self.next_step = elapsed + .36
        value, text = self.stage
        self.shown += (value - self.shown) * .22
        self.bar.itemconfigure(self.fill, state="normal")
        self.bar.coords(self.fill, 4, 5, 4+4.02*self.shown, 5)
        self.status.configure(text=f"{text}   {round(self.shown)} %")
        if not self.job.done() or not self.steps.empty() or elapsed < max(2.6, self.next_step):
            return
        job, self.job = self.job, None
        self.art.destroy()
        self.reset()
        try:
            self.result, (width, height), result = job.result()
        except Exception as error:
            self.report = f"Фотогрань {APP_VERSION} · восстановление\n"
            if isinstance(error, photo_recovery.RecoveryError):
                self.report += error.report
            else:
                self.report += f"Этап {self.stage[0]} % · {type(error).__name__}"
            self.note("Не удалось восстановить фото", "Heading.TLabel")
            self.note(str(error)[:250], "Warning.TLabel")
            if isinstance(error, OSError):
                self.note("Проверьте доступ к файлам и свободное место в папке сохранения.")
            else:
                self.note("Оригинал остался без изменений.")
            self.track(self.shown)
            self.find_button = ttk.Button(self.body, text="Искать другие копии в папке…",
                                          command=self.search_copies)
            self.find_button.pack(fill="x", pady=(10, 0))
        else:
            self.picture = ImageTk.PhotoImage(result.image, master=self)
            ttk.Label(self.body, image=self.picture, style="Card.TLabel").pack(pady=(0, 10))
            self.note("Восстановлено частично" if result.partial else "Копия сохранена", "Heading.TLabel")
            self.note(result.detail, "Warning.TLabel" if result.partial else "Success.TLabel")
            self.note(f"PNG   ·   {width} × {height} пикс.\n{short_path(self.result, 88)}")
            self.track(100)
        self.status = self.note("Готово   ·   100 %" if self.result else "Обработка остановлена")
        row = ttk.Frame(self.body, style="Card.TFrame")
        row.pack(fill="x", pady=(9, 0))
        ttk.Button(row, text="Закрыть", command=self.dismiss).pack(side="left")
        again = ttk.Button(row, text="Ещё фото" if self.result else "К параметрам", command=self.form)
        again.pack(side="left", padx=8)
        again.focus_set()
        if self.result:
            ttk.Button(row, text="Открыть папку", command=lambda: self.open_result_folder(self.result.parent),
                       style="Primary.TButton").pack(side="right")
        else:
            self.copy_button = ttk.Button(row, text="Скопировать диагностику",
                                          style="Primary.TButton", command=self.copy_report)
            self.copy_button.pack(side="right")

    def copy_report(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self.report)
        except tk.TclError:
            self.status.configure(text="Буфер обмена занят. Попробуйте ещё раз.")
        else:
            self.status.configure(text="Скопировано без фото и имён файлов.", style="Success.TLabel")

    def search_copies(self):
        folder = filedialog.askdirectory(parent=self.app.root, title="Где искать другие копии фото?",
                                         mustexist=True)
        if not folder:
            return
        self.reset()
        self.search_stop = Event()
        self.art = MiaSticker(self, "doctor.webp")
        self.art.pack(before=self.body, pady=(2, 8))
        self.note("Ищу похожие имена в подпапках…", "Heading.TLabel")
        self.note(short_path(folder))
        ttk.Button(self.body, text="Остановить поиск", command=self.search_stop.set).pack(pady=8)
        self.job = self.app.aux.submit(find_photo_copies, Path(folder), self.source, self.search_stop)

    def finish_search(self):
        if not self.job.done():
            return
        job, self.job = self.job, None
        stopped = self.search_stop.is_set()
        self.search_stop = None
        self.art.destroy()
        try:
            self.matches, skipped = job.result()
        except Exception:
            self.form()
            self.status.configure(text="Не удалось проверить папку. Проверьте доступ.", style="Warning.TLabel")
            return
        self.search_note = "Поиск остановлен." if stopped else "Поиск завершён."
        if len(self.matches) == 12:
            self.search_note = "Показаны первые 12 совпадений."
        if skipped:
            self.search_note += f" Не удалось прочитать — {skipped}."
        self.show_match(0)

    def show_match(self, index):
        self.reset()
        if self.matches:
            path, image, (width, height) = self.matches[index]
            self.note(f"Похожее имя · {index+1} из {len(self.matches)}", "Heading.TLabel")
            self.picture = ImageTk.PhotoImage(image, master=self)
            ttk.Label(self.body, image=self.picture, style="Card.TLabel").pack(pady=6)
            self.note(f"{short_path(path, 90)}\n{width} × {height} пикс.")
            self.note("Сверьте снимок по превью. У разных кадров может быть одно имя.")
            row = ttk.Frame(self.body, style="Card.TFrame")
            row.pack(fill="x", pady=6)
            if len(self.matches) > 1:
                ttk.Button(row, text="Следующее фото",
                           command=lambda: self.show_match((index+1) % len(self.matches))).pack(side="left")
            ttk.Button(row, text="Открыть папку", command=lambda: self.open_result_folder(path.parent),
                       style="Primary.TButton").pack(side="right")
        else:
            self.note("Читаемых совпадений не найдено", "Heading.TLabel")
        self.status = self.note(self.search_note)
        ttk.Button(self.body, text="Искать в другой папке", command=self.search_copies).pack(fill="x", pady=5)
        row = ttk.Frame(self.body, style="Card.TFrame")
        row.pack(fill="x", pady=5)
        ttk.Button(row, text="Закрыть", command=self.dismiss).pack(side="left")
        ttk.Button(row, text="К параметрам", command=self.form).pack(side="right")

    def open_result_folder(self, folder):
        try:
            open_folder(folder)
        except OSError:
            self.status.configure(text="Папка недоступна или перемещена.", style="Warning.TLabel")

    def dismiss(self, accepted=False):
        if self.search_stop is not None:
            self.search_stop.set()
        if self.job is None or self.search_stop is not None:
            super().dismiss(accepted)


class ProcessingDetails:
    def __init__(self, app: ConverterApp) -> None:
        self.dialog = Sheet(app, "Подробности обработки")
        self.dialog.bind("<Destroy>", self.on_destroy, add="+")
        self.dialog.columnconfigure(0, weight=1)
        self.dialog.rowconfigure(1, weight=1)
        self.state = tk.StringVar(self.dialog)
        self.metrics = tk.StringVar(self.dialog)
        self.output = tk.StringVar(self.dialog)
        self.log_key = None

        header = ttk.Frame(self.dialog, style="Card.TFrame", padding=(16, 13))
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(header, textvariable=self.state, style="Heading.TLabel").pack(anchor="w")
        ttk.Label(header, textvariable=self.metrics, style="Card.TLabel",
                  wraplength=440, justify="left").pack(anchor="w", pady=(6, 2))
        ttk.Label(header, textvariable=self.output, style="Note.TLabel",
                  wraplength=440, justify="left").pack(anchor="w")
        self.notes = tk.Text(
            self.dialog, wrap="word", width=63, height=10, padx=12, pady=10, borderwidth=0,
            highlightthickness=0, font=app.canvas_font, state="disabled",
        )
        scroll = ttk.Scrollbar(self.dialog, command=self.notes.yview)
        self.notes.configure(yscrollcommand=scroll.set)
        self.notes.grid(row=1, column=0, sticky="nsew", padx=(14, 0), pady=(0, 8))
        scroll.grid(row=1, column=1, sticky="ns", padx=(0, 14), pady=(0, 8))
        close = ttk.Button(self.dialog, text="Закрыть", command=self.dialog.dismiss)
        close.grid(
            row=2, column=0, columnspan=2, sticky="e", padx=14, pady=(0, 12)
        )
        self.notes.configure(background=app.palette["preview"], foreground=app.palette["text"],
                             selectbackground=app.palette["accent"], selectforeground="#ffffff")
        self.dialog.present(close)

    def on_destroy(self, event: tk.Event) -> None:
        if event.widget is self.dialog:
            del self.state, self.metrics, self.output

    def refresh(self, report: BatchReport | None, scan_errors: list[str]) -> None:
        errors: list[str] = []
        if report is None:
            self.state.set("Обработка ещё не запускалась")
            self.metrics.set("")
            self.output.set("")
        else:
            remaining = report.total - report.processed
            if report.running:
                state = "Завершение текущих файлов" if report.stopped else "Идёт обработка"
            else:
                state = "Обработка остановлена" if remaining else "Обработка завершена"
            self.state.set(state)
            self.metrics.set(
                f"Обработано {report.processed} из {report.total}     "
                f"Средняя скорость {report.speed:.1f} файла/с\n"
                f"Сохранено {report.converted}     Пропущено {report.skipped}     "
                f"Ошибок {len(report.errors)}     Осталось {remaining}\n"
                f"Прошло {report.elapsed:.1f} с     Формат {report.format}"
            )
            self.output.set(f"Папка сохранения · {short_path(report.output, 96)}")
            errors = report.errors
            scan_errors = list(dict.fromkeys((*report.scan_errors, *scan_errors)))

        log_key = (scan_errors, len(errors), errors)
        if log_key == self.log_key:
            return
        self.log_key = log_key
        notes = []
        if scan_errors:
            notes.append("Ошибки чтения папок\n\n" + "\n".join(scan_errors))
        if errors:
            notes.append("Ошибки конвертации\n\n" + "\n\n".join(errors))
        scroll_position = self.notes.yview()[0]
        self.notes.configure(state="normal")
        self.notes.delete("1.0", "end")
        self.notes.insert("end", "\n\n".join(notes) if notes else "Ошибок нет")
        self.notes.configure(state="disabled")
        self.notes.yview_moveto(scroll_position)


def empty_preview() -> Image.Image:
    """Миниатюра стопки снимков для пустой области просмотра."""
    art = Image.new("RGBA", (640, 464))
    for angle, color in ((14, "#9385ef"), (-12, "#beb5ff"), (0, "#fafaff")):
        card = Image.new("RGBA", (448, 320))
        draw = ImageDraw.Draw(card)
        draw.rounded_rectangle((0, 0, 447, 319), 48, fill=color)
        if not angle:
            sky = ImageOps.colorize(Image.linear_gradient("L"), "#6555ed", "#ffb8ce")
            sky = sky.resize(card.size)
            scene = ImageDraw.Draw(sky)
            scene.ellipse((263, 65, 341, 143), fill="#ffe5c5")
            scene.polygon([(0, 215), (128, 97), (320, 281), (448, 200), (448, 320), (0, 320)], "#7562d6")
            scene.polygon([(0, 266), (110, 169), (212, 242), (342, 147), (448, 226),
                           (448, 320), (0, 320)], "#393482")
            mask = Image.new("L", card.size)
            ImageDraw.Draw(mask).rounded_rectangle((14, 14, 433, 305), 36, fill=255)
            card.paste(sky, mask=mask)
        layer = card.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        art.alpha_composite(layer, ((640-layer.width)//2, (464-layer.height)//2))
    return art.resize((160, 116), RESAMPLE)


def expand_badge(root):
    icon = Image.new("RGBA", (192, 192))
    draw = ImageDraw.Draw(icon)
    draw.ellipse((4, 4, 187, 187), fill=(12, 14, 23, 154), outline=(255, 255, 255, 110), width=4)
    for dx in (-1, 1):
        for dy in (-1, 1):
            x, y = 96 + dx*39, 96 + dy*39
            draw.line([(x-dx*25, y), (x, y), (x, y-dy*25)], fill="white", width=8)
    return ImageTk.PhotoImage(icon.resize((48, 48), RESAMPLE), master=root)


class PhotoViewer(tk.Canvas):
    """Масштаб задаётся относительно вписанного фото. Рисуем только видимую часть."""
    def __init__(self, app):
        self.app = app
        self.root = app.root
        self.previous = self.root.focus_get()
        # Отдельная поверхность без рамки и значка в панели задач. Размеры
        # конвертера не меняются ни на одном кадре, даже при выходе через Esc.
        overlay = self.overlay = tk.Toplevel(self.root, bg="#0b0c10")
        overlay.withdraw()
        overlay.overrideredirect(True)
        overlay.transient(self.root)
        left, top, w, h = monitor_bounds(self.root)
        overlay.geometry(f"{w}x{h}+{left}+{top}")
        overlay.attributes("-alpha", 0.0)
        super().__init__(overlay, bg="#0b0c10", highlightthickness=0, takefocus=True)
        self.pack(fill="both", expand=True)
        self.detail = None
        self.preview = self.image = app.preview_data
        self.job = None
        self.original = app.original_preview
        if not app.show_ai and self.image.size != app.original_size:
            self.job = app.aux.submit(preview_image, app.preview_path, (6000, 6000))
        if app.ai_preview is not None:
            self.compare_button = ttk.Button(self, command=self.compare, takefocus=False, padding=(14, 8))
            self.compare_button.place(relx=0.5, rely=1, y=-20, anchor="s")
            self.compare_caption()
            self.bind("<KeyRelease-space>", self.compare)
        self.zoom = self.target = 1.0
        self.closing = False
        self.drag_origin = None
        self.drag_pending = False
        self._transition = None
        self.item = self.create_image(0, 0, anchor="nw")
        self.photo = None
        self.tiles = {}
        self.bind("<MouseWheel>", self.wheel)
        self.bind("<Button-4>", self.wheel)
        self.bind("<Button-5>", self.wheel)
        self.bind("<Button-1>", self.press)
        self.bind("<B1-Motion>", self.drag)
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<Double-Button-1>", lambda e: self.press(e, double=True))
        for key in ("<Tab>", "<Shift-Tab>"):
            self.bind(key, lambda e: "break")
        canvas = app.canvas
        x, y, x2, y2 = canvas.bbox("picture")
        self.origin = (canvas.winfo_rootx() + (x+x2)/2, canvas.winfo_rooty() + (y+y2)/2, x2-x)
        self.fraction = 0
        app.viewer = self
        overlay.protocol("WM_DELETE_WINDOW", self.dismiss)
        overlay.bind("<Escape>", app.escape)
        overlay.bind("<F11>", app.open_viewer)
        overlay.deiconify()
        overlay.lift()
        overlay.update_idletasks()
        self.focus_force()
        self.grab_set()
        self.width = min(w, h*self.preview.width/self.preview.height)
        self.cx, self.cy = w/2, h/2
        self.slide(False)

    def slide(self, closing):
        x, y, width = self.origin
        x -= self.winfo_rootx()
        y -= self.winfo_rooty()
        cx, cy = self.cx, self.cy
        end = self.width*self.zoom
        start = self.fraction if closing else 1

        def frame(t):
            self.fraction = t = (1-t)*start if closing else t
            # При большом зуме сначала плавно отдаляем видимый участок.
            span = width * (end/width)**t
            shift = (span-width)/(end-width) if end != width else t
            self.render(x+(cx-x)*shift, y+(cy-y)*shift, span)
            self.overlay.attributes("-alpha", min(1.0, t*3))

        transition(self, 0.30, frame, self.leave if closing else self.sharpen)

    def compare_caption(self):
        action = "Показать оригинал" if self.image is self.app.ai_preview else "Показать результат"
        self.compare_button.configure(text=action + "   ·   Пробел")

    def compare(self, event=None):
        if self.closing or self._transition or self.drag_origin or self.job:
            return
        self.cancel_detail()
        if self.image is self.app.ai_preview:
            self.image = self.original
            if self.original.size != self.app.ai_preview.size:
                self.job = self.app.aux.submit(preview_image, self.app.preview_path, (6000, 6000))
        else:
            self.image = self.app.ai_preview
        self.compare_caption()
        self.render(self.cx, self.cy, self.width*self.zoom)
        self.sharpen()

    def sharpen(self):
        self.fraction = 1
        if self.job is not None and self.job.done():
            try:
                self.original, _ = self.job.result()
            except Exception:
                # Если исходник перемещён, доступно уже загруженное превью.
                pass
            self.image = self.original
            self.job = None
        if self.job is None and not self.drag_origin:
            self.draw_tiles(background=True)

    def cancel_detail(self):
        if self.detail:
            self.detail.cancel()
            self.detail = None

    def clear_tiles(self):
        if self.tiles:
            self.delete("tile")
            self.tiles.clear()

    def draw_tiles(self, background=False):
        # Сетка привязана к снимку. При движении пересчитываем только новые
        # участки у краёв экрана, независимо от полного размера фото при 16×.
        step = 192
        w, h = self.winfo_width(), self.winfo_height()
        width = max(1, round(self.width*self.zoom))
        height = max(1, round(self.width*self.zoom*self.preview.height/self.preview.width))
        left, top = round(self.cx-width/2), round(self.cy-height/2)
        if self.tiles:
            dx, dy = self.tile_origin
            self.move("tile", left-dx, top-dy)
        self.tile_origin = left, top
        for (x, y), (item, _) in list(self.tiles.items()):
            # Небольшой запас на смену направления у границы плитки.
            if not (-step-64 < left+x < w+64 and -step-64 < top+y < h+64):
                self.delete(item)
                del self.tiles[x, y]
        image = self.image
        iw, ih = image.size
        missing = {}
        for y in range(max(0, -top)//step*step, min(height, h-top), step):
            for x in range(max(0, -left)//step*step, min(width, w-left), step):
                if (x, y) in self.tiles:
                    continue
                x2, y2 = min(x+step, width), min(y+step, height)
                box = x*iw/width, y*ih/height, x2*iw/width, y2*ih/height
                missing[x, y] = (x2-x, y2-y), box

        def resize_tiles():
            return {key: image.resize(size, RESAMPLE, box=box)
                    for key, (size, box) in missing.items()}

        if background:
            # Полный кадр в высоком качестве готовим вне потока интерфейса.
            # При новом движении колеса устаревший результат не показываем.
            self.detail = self.app.aux.submit(resize_tiles)
        else:
            self.show_tiles(resize_tiles())

    def show_tiles(self, tiles):
        left, top = self.tile_origin
        for (x, y), tile in tiles.items():
            photo = ImageTk.PhotoImage(tile, master=self)
            item = self.create_image(left+x, top+y, image=photo, anchor="nw", tags="tile")
            self.tiles[x, y] = item, photo
        if self.photo is not None:
            self.itemconfigure(self.item, image="")
            self.photo = None

    def render(self, x, y, width):
        source = self.image
        height = width * source.height / source.width
        left, top = x - width/2, y - height/2
        x1, y1 = max(0, left), max(0, top)
        x2, y2 = min(self.winfo_width(), left+width), min(self.winfo_height(), top+height)
        if x1 >= x2 or y1 >= y2:
            return
        # Не выделяем буфер размером со снимок, увеличенный в 16 раз.
        crop = (max(0, (x1-left)/width*source.width), max(0, (y1-top)/height*source.height),
                min(source.width, (x2-left)/width*source.width),
                min(source.height, (y2-top)/height*source.height))
        size = max(1, round(x2-x1)), max(1, round(y2-y1))
        picture = source.resize(size, Image.Resampling.NEAREST, box=crop)
        self.clear_tiles()
        if self.photo and (self.photo.width(), self.photo.height()) == size:
            self.photo.paste(picture)
        else:
            self.photo = ImageTk.PhotoImage(picture, master=self)
            self.itemconfigure(self.item, image=self.photo)
        self.coords(self.item, x1, y1)

    def wheel(self, event):
        change = 1 if event.num == 4 or (event.num != 5 and event.delta > 0) else -1
        self.scale_at(event.x, event.y, self.target * 1.25**change)
        return "break"

    def scale_at(self, x, y, target):
        if self.closing:
            return
        self.drag_origin = None
        target = min(16, max(1, target))
        if target == self.target:
            return
        self.cancel_detail()
        if self.fraction < 1:
            if self._transition:
                self.after_cancel(self._transition)
                self._transition = None
            self.fraction = 1
            self.overlay.attributes("-alpha", 1.0)
        self.target = target
        w = self.width*self.zoom
        h = w*self.preview.height/self.preview.width
        self.anchor = (max(self.cx-w/2, min(x, self.cx+w/2)),
                       max(self.cy-h/2, min(y, self.cy+h/2)))
        self.configure(cursor="fleur" if target > 1 else "")
        # Новые события меняют цель, не откладывая уже запланированный кадр.
        now = time.monotonic()
        self.deadline = now + 0.09
        if not self._transition:
            self.last_frame = now - 0.016
            self._transition = self.after_idle(self.zoom_step)

    def zoom_step(self):
        now = time.monotonic()
        remaining = max(0, self.deadline - now)
        t = 1 - (remaining / (remaining + max(0.001, now-self.last_frame)))**3
        self.last_frame = now
        x, y = self.anchor
        old = self.zoom
        self.zoom = self.target if not remaining else old + (self.target-old)*t
        self.cx = x + (self.cx-x)*self.zoom/old
        self.cy = y + (self.cy-y)*self.zoom/old
        if self.target == 1:
            self.cx += (self.winfo_width()/2-self.cx)*t
            self.cy += (self.winfo_height()/2-self.cy)*t
        self.render(self.cx, self.cy, self.width*self.zoom)
        if remaining:
            delay = max(1, 16 - int((time.monotonic()-now)*1000))
            self._transition = self.after(delay, self.zoom_step)
        else:
            self._transition = None
            self.sharpen()

    def press(self, event, double=False):
        if self.closing:
            return
        bounds = self.bbox("tile" if self.tiles else self.item)
        if bounds and not (bounds[0] <= event.x < bounds[2] and bounds[1] <= event.y < bounds[3]):
            self.dismiss()
        elif double:
            self.scale_at(event.x, event.y, 1 if self.zoom > 1 else 2)
        elif self.zoom > 1:
            self.drag_origin = event.x, event.y

    def drag(self, event):
        if self.drag_origin is None or self.closing or self.zoom <= 1:
            return
        if self._transition:
            # Начало перетаскивания прерывает зум на видимом кадре.
            self.after_cancel(self._transition)
            self._transition = None
            self.target = self.zoom
        x, y = self.drag_origin
        self.drag_origin = event.x, event.y
        width = self.width*self.zoom
        height = width*self.preview.height/self.preview.width
        self.cx = max(32-width/2, min(self.winfo_width()+width/2-32, self.cx + event.x-x))
        self.cy = max(32-height/2, min(self.winfo_height()+height/2-32, self.cy + event.y-y))
        # Движения мыши часто приходят быстрее отрисовки. Применяем все
        # смещения, но обновляем видимый участок один раз за цикл Tk.
        if not self.drag_pending:
            self.cancel_detail()
            self.drag_pending = True
            self.after_idle(self.paint_drag)

    def paint_drag(self):
        self.drag_pending = False
        if self.closing or self._transition:
            return
        if self.tiles:
            self.draw_tiles()
        else:
            self.render(self.cx, self.cy, self.width*self.zoom)
            if not self.drag_origin:
                self.sharpen()

    def release(self, event):
        if self.drag_origin:
            self.drag_origin = None
            if not (self.drag_pending or self.tiles or self.detail or self._transition or self.closing):
                self.sharpen()

    def dismiss(self):
        if not self.closing:
            self.closing = True
            if self.job is not None:
                self.job.cancel()
            self.cancel_detail()
            self.slide(True)

    def leave(self):
        self.app.viewer = None
        self.grab_release()
        self.overlay.destroy()
        self.root.focus_set()
        if self.previous and self.previous.winfo_exists():
            self.previous.focus_set()


class ConverterApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title(APP_NAME)
        root.geometry("1020x710")
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        icon = make_app_icon()
        self.window_icons = tuple(
            ImageTk.PhotoImage(icon.resize((size, size), RESAMPLE), master=root) for size in ICON_SIZES
        )
        root.iconphoto(True, *self.window_icons)
        if sys.platform == "win32":
            # Иконка конкретного окна создаёт нативную рамку, пока окно скрыто.
            root.iconphoto(False, *self.window_icons)
        self.brand_icon = ImageTk.PhotoImage(icon.resize((39, 39), RESAMPLE), master=root)

        self.dark = True
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.source: Path | None = None
        self.source_is_folder = False
        self.explicit_output: Path | None = None
        self.result_folder: Path | None = None
        self.all_files: list[Path] = []
        self.files: list[Path] = []
        self.scan_errors: list[str] = []
        self.details: ProcessingDetails | None = None
        self.last_report: BatchReport | None = None
        self.index = 0
        self.aux = ThreadPoolExecutor(2, thread_name_prefix="photo-ui")
        self.install_directory = fotogran_updates.installed_directory() if fotogran_updates else None
        self.welcome_pending = False
        self.startup_update: SimpleQueue[fotogran_updates.Release | None] | None = None
        self.scan_stop = Event()
        self.scan_job: Future | None = None
        self.preview_job: tuple[Path, Future, bool] | None = None
        self.preview_path: Path | None = None
        self.preview_loaded: Path | None = None
        self.original_size = None
        self.original_preview: Image.Image | None = None
        self.ai_preview: Image.Image | None = None
        self.show_ai = False
        self.preview_photo: ImageTk.PhotoImage | None = None
        self.draw_id: str | None = None
        self.preview_text = ""
        self.batch: Batch | None = None
        self.check_job: Future | None = None
        self.pool: ThreadPoolExecutor | None = None
        self.closing = False

        self.from_format = tk.StringVar(value=AUTO)
        self.to_format = tk.StringVar(value="JPEG")
        self.source_text = tk.StringVar(value="Фото или папка не выбраны")
        self.output_text = tk.StringVar(value="Папка «Конвертация» рядом\nс исходниками")
        self.status = tk.StringVar(value="Выберите фотографии для конвертации")
        self.summary = tk.StringVar()
        self.preview_position = tk.StringVar(value="0 из 0")
        self.photo_name = tk.StringVar(value="Нет фотографий")
        self.photo_size = tk.StringVar()

        self.viewer = None
        self.minimize_requested = False
        self.menu = None
        self.sheet = None
        self.cover = None
        self.tiles = {}
        self.motion_id = None
        self.reveal = 0.0
        self.progress_target = 0
        self.progress_shown = 0
        self.build_ui()
        self.apply_theme()
        root.bind("<Map>", self.on_window_map, add="+")
        root.bind("<Escape>", self.escape)
        root.bind("<Tab>", self.tab_focus)
        root.bind("<Shift-Tab>", self.tab_focus)
        self.update_preview()
        self.update_controls()
        root.update_idletasks()
        self.poll_id = root.after(32, self.poll)
        if self.install_directory is not None:
            result = SimpleQueue()
            self.startup_update = result
            Thread(
                target=lambda: result.put(fotogran_updates.newer_startup_release(APP_VERSION)),
                name="fotogran-startup-update",
                daemon=True,
            ).start()

    def build_ui(self) -> None:
        root = self.root
        family = font.nametofont("TkDefaultFont").actual("family")
        if sys.platform.startswith("linux") and "Noto Sans" in font.families(root):
            family = "Noto Sans"
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        header = ttk.Frame(root, padding=(26, 15, 26, 13))
        self.header = header
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(1, weight=1)
        ttk.Label(header, image=self.brand_icon).grid(row=0, column=0, padx=(0, 11), sticky="w")
        ttk.Label(header, text=APP_HEADING, style="Title.TLabel").grid(row=0, column=1, sticky="w")
        self.recovery_button = ttk.Button(header, style="Header.TButton", text="Восстановить поврежденное фото",
                                          command=self.show_recovery)
        self.recovery_button.grid(row=0, column=2, sticky="e", padx=(0, 8))
        ttk.Button(header, style="Header.TButton", text="О программе", command=self.show_about).grid(
            row=0, column=3, sticky="e", padx=(0, 8)
        )
        self.theme_button = ttk.Button(header, style="Header.TButton", width=14, command=self.toggle_theme)
        self.theme_button.grid(row=0, column=4, sticky="e")

        main = ttk.Frame(root, padding=(26, 0, 26, 18))
        self.main = main
        main.grid(row=1, column=0, sticky="nsew")
        main.columnconfigure(1, weight=1)
        main.rowconfigure(0, weight=1)

        self.path_font = font.Font(root=root, family=family, size=10)
        controls = ttk.Frame(main, style="Panel.TFrame", padding=(17, 15))
        controls.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        controls.columnconfigure(0, weight=1, minsize=254)
        # Резервируем место для двух строк при любом выбранном файле.
        path_height = 2*self.path_font.metrics("linespace") + 2
        controls.rowconfigure(2, minsize=path_height+17)
        controls.rowconfigure(11, minsize=path_height+7)
        ttk.Label(controls, text="Источник", style="Heading.TLabel").grid(sticky="w")
        buttons = ttk.Frame(controls, style="Card.TFrame")
        buttons.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        buttons.columnconfigure((0, 1), weight=1)
        self.file_button = ttk.Button(buttons, text="Выбрать одно фото", command=self.pick_file)
        self.file_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.folder_button = ttk.Button(buttons, text="Выбрать папку", command=self.pick_folder)
        self.folder_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        ttk.Label(
            controls, textvariable=self.source_text, style="Note.TLabel",
            width=1, justify="left", font=self.path_font,
        ).grid(row=2, column=0, sticky="ew", pady=(7, 10))
        ttk.Frame(controls, height=1, style="Line.TFrame").grid(row=3, column=0, sticky="ew")

        ttk.Label(controls, text="Форматы", style="Heading.TLabel").grid(
            row=4, column=0, sticky="w", pady=(10, 0)
        )
        formats = ttk.Frame(controls, style="Card.TFrame")
        formats.grid(row=5, column=0, sticky="ew", pady=(7, 10))
        formats.columnconfigure((0, 1), weight=1, uniform="formats")
        ttk.Label(formats, text="Входной", style="Note.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(formats, text="Выходной", style="Note.TLabel").grid(
            row=0, column=1, sticky="w", padx=(4, 0)
        )
        self.from_box = FormatButton(formats, self, self.from_format, (AUTO, *INPUT_FORMATS), self.apply_filter)
        self.from_box.grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=(4, 0))
        self.to_box = FormatButton(formats, self, self.to_format, SAVE_FORMATS)
        self.to_box.grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=(4, 0))
        ttk.Frame(controls, height=1, style="Line.TFrame").grid(row=6, column=0, sticky="ew")

        self.restore = False
        self.ai_switch = AISwitch(controls, self, family)
        self.restore_button = ttk.Button(self.ai_switch, command=self.toggle_restore, padding=(7, 5))
        self.ai_switch.grid(row=7, column=0, sticky="ew", pady=(2, 3))
        ttk.Frame(controls, height=1, style="Line.TFrame").grid(row=8, column=0, sticky="ew")

        ttk.Label(controls, text="Сохранение", style="Heading.TLabel").grid(
            row=9, column=0, sticky="w", pady=(10, 0)
        )
        out_actions = ttk.Frame(controls, style="Card.TFrame")
        out_actions.grid(row=10, column=0, sticky="ew", pady=(7, 0))
        out_actions.columnconfigure(0, weight=1)
        self.out_button = ttk.Button(out_actions, text="Выбрать место", command=self.pick_output)
        self.out_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.default_button = ttk.Button(out_actions, text="По умолчанию", command=self.reset_output)
        self.default_button.grid(row=0, column=1, sticky="e")
        ttk.Label(
            controls, textvariable=self.output_text, style="Note.TLabel",
            width=1, justify="left", font=self.path_font,
        ).grid(row=11, column=0, sticky="ew", pady=(7, 0))
        self.open_button = ttk.Button(
            controls, text="Открыть папку", command=self.open_results, state="disabled"
        )
        self.open_button.grid(row=12, column=0, sticky="ew", pady=(8, 0))
        controls.rowconfigure(13, weight=1, minsize=12)

        run_actions = ttk.Frame(controls, style="Card.TFrame")
        run_actions.grid(row=14, column=0, sticky="ew")
        run_actions.columnconfigure(0, weight=1)
        self.start_button = ttk.Button(
            run_actions, text="Конвертировать", command=self.start, style="Primary.TButton"
        )
        self.start_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.cancel_button = ttk.Button(run_actions, text="Остановить", command=self.cancel)
        self.cancel_button.grid(row=0, column=1, sticky="ns")

        preview = ttk.Frame(main, style="Panel.TFrame", padding=16)
        preview.grid(row=0, column=1, sticky="nsew")
        preview.columnconfigure(0, weight=1)
        preview.rowconfigure(1, weight=1)
        self.preview_heading = ttk.Label(preview, text="Предпросмотр", style="Heading.TLabel")
        self.preview_heading.grid(row=0, column=0, sticky="w", pady=(6, 14))
        self.ai_preview_button = ttk.Button(preview, text="Предпросмотр с ИИ", style="Primary.TButton",
                                            padding=(12, 6), command=self.toggle_ai_preview)
        self.ai_preview_button.grid(row=0, column=0, sticky="e", pady=(0, 8))
        self.ai_preview_button.grid_remove()
        self.canvas = tk.Canvas(preview, highlightthickness=0, width=1, height=1)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", self.schedule_draw)
        self.expand_icon = expand_badge(root)
        self.canvas.bind("<Button-1>", self.open_viewer)
        root.bind("<F11>", self.open_viewer)
        self.canvas_font = (family, 11)
        self.art_image = empty_preview()
        self.empty_art = ImageTk.PhotoImage(self.art_image, master=root)

        nav = ttk.Frame(preview, style="Card.TFrame")
        nav.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        nav.columnconfigure(0, weight=1)
        ttk.Label(nav, textvariable=self.photo_name, style="Card.TLabel", width=1).grid(
            row=0, column=0, sticky="ew", padx=(0, 8)
        )
        ttk.Label(nav, textvariable=self.photo_size, style="Note.TLabel").grid(
            row=1, column=0, sticky="w"
        )
        self.prev_button = ttk.Button(nav, text="‹", width=3, command=partial(self.move_preview, -1))
        self.prev_button.grid(row=0, column=1, rowspan=2)
        ttk.Label(nav, textvariable=self.preview_position, style="Note.TLabel", anchor="center").grid(
            row=0, column=2, rowspan=2, padx=8
        )
        self.next_button = ttk.Button(nav, text="›", width=3, command=partial(self.move_preview, 1))
        self.next_button.grid(row=0, column=3, rowspan=2)

        footer = ttk.Frame(main, style="Panel.TFrame", padding=(18, 14))
        self.footer = footer
        footer.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        footer.columnconfigure(0, weight=1)
        self.progress = tk.Canvas(footer, height=8, width=1, highlightthickness=0)
        self.progress.create_line(4, 4, 4, 4, width=7, capstyle="round", tags="track")
        self.progress.create_line(4, 4, 4, 4, width=7, capstyle="round", tags="fill", state="hidden")
        self.progress.bind("<Configure>", self.animate)
        self.progress.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.status_label = ttk.Label(footer, textvariable=self.status, style="Card.TLabel")
        self.status_label.grid(row=1, column=0, sticky="w")
        ttk.Label(footer, textvariable=self.summary, style="Note.TLabel").grid(
            row=2, column=0, sticky="w"
        )
        self.details_button = ttk.Button(footer, text="Подробнее", command=self.show_details)
        self.details_button.grid(row=1, column=2, rowspan=2, padx=(10, 0))

    def open_viewer(self, event=None):
        if self.viewer:
            self.viewer.dismiss()
        elif (not self.minimize_requested and self.preview_data is not None and self.canvas.bbox("picture")
              and not (self.sheet or self.menu or self.cover or self.closing or getattr(self.root, "_transition", None))):
            PhotoViewer(self)
        return "break"

    def escape(self, _event):
        if self.viewer:
            self.viewer.dismiss()
            return "break"
        if self.sheet:
            self.sheet.dismiss()
            return "break"

    def tab_focus(self, event):
        if not self.sheet or not str(event.widget).startswith(str(self.sheet) + "."):
            return
        current = event.widget
        while True:
            current = current.tk_focusPrev() if event.state & 1 else current.tk_focusNext()
            if current == event.widget:
                break
            if str(current).startswith(str(self.sheet) + "."):
                current.focus_set()
                break
        return "break"

    def toggle_theme(self) -> None:
        if self.viewer or self.sheet or self.menu or self.cover or self.closing:
            return
        self.ai_switch.stop_burst()
        root = self.root
        root.update_idletasks()
        image = window_image(root)
        self.dark = not self.dark
        if image is None or image.size != (root.winfo_width(), root.winfo_height()):
            self.apply_theme()
            return
        button = self.theme_button
        x = button.winfo_rootx() - root.winfo_rootx() + button.winfo_width()//2
        y = button.winfo_rooty() - root.winfo_rooty() + button.winfo_height()//2
        cover = self.cover = tk.Label(root, borderwidth=0, highlightthickness=0)
        cover.photo = ImageTk.PhotoImage(image, master=root)
        cover.configure(image=cover.photo)
        cover.bind("<Destroy>", lambda e: setattr(self, "cover", None))
        if sys.platform == "win32":
            # Перекрываем клиентскую область до смены стилей. Отдельное окно
            # успевало показать новую тему, а затем снова старую перед волной.
            cover.place(x=0, y=0)
            cover.update_idletasks()
            if not cover.winfo_viewable():
                cover.destroy()
                self.apply_theme()
                return
            cover.grab_set()
        self.apply_theme()
        root.update_idletasks()
        if sys.platform == "win32":
            reveal_theme(cover, x, y, *image.size)
            return

        target = window_image(root)
        if target is None or target.size != image.size:
            cover.destroy()
            return
        cover.place(x=0, y=0)

        def redraw(t):
            if t <= 0 or t >= 1:
                return
            alpha = wave_mask(image.size, x, y, t)
            cover.photo.paste(Image.composite(target, image, alpha))

        transition(cover, 0.44, redraw, cover.destroy)

    def show(self) -> None:
        root = self.root
        root.attributes("-alpha", 0.0)
        root.deiconify()
        root.update_idletasks()
        # Учитываем реальную рамку Windows и панель задач до появления окна.
        left, top, width, height = monitor_bounds(root, work=True)
        border_w = border_h = 0
        if sys.platform == "win32":
            frame = wintypes.RECT()
            hwnd = wintypes.HWND(int(str(root.wm_frame()), 0))
            if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(frame)):
                border_w = frame.right - frame.left - root.winfo_width()
                border_h = frame.bottom - frame.top - root.winfo_height()
            bind_window_commands(self)
        available_w, available_h = width-border_w, height-border_h
        w = min(root.winfo_width(), available_w)
        # Заголовок и основная панель уже включают внешние отступы.
        required_h = self.header.winfo_reqheight() + self.main.winfo_reqheight()
        h = min(max(root.winfo_height(), required_h), available_h)
        x = left + (available_w-w)//2
        y = top + (available_h-h)//2
        root.geometry(f"{w}x{h}+{x}+{y}")
        self.refresh_caption()
        self.welcome_pending = self.install_directory is not None

    def minimize(self):
        self.minimize_requested = False
        root = self.root
        alpha = root.attributes("-alpha")
        transition(root, 0.16, lambda t: root.attributes("-alpha", alpha*(1-t)), root.iconify)

    def on_window_map(self, event: tk.Event) -> None:
        if event.widget is self.root and not self.closing and not self.viewer:
            self.refresh_caption()
            if self.root.attributes("-alpha") < 1:
                transition(self.root, 0.22, lambda t: self.root.attributes("-alpha", t))

    def fade_out(self):
        self.closing = True
        alpha = self.root.attributes("-alpha")
        transition(self.root, 0.16, lambda t: self.root.attributes("-alpha", alpha*(1-t)), self.destroy)

    def refresh_caption(self) -> bool:
        return set_caption_colors(self.root, self.palette, self.dark)

    def rounded_controls(self) -> None:
        # Tk растягивает середину плитки, сохраняя радиус углов при любом размере окна.
        p, style = self.palette, self.style
        prefix = "Night" if self.dark else "Day"

        def tile(fill, radius, base, outline=None):
            key = fill, radius, base, outline
            if key not in self.tiles:
                # Большая середина уменьшает число операций отрисовки Tk на Windows.
                size = radius * 2 + 2 + (128 if radius == 18 else 32)
                image = Image.new("RGB", (size * 4, size * 4), base)
                ImageDraw.Draw(image).rounded_rectangle(
                    (0, 0, image.width - 1, image.height - 1), radius * 4,
                    fill=fill, outline=outline, width=4,
                )
                self.tiles[key] = ImageTk.PhotoImage(image.resize((size, size), RESAMPLE), master=self.root)
            return self.tiles[key]

        panel = prefix + "Panel"
        if panel not in style.element_names():
            style.element_create(panel, "image", tile(p["card"], 18, p["bg"], p["edge"]),
                                 border=19, width=1, height=1, padding=0, sticky="nsew")
        style.layout("Panel.TFrame", [(panel, {"sticky": "nsew"})])
        style.configure("Panel.TFrame", background=p["card"])
        arrow = prefix + "Chevron"
        if arrow not in style.element_names():
            icon = Image.new("RGBA", (56, 40))
            ImageDraw.Draw(icon).line([(6, 11), (28, 31), (50, 11)], fill=p["muted"], width=7, joint="curve")
            self.tiles[arrow] = ImageTk.PhotoImage(icon.resize((14, 10), RESAMPLE), master=self.root)
            style.element_create(arrow, "image", self.tiles[arrow])
        for name, key, hover in (("TButton", "button", "hover"),
                                 ("Primary.TButton", "accent", "accent_hover"),
                                 ("Header.TButton", "button", "hover")):
            element = prefix + name.replace(".", "")
            base = p["bg" if name == "Header.TButton" else "card"]
            if element not in style.element_names():
                style.element_create(
                    element, "image", tile(p[key], 10, base),
                    ("disabled", tile(base, 10, base, p["edge"])),
                    ("pressed", tile(p["edge"] if key == "button" else p["accent"], 10, base)),
                    ("focus", tile(p[key], 10, base, p["muted"])),
                    ("active", tile(p[hover], 10, base)),
                    border=11, width=1, height=1, padding=0, sticky="nsew",
                )
            style.layout(name, [(element, {"sticky": "nsew", "children": [
                ("Button.padding", {"sticky": "nsew", "children": [
                    ("Button.label", {"sticky": "nsew"})]})]})])

        style.configure("Format.TButton", anchor="w")
        style.layout("Format.TButton", [(prefix + "TButton", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                (arrow, {"side": "right", "sticky": "e"}),
                ("Button.label", {"sticky": "nsew"})]})]})])

    def apply_theme(self) -> None:
        p = DARK if self.dark else LIGHT
        self.palette = p
        style = self.style
        family = self.canvas_font[0]
        self.root.configure(background=p["bg"])
        style.configure("TFrame", background=p["bg"])
        style.configure("Card.TFrame", background=p["card"])
        style.configure("TLabel", background=p["bg"], foreground=p["text"], font=(family, 10))
        style.configure("Title.TLabel", font=(family, 24, "bold"))
        style.configure("Card.TLabel", background=p["card"])
        style.configure("Recovery.TCheckbutton", background=p["card"], foreground=p["text"],
                        font=(family, 10), indicatorbackground=p["button"], indicatorforeground=p["text"])
        style.map("Recovery.TCheckbutton", background=[("active", p["card"])],
                  indicatorbackground=[("selected", p["accent"])], indicatorforeground=[("selected", "#ffffff")])
        style.configure("Heading.TLabel", background=p["card"], font=(family, 12, "bold"))
        style.configure("Note.TLabel", background=p["card"], foreground=p["muted"])
        style.configure("Success.TLabel", background=p["card"], foreground=p["success"])
        style.configure("Warning.TLabel", background=p["card"], foreground=p["warning"])
        style.configure("TSeparator", background=p["edge"])
        style.configure("Line.TFrame", background=p["edge"])
        style.configure(
            "TEntry", foreground=p["text"], fieldbackground=p["preview"], bordercolor=p["edge"],
            lightcolor=p["edge"], darkcolor=p["edge"], insertcolor=p["text"],
            selectforeground=p["text"], selectbackground=p["accent"],
        )
        style.configure(
            "Treeview", background=p["preview"], fieldbackground=p["preview"],
            foreground=p["text"], bordercolor=p["edge"], lightcolor=p["edge"], darkcolor=p["edge"],
            rowheight=24, font=(family, 10),
        )
        style.configure(
            "Treeview.Heading", background=p["button"], foreground=p["text"],
            bordercolor=p["edge"], lightcolor=p["button"], darkcolor=p["button"], padding=(5, 3),
        )
        style.configure(
            "TScrollbar", background=p["button"], troughcolor=p["preview"], bordercolor=p["edge"],
            lightcolor=p["button"], darkcolor=p["button"], arrowcolor=p["muted"],
        )
        style.map(
            "Treeview", background=[("selected", p["accent"])],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "TButton", background=p["button"], foreground=p["text"], bordercolor=p["edge"],
            lightcolor=p["button"], darkcolor=p["button"], focuscolor=p["muted"], padding=(11, 8),
            font=(family, 10),
        )
        style.map(
            "TButton",
            background=[("disabled", p["card"]), ("active", p["hover"])],
            foreground=[("disabled", p["muted"])],
        )
        style.configure(
            "Primary.TButton", background=p["accent"], foreground="#ffffff", padding=(12, 10),
            bordercolor=p["accent"], lightcolor=p["accent"], darkcolor=p["accent"],
            font=(family, 10, "bold"),
        )
        style.map(
            "Primary.TButton",
            background=[("disabled", p["button"]), ("active", p["accent_hover"])],
            foreground=[("disabled", p["muted"])],
            bordercolor=[("disabled", p["edge"])],
            lightcolor=[("disabled", p["button"])],
            darkcolor=[("disabled", p["button"])],
        )
        style.configure(
            "TCombobox", background=p["button"], fieldbackground=p["button"],
            foreground=p["text"], arrowcolor=p["text"], bordercolor=p["edge"],
            lightcolor=p["button"], darkcolor=p["button"], padding=(10, 7), arrowsize=19,
        )
        style.map(
            "TCombobox", fieldbackground=[("readonly", p["button"]), ("disabled", p["card"])],
            foreground=[("disabled", p["muted"])],
            selectbackground=[("readonly", p["button"])], selectforeground=[("readonly", p["text"])],
        )
        style.configure(
            "Horizontal.TProgressbar", background=p["accent"], troughcolor=p["button"],
            bordercolor=p["button"], lightcolor=p["accent"], darkcolor=p["accent"], thickness=7,
        )
        self.rounded_controls()
        self.ai_switch.draw()
        self.canvas.configure(background=p["card"])
        self.progress.configure(background=p["card"])
        self.progress.itemconfigure("track", fill=p["button"])
        self.progress.itemconfigure("fill", fill=p["accent_hover"])
        self.animate()
        self.theme_button.configure(text="Светлая тема" if self.dark else "Тёмная тема")
        self.refresh_caption()
        # Цвет рамки меняется независимо от фотографии. Не масштабируем
        # исходник повторно при переключении темы.
        if self.preview_photo is not None:
            self.canvas.itemconfigure("surface", fill=p["preview"])
        else:
            self.schedule_draw()

    def pick_file(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self.root, title="Выберите фотографию",
            filetypes=[("Фотографии", PHOTO_PATTERNS), ("Все файлы", "*")],
        )
        if selected:
            self.choose_source(Path(selected), is_folder=False)

    def pick_folder(self) -> None:
        initial = self.source_directory()
        if sys.platform == "win32":
            try:
                selected = windows_photo_folder(self.root, initial)
            except OSError as error:
                self.show_message("Не удалось выбрать папку", str(error))
                return
        else:
            selected = FolderPicker(self, "Выберите папку с фотографиями", initial).show()
        if selected:
            self.choose_source(selected, is_folder=True)

    def source_directory(self) -> Path:
        if self.source is None:
            return Path.home()
        return self.source if self.source_is_folder else self.source.parent

    def panel_path(self, path):
        # Две строки максимум даже для длинных имён без пробелов.
        text = str(path).replace("\n", " ").replace("\r", " ")
        if self.path_font.measure(text) <= 248:
            return text
        parent, name = os.path.split(text)

        def fit(line):
            if self.path_font.measure(line) <= 248:
                return line
            for n in range(min(32, len(line)//2), 0, -1):
                compact = line[:n] + "…" + line[-n:]
                if self.path_font.measure(compact) <= 248:
                    return compact
            return "…"

        return "\n".join(fit(part) for part in (parent, name) if part)

    def choose_source(self, source: Path, is_folder: bool) -> None:
        self.source = source
        self.source_is_folder = is_folder
        self.source_text.set(self.panel_path(source))
        self.from_format.set(AUTO if is_folder else EXTENSION_FORMAT.get(source.suffix.lower(), AUTO))
        self.update_output()

    def pick_output(self) -> None:
        initial = self.explicit_output
        if initial is None or not initial.is_dir():
            initial = self.source_directory()
        if sys.platform == "win32":
            folder = filedialog.askdirectory(
                parent=self.root, title="Папка сохранения", initialdir=str(initial),
                mustexist=True,
            )
            selected = Path(folder) if folder else None
        else:
            selected = FolderPicker(self, "Папка сохранения", initial, allow_create=True).show()
        if selected:
            self.explicit_output = selected
            self.update_output()

    def reset_output(self) -> None:
        self.explicit_output = None
        self.update_output()

    def output_folder(self) -> Path | None:
        if self.explicit_output is None and self.source is None:
            return None
        return (self.explicit_output or self.source_directory()) / DEFAULT_FOLDER

    def open_results(self) -> None:
        if self.result_folder is None or self.sheet:
            return
        try:
            open_folder(self.result_folder)
        except OSError as error:
            self.show_message("Не удалось открыть папку", str(error))

    def update_output(self) -> None:
        self.result_folder = None
        self.open_button.configure(state="disabled")
        output = self.output_folder()
        self.output_text.set(self.panel_path(output) if output else "Папка «Конвертация» рядом\nс исходниками")
        self.scan_errors.clear()
        if self.source_is_folder:
            self.all_files = []
            self.scan_job = self.aux.submit(scan_folder, self.source, output, self.scan_stop)
        elif self.source is not None:
            self.all_files = [self.source]
        self.apply_filter()

    def apply_filter(self, _event: tk.Event | None = None) -> None:
        self.last_report = None
        fmt = self.from_format.get()
        self.files = [
            path for path in self.all_files
            if fmt == AUTO or EXTENSION_FORMAT.get(path.suffix.lower()) == fmt
        ]
        self.index = 0
        self.progress_target = 0
        self.progress_shown = 0
        self.summary.set("")
        self.status_label.configure(style="Card.TLabel")
        if self.scan_job is not None:
            self.status.set("Поиск фотографий…")
        elif self.files:
            self.status.set(f"Готово к конвертации · файлов {len(self.files)}")
        elif self.scan_errors:
            self.status.set("Не удалось прочитать все папки")
        elif self.source:
            self.status.set("Нет фотографий выбранного формата")
        self.update_preview()
        self.update_controls()
        self.refresh_details(self.last_report)

    def update_dimensions(self):
        if self.original_size is None:
            return
        w, h = self.original_size
        self.photo_size.set(f"{self.preview_path.suffix} · {w} × {h} пикс.")

    @property
    def preview_data(self):
        return self.ai_preview if self.show_ai else self.original_preview

    def toggle_restore(self):
        if (not self.ai_switch.enabled or self.batch or self.sheet or self.viewer or self.menu
                or self.cover or self.closing or (self.preview_job and self.preview_job[2])):
            return
        self.restore = not self.restore
        self.ai_preview = None
        self.show_ai = False
        self.refresh_ai_preview()

    def refresh_ai_preview(self, *, reveal=False):
        if self.ai_switch.enabled:
            self.restore_button.configure(text="✓ Реставрация" if self.restore else "Реставрация",
                                          style="Primary.TButton" if self.restore else "TButton")
            self.restore_button.place(relx=0.52, rely=0.5, anchor="center")
        else:
            self.restore = False
            self.restore_button.place_forget()
        if not self.ai_switch.enabled or self.original_preview is None:
            self.ai_preview_button.grid_remove()
            self.ai_preview = None
            self.show_ai = False
            self.preview_heading.configure(text="Предпросмотр")
        else:
            title = "Реставрация" if self.restore else "Результат с ИИ"
            heading = title if self.show_ai else "Оригинал"
            if self.restore:
                heading += " · ИИ может изменить черты лица"
            self.preview_heading.configure(text=heading)
            self.ai_preview_button.configure(text="Показать оригинал" if self.show_ai else "Предпросмотр с ИИ")
            self.ai_preview_button.grid()
        self.update_dimensions()
        self.draw_preview(reveal=reveal)

    def toggle_ai_preview(self):
        if (not self.ai_switch.enabled or self.original_preview is None or self.preview_job
                or self.sheet or self.batch or self.viewer or self.menu or self.cover or self.closing):
            return
        if self.ai_preview is not None:
            self.show_ai = not self.show_ai
            self.refresh_ai_preview()
            return
        self.preview_progress = 0.0
        job = self.aux.submit(preview_image, self.preview_path, (6000, 6000), True, self.restore,
                              lambda value: setattr(self, "preview_progress", value))
        self.preview_job = self.preview_path, job, True
        MiaProgress(self, preview=True)

    def update_preview(self) -> None:
        self.original_size = None
        self.original_preview = None
        self.preview_loaded = None
        self.preview_path = self.files[self.index] if self.files else None
        self.preview_position.set(f"{self.index + 1} из {len(self.files)}" if self.files else "0 из 0")
        self.photo_name.set(self.preview_path.name if self.preview_path else "Нет фотографий")
        self.photo_size.set("")
        if self.preview_path is not None:
            self.preview_text = "Загрузка изображения…"
        elif self.scan_job is not None:
            self.preview_text = "Поиск фотографий…"
        elif self.source is not None:
            self.preview_text = "Нет фотографий для просмотра"
        else:
            self.preview_text = "Выберите одно фото или папку"
        # Отменяем устаревшие кадры и запускаем декодирование без ожидания опроса.
        if self.preview_job is not None:
            self.preview_job[1].cancel()
            self.preview_job = None
        if self.preview_path is not None:
            self.preview_job = self.preview_path, self.aux.submit(preview_image, self.preview_path), False
        self.refresh_ai_preview()

    def move_preview(self, step: int) -> None:
        next_index = self.index + step
        if 0 <= next_index < len(self.files):
            self.index = next_index
            self.update_preview()
            self.update_controls()

    def schedule_draw(self, _event: tk.Event | None = None) -> None:
        if self.draw_id is None and not self.viewer:
            self.draw_id = self.root.after_idle(self.draw_preview)

    def draw_preview(self, *, reveal=False) -> None:
        if self.draw_id is not None:
            self.root.after_cancel(self.draw_id)
            self.draw_id = None
        self.canvas.delete("all")
        self.canvas.configure(cursor="hand2" if self.preview_data is not None else "")
        self.preview_photo = None
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        x, y = width / 2, height / 2
        p = self.palette
        r = min(16, x, y)
        self.canvas.create_polygon(
            r, 0, width-r, 0, width, 0, width, r, width, height-r, width, height,
            width-r, height, r, height, 0, height, 0, height-r, 0, r, 0, 0,
            smooth=True, fill=p["preview"], tags="surface",
        )
        self.reveal = 0.0
        if self.preview_data is None:
            loading = self.scan_job is not None or self.preview_path != self.preview_loaded
            if loading:
                self.canvas.create_oval(x-15, y-35, x+15, y-5, outline=p["edge"], width=3)
                self.canvas.create_arc(x-15, y-35, x+15, y-5, style="arc", extent=105,
                                       outline=p["accent_hover"], width=3, tags="spinner")
            elif self.source is None and height > 170:
                self.canvas.create_image(x, y-22, image=self.empty_art, tags="art")
            self.canvas.create_text(
                x, y + (22 if loading else 57 if self.source is None and height > 170 else 0),
                text=self.preview_text, fill=p["muted"], font=self.canvas_font,
                width=max(1, width - 28), justify="center",
            )
        else:
            picture = self.preview_data
            # При сравнении «до / после» масштаб и положение снимка совпадают.
            ow, oh = self.original_preview.size
            scale = min(1, max(1, width-32)/ow, max(1, height-32)/oh)
            size = max(1, round(ow*scale)), max(1, round(oh*scale))
            if picture.size != size:
                picture = picture.resize(size, RESAMPLE, reducing_gap=2)
            self.preview_photo = ImageTk.PhotoImage(picture, master=self.root)
            self.canvas.create_image(x, y, image=self.preview_photo, tags="picture")
            self.canvas.create_image(x, y, image=self.expand_icon, tags="expand")
            if reveal:
                self.reveal = time.monotonic() + 0.22
        self.animate()

    def animate(self, _event=None) -> None:
        if self.motion_id is not None:
            return
        now = time.monotonic()
        moving = False
        if self.canvas.find_withtag("spinner"):
            self.canvas.itemconfigure("spinner", start=(-now * 360) % 360)
            moving = True
        if self.reveal:
            remaining = max(0, (self.reveal - now) / 0.22)
            self.canvas.coords("picture", self.canvas.winfo_width()/2,
                               self.canvas.winfo_height()/2 + 14 * remaining**3)
            self.canvas.coords("expand", *self.canvas.coords("picture"))
            if remaining:
                moving = True
            else:
                self.reveal = 0.0

        bar = self.progress
        span = max(1, bar.winfo_width() - 8)
        bar.coords("track", 4, 4, span+4, 4)
        busy = self.scan_job is not None or self.check_job is not None or (
            self.batch is not None and not self.progress_target)
        if busy:
            self.progress_shown = 0
            left = 0.38 * (1 - math.cos(now * 4))
            right = left + 0.24
            moving = True
        else:
            left = 0
            gap = self.progress_target - self.progress_shown
            if gap * span > 0.6:
                self.progress_shown += gap * 0.28
                moving = True
            else:
                self.progress_shown = self.progress_target
            right = self.progress_shown
        bar.itemconfigure("fill", state="normal" if right else "hidden")
        if right:
            bar.coords("fill", 4 + left*span, 4, 4 + right*span, 4)
        if moving:
            self.motion_id = self.root.after(16, self.next_frame)

    def next_frame(self) -> None:
        self.motion_id = None
        self.animate()

    def update_controls(self) -> None:
        busy = self.scan_job is not None or self.batch is not None
        for button in (self.file_button, self.folder_button, self.out_button, self.recovery_button):
            button.configure(state="disabled" if busy else "normal")
        self.default_button.configure(state="normal" if not busy and self.explicit_output else "disabled")
        for box in (self.from_box, self.to_box):
            box.configure(state="disabled" if busy else "normal")
        self.start_button.configure(state="normal" if self.files and not busy else "disabled")
        self.ai_switch.configure(state="disabled" if self.batch else "normal",
                                 cursor="arrow" if self.batch else "hand2")
        self.restore_button.configure(state="disabled" if self.batch else "normal")
        can_cancel = self.batch is not None and not self.batch.stop.is_set()
        self.cancel_button.configure(state="normal" if can_cancel else "disabled")
        self.prev_button.configure(state="normal" if self.index > 0 else "disabled")
        self.next_button.configure(state="normal" if self.index + 1 < len(self.files) else "disabled")
        has_details = (self.batch is not None and self.check_job is None
                       or self.last_report is not None or bool(self.scan_errors))
        self.details_button.configure(state="normal" if has_details else "disabled")

    def start(self) -> None:
        if self.closing or self.sheet or self.batch is not None or self.scan_job is not None or not self.files:
            return
        assert self.source is not None
        output = self.output_folder()
        assert output is not None
        base = self.source if self.source_is_folder else self.source.parent
        files = tuple(self.files)
        target = self.to_format.get()
        self.batch = Batch(files, base, output, target, tuple(self.scan_errors), self.ai_switch.enabled, self.restore)
        self.check_job = self.aux.submit(self.batch.check_outputs)
        self.last_report = None
        self.progress_target = 0
        self.animate()
        self.status_label.configure(style="Card.TLabel")
        self.status.set("Проверка форматов и имён…")
        self.summary.set("")
        self.refresh_details(None)
        self.update_controls()

    def finish_check(self) -> None:
        batch, job = self.batch, self.check_job
        assert batch is not None and job is not None
        self.check_job = None
        try:
            same, duplicates = job.result()
        except Exception as error:
            self.batch = None
            self.status.set(f"Ошибка проверки файлов · {error}")
            self.status_label.configure(style="Warning.TLabel")
            self.update_controls()
            return
        if batch.stop.is_set():
            self.batch = None
            self.status.set("Проверка отменена")
            self.update_controls()
            return
        if not same and not duplicates:
            self.begin_batch(True)
            return

        messages = []
        if same:
            total = len(batch.files)
            title = "Формат уже совпадает"
            if same == total:
                subject = "Фото" if total == 1 else "Все выбранные фото"
                messages.append(f"{subject} уже в формате {batch.format}.")
            else:
                messages.append(f"В формате {batch.format} уже сохранено {same} из {total} фото.")
            if batch.auto:
                messages.append("Мия сохранит улучшенную копию. Оригинал останется без изменений."
                                if total == 1 else "Мия сохранит улучшенные копии всех выбранных фото.")
                action = "Улучшить фото"
            elif same == total:
                self.batch = None
                self.status.set(f"Готово к конвертации · файлов {total}")
                self.update_controls()
                self.show_message(
                    title, messages[0] + "\n\nДля конвертации выберите другой формат. "
                    "Чтобы улучшить фото без смены формата, включите «ИИ».",
                    "Выбрать формат", lambda accepted: self.to_box.open() if accepted else None,
                )
                return
            else:
                messages.append("Эти фото будут пропущены. Конвертировать остальные?")
                action = "Продолжить"
        if duplicates:
            title = "Совпадение форматов и имён" if same else "Совпадение имён"
            examples = [short_path(path.relative_to(batch.output), 86) for path in duplicates[:3]]
            if len(duplicates) > len(examples):
                examples.append(f"… и ещё {len(duplicates) - len(examples)}")
            messages.append(f"В папке «{DEFAULT_FOLDER}» уже есть файлы {batch.format} с такими именами.\n"
                            + "\n".join(examples))
            messages.append("Если имя занято, новая копия получит номер.")
            action = "Создать копии"
        self.show_message(title, "\n\n".join(messages), action, self.begin_batch)

    def begin_batch(self, accepted):
        batch = self.batch
        if not accepted or batch.stop.is_set():
            self.batch = None
            self.status.set("Конвертация отменена")
            self.update_controls()
            return
        # В режиме ИИ обрабатываем по одному кадру для экономии памяти.
        if batch.auto and not self.sheet:
            self.root.update_idletasks()
            MiaProgress(self)
        batch.started = time.monotonic()
        count_workers = 1 if batch.auto else min(WORKERS, len(batch.files))
        self.pool = ThreadPoolExecutor(count_workers, thread_name_prefix="photo-convert")
        batch.workers = [self.pool.submit(batch.run_worker) for _ in range(count_workers)]
        self.update_controls()

    def cancel(self) -> None:
        if self.batch is not None:
            self.batch.stop.set()
            self.status.set("Отмена проверки…" if self.check_job else "Завершаются текущие файлы…")
            self.update_controls()

    def advance_batch(self) -> None:
        if (self.check_job is not None and self.check_job.done()
                and not (self.sheet or self.cover or self.viewer or self.menu)):
            self.finish_check()
        batch = self.batch
        pool = self.pool
        if batch is None or pool is None:
            return
        total = len(batch.files)
        report = batch.report(running=any(not worker.done() for worker in batch.workers))
        if isinstance(self.sheet, MiaProgress):
            self.sheet.refresh(report, batch)
        if report.converted and self.result_folder != report.output:
            self.result_folder = report.output
            self.open_button.configure(state="normal")
        failed = len(report.errors)
        processed = report.processed
        progress_counts = f"Сохранено {report.converted}   ·   Пропущено {report.skipped}   ·   Ошибок {failed}"
        if processed / total != self.progress_target or not report.running:
            self.progress_target = processed / total
            self.animate()
        if self.summary.get() != progress_counts:
            self.summary.set(progress_counts)
        self.refresh_details(report)
        if report.running:
            if not report.stopped:
                action = "Улучшение для печати" if batch.auto else "Конвертация"
                status = f"{action} · {processed} из {total} · {report.speed:.1f} файла/с"
                if status != self.status.get():
                    self.status.set(status)
            return

        pool.shutdown(wait=False)
        self.batch = None
        self.pool = None
        self.last_report = report
        if report.stopped and processed < total:
            self.status.set(f"Остановлено · осталось {total - processed} из {total}")
        else:
            self.status.set(f"Завершено · обработано {processed} из {total}")
        color = "Warning" if report.stopped or failed or self.scan_errors else "Success"
        self.status_label.configure(style=f"{color}.TLabel")
        self.update_controls()

    def poll(self) -> None:
        # Снимаем фон после появления окна, когда Windows уже отрисовала содержимое.
        if (self.welcome_pending and self.root.attributes("-alpha") == 1
                and not (self.sheet or self.viewer or self.cover or self.menu or self.closing or self.batch)):
            self.welcome_pending = False
            if fotogran_updates.take_mia_welcome(APP_VERSION):
                MiaWelcome(self)

        if self.startup_update is not None and not self.startup_update.empty():
            release = self.startup_update.get_nowait()
            self.startup_update = None
            if release is not None:
                ttk.Button(
                    self.footer, text="Доступна новая версия", style="Primary.TButton",
                    command=partial(self.show_updates, release),
                ).grid(row=1, column=1, rowspan=2, padx=(10, 0))

        if self.scan_job is not None and self.scan_job.done():
            job, self.scan_job = self.scan_job, None
            try:
                self.all_files, self.scan_errors = job.result()
            except Exception as error:
                self.scan_errors = [str(error)]
            self.apply_filter()

        if not self.cover and self.preview_job is not None and self.preview_job[1].done():
            path, job, auto = self.preview_job
            self.preview_job = None
            if path == self.preview_path:
                self.preview_loaded = path
                try:
                    pixels, size = job.result()
                except Exception:
                    if auto:
                        self.preview_heading.configure(text="Не удалось улучшить фото")
                    else:
                        self.preview_text = "Не удалось открыть изображение"
                        if pillow_heif is None and EXTENSION_FORMAT.get(path.suffix.lower()) == "HEIC":
                            self.preview_text = "Для открытия HEIC установите pillow-heif"
                        self.draw_preview()
                else:
                    if auto:
                        self.ai_preview = pixels
                        self.show_ai = True
                    else:
                        self.original_preview = pixels
                    self.original_size = size
                    self.refresh_ai_preview(reveal=not auto)
        # Win32 вызывает обработчик команд изнутри Tk. Обращаться к Tk
        # безопасно только после возврата в основной цикл событий.
        if self.minimize_requested and not self.closing:
            self.minimize()
        viewer = self.viewer
        if viewer and not viewer._transition and not viewer.closing:
            if viewer.job and viewer.job.done():
                viewer.sharpen()
            if viewer.detail and viewer.detail.done():
                detail, viewer.detail = viewer.detail, None
                viewer.show_tiles(detail.result())
        self.advance_batch()
        if isinstance(self.sheet, (MiaProgress, RecoverySheet)):
            self.sheet.tick()
        if self.closing and self.batch is None:
            self.fade_out()
            return
        self.poll_id = self.root.after(32, self.poll)

    def create_dialog(self, title: str) -> tk.Toplevel:
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title(title)
        dialog.transient(self.root)
        dialog.iconphoto(False, *self.window_icons)
        dialog.configure(background=self.palette["card"])
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        set_caption_colors(dialog, self.palette, self.dark)
        return dialog

    def show_message(self, title, text, action="ОК", on_decision=None):
        dialog = Sheet(self, title)
        dialog.on_decision = on_decision
        panel = ttk.Frame(dialog, style="Card.TFrame", padding=(16, 10, 16, 12))
        panel.pack()
        panel.columnconfigure(0, weight=1)
        # Длинный путь не должен вытеснить кнопку за границу окна.
        if on_decision is None:
            if len(text) > 320:
                text = text[:160] + "…" + text[-159:]
            panel.columnconfigure(0, minsize=250)
        ttk.Label(panel, text=text, style="Card.TLabel", wraplength=430,
                  justify="left").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 20))
        accept = ttk.Button(panel, text=action, style="Primary.TButton",
                            command=partial(dialog.dismiss, True))
        accept.grid(row=1, column=1)
        if on_decision is not None:
            cancel = ttk.Button(panel, text="Отмена", command=dialog.dismiss)
            cancel.grid(row=1, column=0, sticky="e", padx=(0, 8))
            dialog.present(cancel)
        else:
            accept.configure(width=8)
            accept.bind("<Return>", lambda event: dialog.dismiss())
            dialog.present(accept)

    def updates_sheet(self):
        return Sheet(self, "Обновления Фотограни")

    def show_updates(self, release: fotogran_updates.Release | None = None) -> None:
        if self.install_directory is None or self.sheet or self.cover:
            return
        updates = fotogran_updates.UpdatesDialog(self, self.install_directory, APP_VERSION)
        if release is not None:
            updates.set_selection(release.version, release)

    def show_recovery(self):
        if self.sheet or self.cover or self.batch or self.scan_job or self.closing:
            return

        def proceed(accepted):
            if accepted and not self.closing and not self.sheet:
                RecoverySheet(self)

        self.show_message(
            "Перед восстановлением",
            "Не все фотографии удаётся восстановить. В процессе возможны ошибки, "
            "а на снимке могут остаться полосы или пропуски. Иногда удаётся извлечь только миниатюру.\n\n"
            "Оригинал останется без изменений. Если диск повреждён, работайте с копией на исправном диске.",
            "Продолжить", proceed,
        )

    def show_about(self) -> None:
        if self.sheet or self.cover:
            return
        dialog = Sheet(self, "О программе")
        card = ttk.Frame(dialog, style="Card.TFrame", padding=(22, 18))
        card.pack(fill="both", expand=True)
        card.columnconfigure(1, weight=1)
        ttk.Label(card, image=self.brand_icon, style="Card.TLabel").grid(
            row=0, column=0, rowspan=2, sticky="nw", padx=(0, 12)
        )
        ttk.Label(card, text=APP_NAME, style="Heading.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Label(
            card, text="Пакетная конвертация фотографий", style="Note.TLabel"
        ).grid(row=1, column=1, sticky="w", pady=(1, 0))
        ttk.Separator(card).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 9))
        info = (("Разработчик", APP_AUTHOR), ("При поддержке", APP_SUPPORT), ("Версия", APP_VERSION))
        for row, (label, value) in enumerate(info, start=3):
            ttk.Label(card, text=label, style="Note.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 12))
            ttk.Label(card, text=value, style="Card.TLabel").grid(row=row, column=1, sticky="w")
        if self.install_directory is not None:
            fotogran_updates.UpdatesDialog(self, self.install_directory, APP_VERSION, dialog=dialog)
            return

        close_button = ttk.Button(card, text="Закрыть", command=dialog.dismiss)
        close_button.grid(row=6, column=1, sticky="e", pady=(13, 0))
        dialog.present(close_button)

    def show_details(self) -> None:
        if self.sheet or self.cover:
            return
        self.details = ProcessingDetails(self)
        report = self.last_report
        if self.batch is not None and self.check_job is None:
            report = self.batch.report(running=True)
        self.refresh_details(report)

    def refresh_details(self, report: BatchReport | None) -> None:
        if self.details is not None and self.details.dialog.winfo_exists():
            self.details.refresh(report, self.scan_errors)

    def close(self) -> None:
        if self.closing:
            return
        if self.viewer:
            self.viewer.dismiss()
            return
        if self.sheet:
            self.sheet.dismiss()
            return
        if self.batch is not None:
            def finish(accepted):
                if accepted:
                    self.closing = True
                    self.cancel()

            self.show_message(
                "Закрыть конвертер?", "Завершить текущие файлы и закрыть приложение?",
                "Закрыть", finish,
            )
        else:
            self.root.after_cancel(self.poll_id)
            self.fade_out()

    def destroy(self) -> None:
        self.ai_switch.stop_burst()
        self.scan_stop.set()
        self.aux.shutdown(wait=False, cancel_futures=True)
        self.root.after_cancel(self.poll_id)
        for widget in (self.root, self.cover, self.menu, self.viewer, self.ai_switch):
            if getattr(widget, "_transition", None):
                widget.after_cancel(widget._transition)
        if self.motion_id is not None:
            self.root.after_cancel(self.motion_id)
        if self.draw_id is not None:
            self.root.after_cancel(self.draw_id)
        self.root.destroy()


def short_path(path: Path, limit: int = 63) -> str:
    value = str(path)
    if len(value) <= limit:
        return value
    return value[:21] + "…" + value[-(limit - 22):]


def main() -> None:
    register_windows_app_id()
    if fotogran_updates is not None:
        fotogran_updates.register_running_installation()
    root = tk.Tk(className="Fotogran")
    root.withdraw()
    app = ConverterApp(root)
    app.show()
    root.mainloop()


if __name__ == "__main__":
    main()

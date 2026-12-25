"""Фотогрань — конвертер фотографий. Запуск: python photo_converter.py."""

from __future__ import annotations

import errno
import io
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
from tkinter import filedialog, font, messagebox, simpledialog, ttk

from PIL import Image, ImageCms, ImageDraw, ImageMath, ImageOps, ImageTk, features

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
APP_VERSION = "2.0.4"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
FORMATS = {
    "HEIC": ("HEIF", (".heic", ".heif"), {"quality": 90}),
    "JPEG": ("JPEG", (".jpg", ".jpeg", ".jpe"), {"quality": 92, "optimize": True}),
    "PNG": ("PNG", (".png",), {}),
    "WebP": ("WEBP", (".webp",), {"quality": 90, "method": 4}),
    "BMP": ("BMP", (".bmp",), {}),
}
EXTENSION_FORMAT = {
    suffix: name for name, (_, suffixes, _) in FORMATS.items() for suffix in suffixes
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
    "bg": "#141925", "card": "#1e2534", "edge": "#343e53", "text": "#f0f3f9",
    "muted": "#aebbd0", "button": "#2a3346", "hover": "#37435b",
    "preview": "#101520", "accent": "#6857e3", "accent_hover": "#5949cc",
    "success": "#8fdaad", "warning": "#ffb397",
}
LIGHT = {
    "bg": "#f1f3f8", "card": "#ffffff", "edge": "#cbd2e0", "text": "#192335",
    "muted": "#4c5d75", "button": "#edf0f7", "hover": "#dfe5f1",
    "preview": "#e9edf5", "accent": "#5342c7", "accent_hover": "#4333ac",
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
    path: Path, bounds: tuple[int, int] = (1400, 1000)
) -> tuple[Image.Image, tuple[int, int]]:
    with Image.open(path) as original:
        orientation = original.getexif().get(274)
        width, height = original.size
        size = (height, width) if orientation in (5, 6, 7, 8) else (width, height)
        # JPEG может уменьшить изображение ещё на этапе декодирования.
        original.draft(original.mode, bounds)
        ImageOps.exif_transpose(original, in_place=True)
        original.thumbnail(bounds, RESAMPLE)
        pixels, _ = prepare_pixels(original, keep_alpha=True)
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


def convert_image(source: Path, relative: Path, output: Path, target: str) -> Path | None:
    encoder, extensions, defaults = FORMATS[target]
    with Image.open(source) as image:
        if image.format == encoder and source.suffix.lower() in extensions:
            image.load()
            return None

        ImageOps.exif_transpose(image, in_place=True)
        name = conversion_destination(source, relative, output, extensions[0])
        directory = name.parent
        pixels, icc = prepare_pixels(image, keep_alpha=target in {"PNG", "WebP", "HEIC"})
        options = defaults.copy()
        if target != "BMP":
            if icc:
                options["icc_profile"] = icc
            if image.info.get("exif"):
                options["exif"] = image.info["exif"]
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
    draw.rounded_rectangle((4, 4, 251, 239), radius=54, fill="#6857e3")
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
        if self.preview_job is not None and self.preview_job[1].done():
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
    started: float = field(default_factory=time.monotonic)
    workers: list[Future] = field(default_factory=list)
    stop: Event = field(default_factory=Event)
    lock: Lock = field(default_factory=Lock)
    errors: list[str] = field(default_factory=list)
    next_index: int = 0
    converted: int = 0
    skipped: int = 0

    def run_worker(self) -> None:
        """Берёт следующий файл сразу после записи, независимо от таймера Tk."""
        while True:
            with self.lock:
                if self.stop.is_set() or self.next_index >= len(self.files):
                    return
                path = self.files[self.next_index]
                self.next_index += 1
            try:
                result = convert_image(path, path.relative_to(self.base), self.output, self.format)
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


class ProcessingDetails:
    def __init__(self, app: ConverterApp) -> None:
        self.dialog = app.create_dialog("Подробности обработки")
        self.dialog.geometry("670x432")
        self.dialog.minsize(480, 340)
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
            self.dialog, wrap="word", padx=12, pady=10, borderwidth=0,
            highlightthickness=0, font=app.canvas_font, state="disabled",
        )
        scroll = ttk.Scrollbar(self.dialog, command=self.notes.yview)
        self.notes.configure(yscrollcommand=scroll.set)
        self.notes.grid(row=1, column=0, sticky="nsew", padx=(14, 0), pady=(0, 8))
        scroll.grid(row=1, column=1, sticky="ns", padx=(0, 14), pady=(0, 8))
        ttk.Button(self.dialog, text="Закрыть", command=self.dialog.destroy).grid(
            row=2, column=0, columnspan=2, sticky="e", padx=14, pady=(0, 12)
        )
        self.apply_palette(app.palette)

    def on_destroy(self, event: tk.Event) -> None:
        if event.widget is self.dialog:
            del self.state, self.metrics, self.output

    def apply_palette(self, palette: dict[str, str]) -> None:
        self.dialog.configure(background=palette["card"])
        self.notes.configure(
            background=palette["preview"], foreground=palette["text"],
            selectbackground=palette["accent"], selectforeground="#ffffff",
        )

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
            self.output.set(f"Папка сохранения · {report.output}")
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


class ConverterApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title(APP_NAME)
        root.geometry("1000x660")
        root.minsize(760, 610)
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
        self.startup_update: SimpleQueue[fotogran_updates.Release | None] | None = None
        self.scan_stop = Event()
        self.scan_job: Future | None = None
        self.preview_job: tuple[Path, Future] | None = None
        self.preview_path: Path | None = None
        self.preview_loaded: Path | None = None
        self.preview_data: Image.Image | None = None
        self.preview_photo: ImageTk.PhotoImage | None = None
        self.draw_id: str | None = None
        self.preview_text = ""
        self.batch: Batch | None = None
        self.check_job: Future | None = None
        self.pool: ThreadPoolExecutor | None = None
        self.closing = False

        self.from_format = tk.StringVar(value=AUTO)
        self.to_format = tk.StringVar(value="JPEG")
        self.source_text = tk.StringVar(value="Файл или папка не выбраны")
        self.output_text = tk.StringVar(value="Папка «Конвертация» рядом с исходниками")
        self.status = tk.StringVar(value="Выберите фотографии для конвертации")
        self.summary = tk.StringVar()
        self.preview_position = tk.StringVar(value="0 из 0")
        self.photo_name = tk.StringVar(value="Нет фотографий")
        self.photo_size = tk.StringVar()

        self.build_ui()
        self.apply_theme()
        if sys.platform == "win32":
            root.bind("<Map>", self.on_window_map, add="+")
        self.update_preview()
        self.update_controls()
        root.update_idletasks()
        root.minsize(760, max(610, self.header.winfo_reqheight() + self.main.winfo_reqheight() + 22))
        self.poll_id = root.after(65, self.poll)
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
        ttk.Button(header, text="О программе", command=self.show_about).grid(
            row=0, column=2, sticky="e", padx=(0, 8)
        )
        self.theme_button = ttk.Button(header, command=self.toggle_theme)
        self.theme_button.grid(row=0, column=3, sticky="e")

        main = ttk.Frame(root, padding=(26, 0, 26, 18))
        self.main = main
        main.grid(row=1, column=0, sticky="nsew")
        main.columnconfigure(1, weight=1)
        main.rowconfigure(0, weight=1)

        controls = ttk.Frame(main, style="Card.TFrame", padding=(17, 15))
        controls.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        controls.columnconfigure(0, weight=1, minsize=254)
        ttk.Label(controls, text="Источник", style="Heading.TLabel").grid(sticky="w")
        buttons = ttk.Frame(controls, style="Card.TFrame")
        buttons.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        buttons.columnconfigure((0, 1), weight=1, uniform="source")
        self.file_button = ttk.Button(buttons, text="Выбрать файл", command=self.pick_file)
        self.file_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.folder_button = ttk.Button(buttons, text="Выбрать папку", command=self.pick_folder)
        self.folder_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        ttk.Label(
            controls, textvariable=self.source_text, style="Note.TLabel",
            width=1, wraplength=250, justify="left",
        ).grid(row=2, column=0, sticky="ew", pady=(7, 10))
        ttk.Separator(controls).grid(row=3, column=0, sticky="ew")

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
        self.from_box = ttk.Combobox(
            formats, textvariable=self.from_format, values=(AUTO, *FORMATS),
            width=7, state="readonly", font=(family, 10),
        )
        self.from_box.grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=(4, 0))
        self.from_box.bind("<<ComboboxSelected>>", self.apply_filter)
        self.to_box = ttk.Combobox(
            formats, textvariable=self.to_format, values=SAVE_FORMATS,
            width=7, state="readonly", font=(family, 10),
        )
        self.to_box.grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=(4, 0))
        ttk.Separator(controls).grid(row=6, column=0, sticky="ew")

        ttk.Label(controls, text="Сохранение", style="Heading.TLabel").grid(
            row=7, column=0, sticky="w", pady=(10, 0)
        )
        out_actions = ttk.Frame(controls, style="Card.TFrame")
        out_actions.grid(row=8, column=0, sticky="ew", pady=(7, 0))
        out_actions.columnconfigure(0, weight=1)
        self.out_button = ttk.Button(out_actions, text="Выбрать место", command=self.pick_output)
        self.out_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.default_button = ttk.Button(out_actions, text="По умолчанию", command=self.reset_output)
        self.default_button.grid(row=0, column=1, sticky="e")
        ttk.Label(
            controls, textvariable=self.output_text, style="Note.TLabel",
            width=1, wraplength=250, justify="left",
        ).grid(row=9, column=0, sticky="ew", pady=(7, 0))
        self.open_button = ttk.Button(
            controls, text="Открыть папку", command=self.open_results, state="disabled"
        )
        self.open_button.grid(row=10, column=0, sticky="ew", pady=(8, 0))
        controls.rowconfigure(11, weight=1, minsize=12)

        run_actions = ttk.Frame(controls, style="Card.TFrame")
        run_actions.grid(row=12, column=0, sticky="ew")
        run_actions.columnconfigure(0, weight=1)
        self.start_button = ttk.Button(
            run_actions, text="Конвертировать", command=self.start, style="Primary.TButton"
        )
        self.start_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.cancel_button = ttk.Button(run_actions, text="Остановить", command=self.cancel)
        self.cancel_button.grid(row=0, column=1, sticky="ns")

        preview = ttk.Frame(main, style="Card.TFrame", padding=16)
        preview.grid(row=0, column=1, sticky="nsew")
        preview.columnconfigure(0, weight=1)
        preview.rowconfigure(1, weight=1)
        ttk.Label(preview, text="Предпросмотр", style="Heading.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 11)
        )
        self.canvas = tk.Canvas(preview, highlightthickness=0, width=1, height=1)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", self.schedule_draw)
        self.canvas_font = (family, 11)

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

        footer = ttk.Frame(main, style="Card.TFrame", padding=(16, 9))
        self.footer = footer
        footer.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        footer.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(footer, mode="determinate", maximum=1)
        self.progress.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.status_label = ttk.Label(footer, textvariable=self.status, style="Card.TLabel")
        self.status_label.grid(row=1, column=0, sticky="w")
        ttk.Label(footer, textvariable=self.summary, style="Note.TLabel").grid(
            row=2, column=0, sticky="w"
        )
        self.details_button = ttk.Button(footer, text="Подробнее", command=self.show_details)
        self.details_button.grid(row=1, column=2, rowspan=2, padx=(10, 0))

    def toggle_theme(self) -> None:
        self.dark = not self.dark
        self.apply_theme()

    def show(self) -> None:
        if sys.platform != "win32" or self.refresh_caption():
            self.root.deiconify()
            return
        # Запасной путь для сборок Tk, создающих рамку только после отображения.
        self.root.attributes("-alpha", 0.0)
        try:
            self.root.deiconify()
            self.root.update_idletasks()
            self.refresh_caption()
        finally:
            self.root.attributes("-alpha", 1.0)

    def on_window_map(self, event: tk.Event) -> None:
        if event.widget is self.root:
            self.refresh_caption()

    def refresh_caption(self) -> bool:
        return set_caption_colors(self.root, self.palette, self.dark)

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
        style.configure("Heading.TLabel", background=p["card"], font=(family, 12, "bold"))
        style.configure("Note.TLabel", background=p["card"], foreground=p["muted"])
        style.configure("Success.TLabel", background=p["card"], foreground=p["success"])
        style.configure("Warning.TLabel", background=p["card"], foreground=p["warning"])
        style.configure("TSeparator", background=p["edge"])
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
            lightcolor=p["button"], darkcolor=p["button"], focuscolor=p["muted"], padding=(9, 5),
            font=(family, 10),
        )
        style.map(
            "TButton",
            background=[("disabled", p["card"]), ("active", p["hover"])],
            foreground=[("disabled", p["muted"])],
        )
        style.configure(
            "Primary.TButton", background=p["accent"], foreground="#ffffff", padding=(10, 8),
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
            lightcolor=p["button"], darkcolor=p["button"], padding=5, arrowsize=14,
        )
        style.map(
            "TCombobox", fieldbackground=[("readonly", p["button"]), ("disabled", p["card"])],
            foreground=[("disabled", p["muted"])],
            selectbackground=[("readonly", p["button"])], selectforeground=[("readonly", p["text"])],
        )
        for box in (self.from_box, self.to_box):
            try:
                popdown = box.tk.call("ttk::combobox::PopdownWindow", str(box))
                box.tk.call(
                    popdown + ".f.l", "configure", "-background", p["card"], "-foreground", p["text"],
                    "-selectbackground", p["accent"], "-selectforeground", "#ffffff", "-font", (family, 10),
                )
            except tk.TclError:
                # В некоторых сборках Tk список форматов рисует сама ОС.
                pass
        style.configure(
            "Horizontal.TProgressbar", background=p["accent"], troughcolor=p["button"],
            bordercolor=p["button"], lightcolor=p["accent"], darkcolor=p["accent"], thickness=7,
        )
        self.canvas.configure(background=p["preview"])
        self.theme_button.configure(text="Светлая тема" if self.dark else "Тёмная тема")
        if self.details is not None and self.details.dialog.winfo_exists():
            self.details.apply_palette(p)
        self.refresh_caption()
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
                messagebox.showerror("Выбор папки", str(error), parent=self.root)
                return
        else:
            selected = FolderPicker(self, "Выберите папку с фотографиями", initial).show()
        if selected:
            self.choose_source(selected, is_folder=True)

    def source_directory(self) -> Path:
        if self.source is None:
            return Path.home()
        return self.source if self.source_is_folder else self.source.parent

    def choose_source(self, source: Path, is_folder: bool) -> None:
        self.source = source
        self.source_is_folder = is_folder
        self.source_text.set(short_path(source))
        self.from_format.set(AUTO if is_folder else EXTENSION_FORMAT.get(source.suffix.lower(), AUTO))
        self.update_output()

    def pick_output(self) -> None:
        output = self.output_folder()
        initial = output if output is not None and output.is_dir() else self.source_directory()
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
        if self.explicit_output is not None:
            return self.explicit_output
        if self.source is None:
            return None
        base = self.source if self.source_is_folder else self.source.parent
        return base / DEFAULT_FOLDER

    def open_results(self) -> None:
        if self.result_folder is None:
            return
        try:
            open_folder(self.result_folder)
        except OSError as error:
            messagebox.showerror("Не удалось открыть папку", str(error), parent=self.root)

    def update_output(self) -> None:
        self.result_folder = None
        self.open_button.configure(state="disabled")
        output = self.output_folder()
        self.output_text.set(short_path(output) if output else "Папка «Конвертация» рядом с исходниками")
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
        self.progress.configure(value=0, maximum=max(1, len(self.files)))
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

    def update_preview(self) -> None:
        self.preview_data = None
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
            self.preview_text = "Выберите файл или папку"
        self.draw_preview()

    def move_preview(self, step: int) -> None:
        next_index = self.index + step
        if 0 <= next_index < len(self.files):
            self.index = next_index
            self.update_preview()
            self.update_controls()

    def schedule_draw(self, _event: tk.Event | None = None) -> None:
        if self.draw_id is not None:
            self.root.after_cancel(self.draw_id)
        self.draw_id = self.root.after(70, self.draw_preview)

    def draw_preview(self) -> None:
        if self.draw_id is not None:
            self.root.after_cancel(self.draw_id)
            self.draw_id = None
        self.canvas.delete("all")
        self.preview_photo = None
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if self.preview_data is None:
            self.canvas.create_text(
                width / 2, height / 2, text=self.preview_text, fill=self.palette["muted"],
                font=self.canvas_font, width=max(1, width - 28), justify="center",
            )
        else:
            picture = self.preview_data.copy()
            picture.thumbnail((max(1, width - 24), max(1, height - 24)), RESAMPLE)
            self.preview_photo = ImageTk.PhotoImage(picture, master=self.root)
            self.canvas.create_image(width / 2, height / 2, image=self.preview_photo)

    def update_controls(self) -> None:
        busy = self.scan_job is not None or self.batch is not None
        for button in (self.file_button, self.folder_button, self.out_button):
            button.configure(state="disabled" if busy else "normal")
        self.default_button.configure(state="normal" if not busy and self.explicit_output else "disabled")
        for box in (self.from_box, self.to_box):
            box.configure(state="disabled" if busy else "readonly")
        self.start_button.configure(state="normal" if self.files and not busy else "disabled")
        can_cancel = self.batch is not None and not self.batch.stop.is_set()
        self.cancel_button.configure(state="normal" if can_cancel else "disabled")
        self.prev_button.configure(state="normal" if self.index > 0 else "disabled")
        self.next_button.configure(state="normal" if self.index + 1 < len(self.files) else "disabled")
        has_details = (self.batch is not None and self.check_job is None
                       or self.last_report is not None or bool(self.scan_errors))
        self.details_button.configure(state="normal" if has_details else "disabled")

    def start(self) -> None:
        if self.batch is not None or self.scan_job is not None or not self.files:
            return
        assert self.source is not None
        output = self.output_folder()
        assert output is not None
        base = self.source if self.source_is_folder else self.source.parent
        files = tuple(self.files)
        target = self.to_format.get()
        self.batch = Batch(files, base, output, target, tuple(self.scan_errors))
        self.check_job = self.aux.submit(
            existing_outputs, files, base, output, FORMATS[target][1], self.batch.stop
        )
        self.last_report = None
        self.progress.configure(value=0, maximum=len(files))
        self.status_label.configure(style="Card.TLabel")
        self.status.set("Проверка совпадений имён…")
        self.summary.set("")
        self.refresh_details(None)
        self.update_controls()

    def finish_check(self) -> None:
        batch, job = self.batch, self.check_job
        assert batch is not None and job is not None
        self.check_job = None
        try:
            duplicates = job.result()
        except Exception as error:
            self.batch = None
            self.status.set(f"Ошибка проверки имён · {error}")
            self.status_label.configure(style="Warning.TLabel")
            self.update_controls()
            return
        if batch.stop.is_set():
            self.batch = None
            self.status.set("Проверка отменена")
            self.update_controls()
            return
        if duplicates:
            examples = [str(path.relative_to(batch.output)) for path in duplicates[:3]]
            if len(duplicates) > len(examples):
                examples.append(f"… и ещё {len(duplicates) - len(examples)}")
            if not messagebox.askokcancel(
                "Дублирование фотографий",
                f"В папке сохранения уже есть файлы с теми же именами и форматом {batch.format}.\n\n"
                + "\n".join(examples)
                + "\n\nПродолжить конвертацию? При совпадении полного имени новая копия получит номер.",
                icon=messagebox.WARNING, default=messagebox.CANCEL, parent=self.root,
            ):
                self.batch = None
                self.status.set("Конвертация отменена")
                self.update_controls()
                return

        batch.started = time.monotonic()
        count_workers = min(WORKERS, len(batch.files))
        self.pool = ThreadPoolExecutor(count_workers, thread_name_prefix="photo-convert")
        batch.workers = [self.pool.submit(batch.run_worker) for _ in range(count_workers)]
        self.update_controls()

    def cancel(self) -> None:
        if self.batch is not None:
            self.batch.stop.set()
            self.status.set("Отмена проверки…" if self.check_job else "Завершаются текущие файлы…")
            self.update_controls()

    def advance_batch(self) -> None:
        if self.check_job is not None and self.check_job.done():
            self.finish_check()
        batch = self.batch
        pool = self.pool
        if batch is None or pool is None:
            return
        total = len(batch.files)
        report = batch.report(running=any(not worker.done() for worker in batch.workers))
        if report.converted and self.result_folder != report.output:
            self.result_folder = report.output
            self.open_button.configure(state="normal")
        failed = len(report.errors)
        processed = report.processed
        progress_counts = f"Сохранено {report.converted}   ·   Пропущено {report.skipped}   ·   Ошибок {failed}"
        self.progress.configure(value=processed)
        self.summary.set(progress_counts)
        self.refresh_details(report)
        if report.running:
            if not report.stopped:
                self.status.set(f"Конвертация · {processed} из {total} · {report.speed:.1f} файла/с")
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

        if self.preview_job is not None and self.preview_job[1].done():
            path, job = self.preview_job
            self.preview_job = None
            if path == self.preview_path:
                self.preview_loaded = path
                try:
                    self.preview_data, size = job.result()
                except Exception:
                    self.preview_text = "Не удалось открыть изображение"
                    if pillow_heif is None and EXTENSION_FORMAT.get(path.suffix.lower()) == "HEIC":
                        self.preview_text = "Для открытия HEIC установите pillow-heif"
                else:
                    self.photo_size.set(f"{path.suffix} · {size[0]} × {size[1]} пикс.")
                self.draw_preview()
        path = self.preview_path
        if self.preview_job is None and path is not None and path != self.preview_loaded:
            self.preview_job = path, self.aux.submit(preview_image, path)

        self.advance_batch()
        if self.closing and self.batch is None:
            self.destroy()
            return
        self.poll_id = self.root.after(65, self.poll)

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

    def show_updates(self, release: fotogran_updates.Release | None = None) -> None:
        if self.install_directory is None:
            return
        updates = fotogran_updates.UpdatesDialog(self, self.install_directory, APP_VERSION)
        if release is not None:
            updates.set_selection(release.version, release)

    def show_about(self) -> None:
        dialog = self.create_dialog(f"О программе «{APP_NAME}»")
        dialog.resizable(False, False)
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

        close_button = ttk.Button(card, text="Закрыть", command=dialog.destroy)
        close_button.grid(row=6, column=1, sticky="e", pady=(13, 0))
        dialog.deiconify()
        dialog.grab_set()
        close_button.focus_set()

    def show_details(self) -> None:
        if self.details is None or not self.details.dialog.winfo_exists():
            self.details = ProcessingDetails(self)
        report = self.last_report
        if self.batch is not None and self.check_job is None:
            report = self.batch.report(running=True)
        self.refresh_details(report)
        self.details.dialog.deiconify()
        self.details.dialog.lift()

    def refresh_details(self, report: BatchReport | None) -> None:
        if self.details is not None and self.details.dialog.winfo_exists():
            self.details.refresh(report, self.scan_errors)

    def close(self) -> None:
        if self.closing:
            return
        if self.batch is not None:
            if messagebox.askyesno(
                "Закрыть конвертер?", "Завершить текущие файлы и закрыть приложение?",
                parent=self.root,
            ):
                self.closing = True
                self.cancel()
        else:
            self.destroy()

    def destroy(self) -> None:
        self.scan_stop.set()
        self.aux.shutdown(wait=False, cancel_futures=True)
        self.root.after_cancel(self.poll_id)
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

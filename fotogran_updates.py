"""Проверка выпусков и обновление установленной Фотограни."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from queue import SimpleQueue
from threading import Event
from tkinter import filedialog, ttk
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


PRODUCT = "Fotogran.PhotoConverter"
COMPANY = "13uuu"
DEFAULT_UPDATE_CHANNEL = "https://github.com/13uuu/Fotogran/releases/latest/download/updates.json"
SETUP_DESCRIPTION = "Установщик Фотограни"
REGISTRY_KEY = r"Software\13uuu\Fotogran"
APP_MUTEX = "Fotogran.PhotoConverter.Running"
MAX_MANIFEST_SIZE = 64 * 1024
MAX_INSTALLER_SIZE = 256 * 1024 * 1024
TIMEOUT = 12


def version_parts(version: str) -> tuple[int, ...]:
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", version):
        raise ValueError("Неверный номер версии выпуска")
    result = tuple(int(part) for part in version.split("."))
    if max(result) > 65535:
        raise ValueError("Неверный номер версии выпуска")
    return result


def https_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Укажите HTTPS-адрес файла выпуска")
    return url


class HTTPSRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, https_url(newurl))


@dataclass(frozen=True)
class Release:
    version: str
    installer: str
    size: int
    sha256: str


def check_release(url: str) -> Release:
    opener = build_opener(HTTPSRedirects())
    request = Request(https_url(url), headers={"Cache-Control": "no-cache"})
    with opener.open(request, timeout=TIMEOUT) as response:
        payload = response.read(MAX_MANIFEST_SIZE + 1)
        if len(payload) > MAX_MANIFEST_SIZE:
            raise ValueError("Файл выпуска слишком большой")
        if not payload:
            raise ValueError("Файл выпуска пуст")
        try:
            data = json.loads(payload)
        except (ValueError, UnicodeError) as error:
            raise ValueError("По этому адресу нет файла выпуска Фотограни в формате JSON") from error
        final_url = response.geturl()
    if not isinstance(data, dict) or data.get("product") != PRODUCT:
        raise ValueError("Канал не предназначен для Фотограни")
    version = data.get("version")
    version_parts(version)
    installer = data.get("installer")
    size = data.get("size")
    digest = data.get("sha256")
    if (
        not isinstance(installer, str) or not installer
        or type(size) is not int or not 1 <= size <= MAX_INSTALLER_SIZE
        or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
    ):
        raise ValueError("В выпуске не указан корректный установщик")
    return Release(version, https_url(urljoin(final_url, installer)), size, digest.lower())


def setup_version(path: Path) -> str:
    import ctypes
    from ctypes import wintypes

    api = ctypes.windll.version
    get_size = api.GetFileVersionInfoSizeW
    get_size.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    get_size.restype = wintypes.DWORD
    read = api.GetFileVersionInfoW
    read.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    read.restype = wintypes.BOOL
    query = api.VerQueryValueW
    query.argtypes = [
        ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.UINT),
    ]
    query.restype = wintypes.BOOL

    length = get_size(str(path), None)
    if not length:
        raise ValueError("Выберите установщик Фотограни (.exe)")
    block = ctypes.create_string_buffer(length)
    if not read(str(path), 0, length, block):
        raise ValueError("Не удалось прочитать свойства установщика")

    def field(name: str) -> tuple[int | None, int]:
        pointer = ctypes.c_void_p()
        size = wintypes.UINT()
        query(block, name, ctypes.byref(pointer), ctypes.byref(size))
        return pointer.value, size.value

    base, size = field(r"\VarFileInfo\Translation")
    if not base:
        raise ValueError("В установщике отсутствуют сведения о продукте")
    translations = (wintypes.WORD * (size // 2)).from_address(base)
    for index in range(0, len(translations) - 1, 2):
        language, codepage = translations[index:index + 2]
        prefix = f"\\StringFileInfo\\{language:04x}{codepage:04x}\\"
        vendor, _ = field(prefix + "CompanyName")
        description, _ = field(prefix + "FileDescription")
        if (
            vendor and ctypes.wstring_at(vendor) == COMPANY
            and description and ctypes.wstring_at(description) == SETUP_DESCRIPTION
        ):
            value, _ = field(prefix + "ProductVersion")
            if value:
                version = ctypes.wstring_at(value)
                version_parts(version)
                return version
    raise ValueError("Выберите установщик Фотограни (.exe)")


def installed_directory() -> Path | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY) as key:
            value, _ = winreg.QueryValueEx(key, "InstallDir")
        directory = Path(value)
        if (directory / "Fotogran.exe").samefile(sys.executable):
            return directory
    except (OSError, TypeError):
        pass
    return None


def take_mia_welcome(version: str) -> bool:
    """Показываем приветствие один раз после установки версии с Мией."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, access) as key:
            if winreg.QueryValueEx(key, "MiaWelcome")[0] != version:
                return False
            winreg.DeleteValue(key, "MiaWelcome")
            return True
    except OSError:
        return False


def register_running_installation() -> None:
    if installed_directory() is None:
        return
    import ctypes
    from ctypes import wintypes

    create_mutex = ctypes.windll.kernel32.CreateMutexW
    create_mutex.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    create_mutex.restype = wintypes.HANDLE
    # Windows освобождает дескриптор, когда установленное приложение закрывается.
    create_mutex(None, False, APP_MUTEX)


def settings_dir() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "Fotogran"


def latest_release() -> Release:
    try:
        return check_release(DEFAULT_UPDATE_CHANNEL)
    except HTTPError as error:
        if error.code == 404:
            raise ValueError("Файл обновления на GitHub не найден") from error
        raise ValueError(f"Сервер обновлений вернул ошибку HTTP {error.code}") from error
    except (OSError, HTTPException) as error:
        raise ValueError("Не удалось связаться с сервером обновлений") from error


def newer_startup_release(current_version: str) -> Release | None:
    try:
        release = latest_release()
        if version_parts(release.version) > version_parts(current_version.removesuffix("Beta")):
            return release
    except ValueError:
        pass
    return None


def download_setup(
    release: Release, stop: Event, on_progress: Callable[[int], None] | None = None
) -> Path:
    folder = settings_dir() / "updates"
    folder.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=folder, prefix="Fotogran-Setup-", suffix=".exe", delete=False) as handle:
        temporary = Path(handle.name)
    digest = hashlib.sha256()
    written = 0
    complete = False
    try:
        opener = build_opener(HTTPSRedirects())
        with opener.open(release.installer, timeout=TIMEOUT) as response, temporary.open("wb") as file:
            while not stop.is_set():
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > release.size:
                    raise ValueError("Размер установщика не совпадает с файлом выпуска")
                digest.update(chunk)
                file.write(chunk)
                if on_progress is not None:
                    on_progress(written)
        if stop.is_set():
            raise InterruptedError("Загрузка отменена")
        if written != release.size or digest.hexdigest() != release.sha256:
            raise ValueError("Установщик не прошёл проверку целостности")
        if version_parts(setup_version(temporary)) != version_parts(release.version):
            raise ValueError("Версия установщика не совпадает с файлом выпуска")
        complete = True
        return temporary
    finally:
        if not complete:
            temporary.unlink(missing_ok=True)


def start_background_install(setup: Path, application: Path) -> None:
    helper = Path(__file__).with_name("FotogranUpdate.exe")
    folder = settings_dir() / "updates"
    folder.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=folder, prefix="FotogranUpdate-", suffix=".exe", delete=False) as handle:
        runner = Path(handle.name)
    # Копия запускается вне папки программы, чтобы установка могла заменить её файлы.
    try:
        shutil.copyfile(helper, runner)
        subprocess.Popen([str(runner), str(setup), str(application), str(os.getpid())], cwd=folder)
    except OSError:
        runner.unlink(missing_ok=True)
        raise


class UpdatesDialog:
    def __init__(
        self, app, directory: Path, version: str, *, dialog: tk.Frame | None = None,
    ) -> None:
        self.app = app
        self.directory = directory
        self.version = version
        self.current = version_parts(version.removesuffix("Beta"))
        self.selection: Release | Path | None = None
        self.selected_version = ""
        self.future = None
        self.timer = None
        self.stop = Event()
        self.download: tuple[SimpleQueue[int], int] | None = None
        self.dialog = dialog if dialog is not None else app.updates_sheet()
        self.dialog.bind("<Destroy>", self.on_destroy, add="+")

        panel = ttk.Frame(self.dialog, padding=(22, 10 if dialog is not None else 18, 22, 18), style="Card.TFrame")
        panel.pack(fill="both", expand=True)
        for column in (0, 1):
            panel.columnconfigure(column, weight=1)
        if dialog is None:
            ttk.Label(panel, text=f"Установлена версия {version}", style="Heading.TLabel").grid(
                row=0, column=0, columnspan=2, sticky="w", pady=(0, 10)
            )
        self.check_button = ttk.Button(panel, text="Проверить обновления", command=self.check)
        self.check_button.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        self.file_button = ttk.Button(panel, text="Установить из файла…", command=self.choose_file)
        self.file_button.grid(row=1, column=1, sticky="ew", padx=(4, 0))
        self.status = tk.StringVar(self.dialog)
        ttk.Label(
            panel, textvariable=self.status, style="Note.TLabel", wraplength=410, justify="left"
        ).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 6))
        self.progress = ttk.Progressbar(panel, mode="determinate")
        self.install_button = ttk.Button(
            panel, text="Установить обновление", command=self.install, style="Primary.TButton",
            state="disabled",
        )
        self.install_button.grid(row=4, column=0, sticky="ew", padx=(0, 4))
        self.install_button.grid_remove()
        close_button = ttk.Button(panel, text="Закрыть", command=self.close)
        close_button.grid(
            row=4, column=1, sticky="e", padx=(4, 0)
        )
        self.dialog.present(close_button)

    def set_selection(self, version: str, selection: Release | Path) -> None:
        offered = version_parts(version)
        if offered == self.current:
            self.status.set(f"Уже установлена версия {version}")
            return
        if offered < self.current:
            self.status.set(f"Установлена более новая версия {self.version}")
            return
        self.selection = selection
        self.selected_version = version
        self.install_button.grid()
        self.install_button.configure(state="normal")
        self.status.set(f"Доступна версия {version}")

    def check(self) -> None:
        self.clear_selection()
        self.run(
            "Проверяем наличие обновлений…", latest_release,
            lambda release: self.set_selection(release.version, release),
        )

    def choose_file(self) -> None:
        name = filedialog.askopenfilename(
            parent=self.app.root, title="Выберите установщик нового выпуска",
            filetypes=(("Установщик Windows", "*.exe"),),
        )
        if name:
            path = Path(name)
            self.clear_selection()
            self.run(
                "Проверяем свойства установщика…", lambda: setup_version(path),
                lambda version: self.set_selection(version, path),
            )

    def clear_selection(self) -> None:
        self.selection = None
        self.install_button.configure(state="disabled")
        self.install_button.grid_remove()

    def install(self) -> None:
        if self.app.batch is not None or self.app.scan_job is not None:
            self.status.set("Дождитесь завершения обработки перед обновлением")
            return
        selection = self.selection
        if isinstance(selection, Release):
            progress = SimpleQueue()
            self.download = progress, selection.size
            self.progress.configure(maximum=selection.size, value=0)
            stop = self.stop
            self.run(
                "Скачивание обновления · 0%",
                lambda: download_setup(selection, stop, progress.put),
                self.launch,
            )
        elif selection is not None:
            try:
                self.launch(selection)
            except (OSError, ValueError) as error:
                self.status.set(str(error))

    def launch(self, path: Path) -> None:
        version = setup_version(path)
        if version_parts(version) != version_parts(self.selected_version):
            raise ValueError("Версия файла изменилась. Выберите установщик повторно")
        if installed_directory() != self.directory:
            raise ValueError("Не удалось определить папку установленного приложения")
        self.status.set("Установка обновления…")
        self.dialog.update_idletasks()
        start_background_install(path, self.directory / "Fotogran.exe")
        self.close()
        self.app.destroy()

    def run(self, status, worker, on_done) -> None:
        self.status.set(status)
        for widget in (self.check_button, self.file_button, self.install_button):
            widget.configure(state="disabled")
        self.progress.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        if self.download is None:
            self.progress.configure(mode="indeterminate", maximum=100)
            self.progress.start(14)
        self.future = self.app.aux.submit(worker)
        self.poll(on_done)

    def poll(self, on_done) -> None:
        if self.dialog.closing:
            self.stop.set()
            return
        if self.download is not None:
            progress, total = self.download
            written = None
            while not progress.empty():
                written = progress.get_nowait()
            if written is not None:
                self.progress.configure(value=written)
                if written == total:
                    self.status.set("Проверка установщика…")
                else:
                    self.status.set(f"Скачивание обновления · {100 * written // total}%")
        if not self.future.done():
            self.timer = self.dialog.after(80, self.poll, on_done)
            return
        self.timer = None
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self.progress.grid_remove()
        self.download = None
        for widget in (self.check_button, self.file_button):
            widget.configure(state="normal")
        if self.selection is not None:
            self.install_button.configure(state="normal")
        try:
            on_done(self.future.result())
        except (OSError, ValueError, HTTPException) as error:
            self.status.set(str(error))

    def close(self) -> None:
        self.dialog.dismiss()

    def on_destroy(self, event: tk.Event) -> None:
        if event.widget is not self.dialog:
            return
        self.stop.set()
        if self.timer is not None:
            self.dialog.after_cancel(self.timer)
        if self.future is not None:
            self.future.cancel()
        del self.status

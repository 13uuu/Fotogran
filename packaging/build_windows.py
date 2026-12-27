"""Сборка Windows x64 на Windows или под Wine с использованием среды Fotogran 2.0.3."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from photo_converter import APP_ID, APP_VERSION, ICON_SIZES, make_app_icon
from fotogran_updates import version_parts

RELEASES = "https://github.com/13uuu/Fotogran/releases/download"
BASE = (
    f"{RELEASES}/2.0.3/Fotogran-Setup-2.0.3-x64.exe",
    "c9e9a75f669a809d70a27ed433b68e64d8721fe7a5f23d97c65ffc71c3f28ccf",
)
NSIS = (
    "https://github.com/negrutiu/nsis/releases/download/v3.13.7507.353/"
    "nsis-3.13.7507.353-negrutiu-amd64.exe",
    "22da08f172a757c7e3bce05273250d535876487da2d96c4bb0767672a003fd75",
)
RCEDIT = (
    "https://github.com/electron/rcedit/releases/download/v2.0.0/rcedit-x64.exe",
    "3e7801db1a5edbec91b49a24a094aad776cb4515488ea5a4ca2289c400eade2a",
)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(url: str, expected: str) -> Path:
    target = ROOT / "build" / url.rsplit("/", 1)[1]
    if not target.is_file():
        print(f"Загрузка {target.name}", flush=True)
        with urlopen(url, timeout=60) as response, target.open("wb") as stream:
            shutil.copyfileobj(response, stream)
    if sha256(target) != expected:
        raise ValueError(f"SHA-256 не совпадает. Проверьте файл {target}")
    return target


def write_uninstall_list(payload: Path, output: Path) -> None:
    # Не удаляем чужие файлы, даже если пользователь сохранил их рядом с программой.
    with output.open("w", encoding="utf-8-sig") as stream:
        for path in sorted(payload.rglob("*"), reverse=True):
            name = path.relative_to(payload).as_posix().replace("/", "\\").replace("$", "$$")
            command = "RMDir" if path.is_dir() else "Delete"
            print(f'{command} "$INSTDIR\\{name}"', file=stream)


def build(work: Path, sevenzip: str) -> None:
    def windows(*args) -> None:
        prefix = [] if os.name == "nt" else ["wine"]
        subprocess.run([*prefix, *args], cwd=work, check=True)

    for package, folder in [(BASE, "original"), (NSIS, "nsis")]:
        subprocess.run([sevenzip, "x", "-bso0", f"-o{folder}", fetch(*package)], cwd=work, check=True)
    (converter,) = (work / "original").glob("*/runtime/photo_converter.py")
    payload = work / "app"
    # 7-Zip извлекает и старый Uninstall.exe. Его заново создаст WriteUninstaller.
    payload.mkdir()
    runtime = payload / "runtime"
    (converter.parent.parent / "Fotogran.exe").rename(payload / "Fotogran.exe")
    converter.parent.rename(runtime)
    for filename in ["photo_converter.py", "fotogran_updates.py", "print_ai.py"]:
        shutil.copyfile(ROOT / filename, runtime / filename)
    assets = runtime / "assets"
    assets.mkdir()
    shutil.copyfile(ROOT / "assets" / "print.lut", assets / "print.lut")
    for name, size in (("mia.png", (600, 300)), ("welcome.png", (192, 192))):
        with Image.open(ROOT / "assets" / name) as icon:
            icon.thumbnail(size, Image.Resampling.LANCZOS)
            icon.save(assets / name)
    shutil.copyfile(HERE / "start.py", runtime / "start.py")
    for image in ["modern-header.bmp", "modern-wizard.bmp"]:
        shutil.copyfile(work / "original" / "$PLUGINSDIR" / image, work / image)
    make_app_icon().save(work / "app.ico", sizes=[(n, n) for n in ICON_SIZES])
    windows(fetch(*RCEDIT), r"app\Fotogran.exe", "--set-file-version", APP_VERSION,
            "--set-product-version", APP_VERSION)
    write_uninstall_list(payload, work / "remove.nsh")
    shutil.copyfile(HERE / "installer.nsi", work / "installer.nsi")
    size_kb = sum(p.stat().st_size for p in payload.rglob("*") if p.is_file()) // 1024
    windows(work / "nsis" / "makensis.exe", "/V2", "/INPUTCHARSET", "UTF8",
            f"/DVERSION={APP_VERSION}", f"/DSIZE_KB={size_kb}", "installer.nsi")
    name = f"Fotogran-Setup-{APP_VERSION}-x64.exe"
    setup = work / name
    subprocess.run([sevenzip, "t", "-bso0", setup], check=True)
    manifest = {
        "product": APP_ID,
        "version": APP_VERSION,
        "installer": f"{RELEASES}/{APP_VERSION}/{name}",
        "size": setup.stat().st_size,
        "sha256": sha256(setup),
    }
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    setup.replace(dist / name)
    (dist / "updates.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(dist / name, manifest["sha256"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sevenzip", default=shutil.which("7zz") or "7z",
                        help="7-Zip с поддержкой NSIS amd64 (проверено на 26.06)")
    args = parser.parse_args()
    version_parts(APP_VERSION)
    (ROOT / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as directory:
        build(Path(directory), shutil.which(args.sevenzip) or str(Path(args.sevenzip).resolve()))

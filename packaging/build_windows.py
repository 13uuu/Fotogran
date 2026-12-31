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
from zipfile import ZipFile
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from photo_converter import APP_ID, APP_VERSION, ICON_SIZES, make_app_icon
from fotogran_updates import version_parts
from tools.build_sr import build_windows

BASE_VERSION = APP_VERSION.removesuffix("Beta")
UPDATE_FROM = "2.2.7"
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


def fetch(url: str, expected: str, filename=None) -> Path:
    target = ROOT / "build" / (filename or url.rsplit("/", 1)[1])
    if not target.is_file():
        print(f"Загрузка {target.name}", flush=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            part = Path(temp) / target.name
            with urlopen(url, timeout=120) as response, part.open("wb") as stream:
                shutil.copyfileobj(response, stream)
            if sha256(part) != expected:
                raise ValueError(f"Ошибка загрузки {target.name}")
            part.replace(target)
    if sha256(target) != expected:
        raise ValueError(f"SHA-256 не совпадает. Проверьте файл {target}")
    return target


MODELS = {
    "yunet.onnx": (
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
        "face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "gfpgan.onnx": (
        "https://huggingface.co/opiumuseless/gfpgan-v1.4-w16/resolve/main/GFPGANv1.4-w16.onnx",
        "1704d227d3a0ca73618137f55e1a124d3953a68a990ecd0e7e2e039b2823eb11"),
    "general.onnx": (
        "https://huggingface.co/Heliosoph/realesrgan-onnx/resolve/main/realesr-general-x4v3.onnx",
        "09b757accd747d7e423c1d352b3e8f23e77cc5742d04bae958d4eb8082b76fa4"),
}
ORT_HEADER = (
    "https://raw.githubusercontent.com/microsoft/onnxruntime/v1.22.1/include/onnxruntime/core/session/onnxruntime_c_api.h",
    "d683537d0fdc29e977b5520f7f15d87a0ac212ae6d94fa9be8893a52655621ae")
ORT = (
    "https://files.pythonhosted.org/packages/4c/06/9c765e66ad32a7e709ce4cb6b95d7eaa9cb4d92a6e11ea97c20ffecaf765/"
    "onnxruntime-1.22.1-cp313-cp313-win_amd64.whl",
    "70980d729145a36a05f74b573435531f55ef9503bcda81fc6c3d6b9306199982")
CRT = (
    "https://files.pythonhosted.org/packages/c2/6e/7ba5696e9d8c1bcb01352f06e441497c308e84f75aba598400646ab31ca7/"
    "msvc_runtime-14.51.36231-cp313-cp313-win_amd64.whl",
    "f3c3ac4f733a774f6ae209567e533bfde6f72dc1c10977733bfe09ce01e5b624")


def prepare_restoration(runtime: Path, windows: bool):
    assets = runtime / "assets" if windows else runtime
    assets.mkdir(exist_ok=True)
    for name, spec in MODELS.items():
        path = fetch(*spec, name)
        if path != assets / name:
            # Не дублируем крупные модели во временной папке сборки.
            if not (assets / name).exists() and runtime.parent.name == "app":
                try:
                    os.link(path, assets / name)
                    continue
                except OSError:
                    pass
            shutil.copyfile(path, assets / name)
    header = fetch(*ORT_HEADER)
    source = ROOT / "tools/portrait.c"
    if not windows:
        from importlib.util import find_spec
        spec = find_spec("onnxruntime")
        if not spec:
            raise RuntimeError("Установите onnxruntime==1.22.1 для Linux")
        so = Path(spec.origin).parent / "capi/libonnxruntime.so.1.22.1"
        target = runtime / "libonnxruntime.so"
        if not target.exists() or not target.samefile(so):
            shutil.copyfile(so, target)
        subprocess.run(["cc", "-shared", "-fPIC", "-O3", "-I", header.parent,
                        source, "-o", runtime / "portrait.so"], check=True)
        return
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", "x86_64-windows-gnu",
                    "-O3", "-shared", "-s", "-I", header.parent, source, "-o", "portrait.dll"],
                   cwd=runtime, check=True)
    (runtime / "portrait.lib").unlink(missing_ok=True)
    licenses = runtime / "licenses"
    shutil.copytree(HERE / "licenses", licenses, dirs_exist_ok=True)
    with ZipFile(fetch(*ORT)) as archive:
        (runtime / "onnxruntime.dll").write_bytes(archive.read("onnxruntime/capi/onnxruntime.dll"))
        for name in ("LICENSE", "ThirdPartyNotices.txt"):
            (licenses / ("onnxruntime-" + name)).write_bytes(archive.read("onnxruntime/" + name))
    with ZipFile(fetch(*CRT)) as archive:
        for name in ("msvcp140.dll", "msvcp140_1.dll"):
            (runtime / name).write_bytes(archive.read("msvc_runtime-14.51.36231.data/data/" + name))
        (licenses / "msvc.txt").write_bytes(archive.read(
            "msvc_runtime-14.51.36231.dist-info/licenses/LICENSE"))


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
    for filename in ["photo_converter.py", "fotogran_updates.py", "print_ai.py", "portrait.py", "photo_recovery.py"]:
        shutil.copyfile(ROOT / filename, runtime / filename)
    build_windows(runtime)
    assets = runtime / "assets"
    prepare_restoration(runtime, windows=True)
    for name in ("print.sr", "deblur.sr", "jpeg.sr", "recover.sr", "thinking.webp", "welcome.webp", "doctor.webp"):
        shutil.copyfile(ROOT / "assets" / name, assets / name)
    shutil.copyfile(HERE / "start.py", runtime / "start.py")
    for image in ["modern-header.bmp", "modern-wizard.bmp"]:
        shutil.copyfile(work / "original" / "$PLUGINSDIR" / image, work / image)
    make_app_icon().save(work / "app.ico", sizes=[(n, n) for n in ICON_SIZES])
    windows(fetch(*RCEDIT), r"app\Fotogran.exe", "--set-file-version", BASE_VERSION,
            "--set-product-version", BASE_VERSION, "--set-version-string", "ProductVersion", APP_VERSION)
    write_uninstall_list(payload, work / "remove.nsh")
    shutil.copyfile(HERE / "installer.nsi", work / "installer.nsi")
    size_kb = sum(p.stat().st_size for p in payload.rglob("*") if p.is_file()) // 1024
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)

    def installer(kind):
        options = ["/DUPDATE_ONLY", f"/DUPDATE_FROM={UPDATE_FROM}"] if kind == "Update" else []
        windows(work / "nsis" / "makensis.exe", "/V2", "/INPUTCHARSET", "UTF8",
                f"/DVERSION={APP_VERSION}", f"/DBASE_VERSION={BASE_VERSION}",
                f"/DSIZE_KB={size_kb}", *options, "installer.nsi")
        package = work / f"Fotogran-{kind}-{APP_VERSION}-x64.exe"
        subprocess.run([sevenzip, "t", "-bso0", package], check=True)
        return package.replace(dist / package.name)

    setup = installer("Update" if APP_VERSION.endswith("Beta") or APP_VERSION == "2.2.9" else "Setup")
    if APP_VERSION.endswith("Beta"):
        print(setup)
        return
    name = setup.name
    manifest = {
        "product": APP_ID,
        "version": APP_VERSION,
        "installer": f"{RELEASES}/{APP_VERSION}/{name}",
        "size": setup.stat().st_size,
        "sha256": sha256(setup),
    }
    (dist / "updates.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(dist / name, manifest["sha256"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sevenzip", default=shutil.which("7zz") or "7z",
                        help="7-Zip с поддержкой NSIS amd64 (проверено на 26.06)")
    parser.add_argument("--prepare-restoration", action="store_true", help="Подготовить модели и библиотеку для запуска из исходников")
    args = parser.parse_args()
    version_parts(BASE_VERSION)
    (ROOT / "build").mkdir(exist_ok=True)
    if args.prepare_restoration:
        prepare_restoration(ROOT / "build", windows=os.name == "nt")
        sys.exit(0)
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as directory:
        build(Path(directory), shutil.which(args.sevenzip) or str(Path(args.sevenzip).resolve()))

"""Сборка библиотеки предсказания без внешних зависимостей времени выполнения."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def build_windows(runtime):
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", "x86_64-windows-gnu",
                    "-O3", "-shared", "-s", ROOT / "tools/print_sr.c", "-o", "print_sr.dll"],
                   cwd=runtime, check=True)
    (runtime / "print_sr.lib").unlink(missing_ok=True)


if __name__ == "__main__":
    if os.name == "nt":
        build_windows(ROOT)
    else:
        subprocess.run(["cc", "-O3", "-shared", "-fPIC", "tools/print_sr.c",
                        "-o", "print_sr.so"], cwd=ROOT, check=True)

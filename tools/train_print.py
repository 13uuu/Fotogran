"""Однократная подготовка таблицы для печати. Запуск из корня проекта:
OPENBLAS_NUM_THREADS=1 python -m tools.train_print /путь/к/skimage/data
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image
from sklearn.neural_network import MLPRegressor

from print_ai import GRID, MODEL, features


def samples(data):
    rng = np.random.default_rng(215)
    for name in ("astronaut", "chelsea", "coffee", "grass", "brick", "gravel"):
        with Image.open(data / f"{name}.png") as image:
            high = image.convert("L")
        for scale in (1.10, 1.25, 1.40, 1.50):
            low = high.resize(tuple(round(n/scale) for n in high.size), Image.Resampling.BICUBIC)
            base = low.resize(high.size, Image.Resampling.LANCZOS)
            diff = np.asarray(high, dtype=np.float32) - np.asarray(base)
            x = np.asarray(features(base))[1:-1, 1:-1].reshape(-1, 3)
            y = diff[1:-1, 1:-1].ravel()
            ids = rng.choice(len(y), 14000, replace=False)
            yield (x[ids].astype(np.float32)-128)/64, y[ids].clip(-20, 20)/8


def train(data):
    x, y = map(np.concatenate, zip(*samples(data)))
    net = MLPRegressor(hidden_layer_sizes=(16, 12), batch_size=1024, max_iter=100,
                       learning_rate_init=0.005, tol=1e-5, random_state=215)
    net.fit(x, y)
    # В таблице Pillow первая координата меняется быстрее остальных.
    grid = (np.linspace(0, 255, GRID, dtype=np.float32)-128)/64
    z, v, h = np.meshgrid(grid, grid, grid, indexing="ij")
    xyz = np.stack((h,v,z), axis=-1).reshape(-1, 3)
    # Симметрия по ориентации и знаку контраста, без сдвига на ровных полях.
    swapped = xyz[:, [1, 0, 2]]
    prediction = (net.predict(xyz) - net.predict(-xyz)
                  + net.predict(swapped) - net.predict(-swapped)) * 2
    table = np.rint(128+16*prediction).clip(0, 255).astype(np.uint8)
    MODEL.write_bytes(table.tobytes())
    print(net.n_iter_, net.loss_, table.min(), table.max())


if __name__ == "__main__":
    train(Path(sys.argv[1]))

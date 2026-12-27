"""Обучение субпиксельной сети на парах исходник / уменьшенная копия."""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from sklearn.neural_network import MLPRegressor


def samples(data):
    rng = np.random.default_rng(215)
    for name in ("astronaut", "coffee", "grass", "brick", "gravel", "lines"):
        if name == "lines":
            # Контрастные границы под разными углами.
            source = Image.new("L", (2048, 2048), 128)
            draw = ImageDraw.Draw(source)
            for _ in range(500):
                draw.line(rng.integers(2048, size=4).tolist(), int(rng.integers(256)),
                          width=int(rng.integers(3, 32)))
            source = source.resize((512, 512), Image.Resampling.LANCZOS)
        else:
            with Image.open(data / f"{name}.png") as image:
                source = image.convert("L")
        for i in range(8):
            high = source if i == 0 else source.transpose(i-1)
            high = high.crop((i%2, i//2%2, high.width-2+i%2, high.height-2+i//2%2))
            low = high.resize((high.width//2, high.height//2),
                              Image.Resampling.LANCZOS if i%3 == 2 else Image.Resampling.BICUBIC)
            base = low.resize(high.size, Image.Resampling.LANCZOS)
            diff = np.asarray(high, dtype=np.float32) - np.asarray(base)
            patches = np.lib.stride_tricks.sliding_window_view(np.asarray(low), (5, 5))
            blocks = diff.reshape(low.height, 2, low.width, 2).transpose(0, 2, 1, 3)
            y, x = (rng.integers(n, size=6500) for n in patches.shape[:2])
            window = patches[y, x].reshape(-1, 25).astype(np.float32)
            yield (window-window[:, 12:13])/48, blocks[y+2, x+2].reshape(-1, 4)/12


def train(data):
    x, y = map(np.concatenate, zip(*samples(data)))
    net = MLPRegressor(hidden_layer_sizes=(32, 16), batch_size=1024, max_iter=65,
                       learning_rate_init=0.003, tol=1e-6, random_state=215, verbose=True)
    net.fit(x, y)
    # Ровный участок должен давать строго нулевую поправку во всех четырёх фазах.
    net.intercepts_[-1] -= net.predict(np.zeros((1, 25), np.float32))[0]
    with open("assets/print.sr", "wb") as stream:
        for weights, bias in zip(net.coefs_, net.intercepts_):
            weights.astype("<f4").tofile(stream)
            bias.astype("<f4").tofile(stream)


if __name__ == "__main__":
    train(Path(sys.argv[1]))

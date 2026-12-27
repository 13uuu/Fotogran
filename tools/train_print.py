"""Обучение трёх сетей на парах исходник / ухудшенная копия."""
from io import BytesIO
import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from sklearn.neural_network import MLPRegressor


def compressed(image, quality):
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    with Image.open(buf) as jpeg:
        return jpeg.copy()


def blurred_pair(high, i, rng):
    # Нечёткие кадры с разной степенью размытия, в том числе после JPEG.
    if i < 8:
        radius = (1.8, 2.1, 1.6, 2.0, 1.9, 2.2, 1.7, 2.0)[i]
        soft = high.filter(ImageFilter.GaussianBlur(radius))
        if i % 3:
            soft = compressed(soft, 55 if i % 3 == 1 else 85)
    elif i < 12:
        scale = (4, 5, 3, 5)[i-8]
        small = high.resize(tuple(n//scale for n in high.size), Image.Resampling.BICUBIC)
        method = Image.Resampling.BILINEAR if i%2 else Image.Resampling.BICUBIC
        soft = compressed(small, (55, 80, 90, 45)[i-8]).resize(high.size, method)
    else:
        # Почти резкие границы и размытые кадры с шумом после сжатия.
        soft = high.filter(ImageFilter.GaussianBlur((0.6, 1.8, 2.0, 1.4)[i-12]))
        if i > 12:
            noisy = np.asarray(soft) + rng.normal(0, (6, 10, 4)[i-13], soft.size[::-1])
            soft = compressed(Image.fromarray(noisy.round().clip(0, 255).astype("uint8")), 75)
    return soft.resize((high.width//2, high.height//2), Image.Resampling.LANCZOS), soft


def samples(data, mode):
    deblur = mode == "deblur"
    rng = np.random.default_rng(215)
    radius = 4 if deblur else 2
    side = 2*radius+1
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
        for i in range({"print": 8, "deblur": 16, "jpeg": 12}[mode]):
            rotation = i % 8
            high = source if not rotation else source.transpose(rotation - 1)
            high = high.crop((i%2, i//2%2, high.width-2+i%2, high.height-2+i//2%2))
            if deblur:
                low, base = blurred_pair(high, i, rng)
            elif mode == "jpeg":
                # Убираем следы квантования на снимках без размытия.
                quality = (26, 40, 60, 75, 35, 55, 85, 68, 28, 48, 65, 80)[i]
                low = base = compressed(high, quality)
            else:
                # На мелких деталях восстанавливаем яркость в исходном разрешении.
                blur = (0, 0.45, 0.8, 0.6, 0.75, 0.55, 0.85, 0.4)[i]
                low = high.filter(ImageFilter.GaussianBlur(blur))
                if i % 4:
                    low = compressed(low, (55, 84, 70)[i % 4 - 1])
                base = low
            diff = np.asarray(high, dtype=np.float32) - np.asarray(base)
            patches = np.lib.stride_tricks.sliding_window_view(np.asarray(low), (side, side))
            blocks = diff.reshape(low.height, 2, low.width, 2).transpose(0, 2, 1, 3) if deblur else diff
            y, x = (rng.integers(n, size=6500) for n in patches.shape[:2])
            window = patches[y, x].reshape(-1, side*side).astype(np.float32)
            center = side*side//2
            target = blocks[y+radius, x+radius]
            target = target.reshape(-1, 4)/24 if deblur else target/(10 if mode == "jpeg" else 12)
            yield (window - window[:, center:center+1])/48, target


def train(data, mode):
    deblur = mode == "deblur"
    x, y = map(np.concatenate, zip(*samples(data, mode)))
    net = MLPRegressor(hidden_layer_sizes=(64, 32) if deblur else (32, 16), batch_size=1024,
                       max_iter={"print": 65, "jpeg": 100, "deblur": 160}[mode],
                       learning_rate_init=0.003, tol=1e-6, random_state=215, verbose=True)
    net.fit(x, y)
    # Ровный участок должен давать строго нулевую поправку.
    net.intercepts_[-1] -= net.predict(np.zeros((1, x.shape[1]), np.float32))[0]
    with open(f"assets/{mode}.sr", "wb") as stream:
        for weights, bias in zip(net.coefs_, net.intercepts_):
            weights.astype("<f4").tofile(stream)
            bias.astype("<f4").tofile(stream)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    modes = parser.add_mutually_exclusive_group()
    for name in ("deblur", "jpeg"):
        modes.add_argument(f"--{name}", dest="mode", action="store_const", const=name)
    args = parser.parse_args()
    train(args.data, args.mode or "print")

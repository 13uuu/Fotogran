"""Обучение проверки совпадения глаз и рта. Запуск из корня через python -m tools.train_alignment."""
import math
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter
from sklearn.linear_model import LogisticRegression

from portrait import _alignment, _faces, _match_features, _warp


def samples(portrait, seed, count):
    rng = random.Random(seed)
    mask = Image.new("L", (136, 136))
    ImageDraw.Draw(mask).ellipse((12, 12, 124, 124), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(10))
    for i in range(count):
        x, y = rng.choice([(192, 240), (319, 240), (204, 370), (312, 370), (256, 370)])
        x += rng.randint(-10, 10)
        y += rng.randint(-10, 10)
        patch = portrait.crop((x-100, y-100, x+100, y+100))
        patch = patch.rotate(rng.uniform(-15, 15), Image.Resampling.BICUBIC)
        if rng.randrange(2):
            patch = patch.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        angle = rng.uniform(0, math.tau)
        aligned = i % 2 == 0
        distance = rng.uniform(0, 5) if aligned else rng.uniform(12, 32)
        dx, dy = round(distance*math.cos(angle)), round(distance*math.sin(angle))
        low = patch.filter(ImageFilter.GaussianBlur(rng.uniform(1, 10)))
        ref = low.crop((32, 32, 168, 168))
        prediction = patch.crop((32+dx, 32+dy, 168+dx, 168+dy))
        # Сдвиг может затронуть только глаз или губы, оставив фон неизменным.
        if rng.randrange(2):
            prediction = Image.composite(prediction, patch.crop((32, 32, 168, 168)), mask)
        yield _match_features(ref, prediction), aligned


if __name__ == "__main__":
    with Image.open(Path(sys.argv[1])) as original:
        source = original.convert("RGB")
    face = _warp(source, (512, 512), *_alignment(next(_faces(source))))
    x, y = zip(*samples(face, 227, 3000))
    model = LogisticRegression(C=2).fit(x, y)
    print("bias", model.intercept_, "weights", model.coef_)

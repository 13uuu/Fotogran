"""Проверка моделей в сборке. Портрет Grace Hopper из Matplotlib, US Navy, public domain."""
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops, ImageFilter, ImageStat

import portrait
import print_ai


class PortraitTests(unittest.TestCase):
    def test_alignment_preserves_pose_and_rejects_bad_landmarks(self):
        scale, origin = 0.4 + 0.07j, 24 + 44j
        points = [p*scale + origin for p in portrait._TEMPLATE]
        a, b = portrait._alignment(points)
        self.assertAlmostEqual(a, scale)
        self.assertAlmostEqual(b, origin)
        points[2] += 92j
        self.assertIsNone(portrait._alignment(points))

    def test_blurred_face_reaches_generator_and_keeps_dimensions(self):
        with Image.open(Path(__file__).with_name("grace_hopper.jpg")) as image:
            photo = image.crop((94, 25, 418, 349)).filter(ImageFilter.GaussianBlur(2.4))
        progress = []
        initial = photo.tobytes()
        with patch.object(portrait, "_restore_face", wraps=portrait._restore_face) as apply:
            output = print_ai.enhance(photo, progress.append, restore=True)
        apply.assert_called_once()
        self.assertEqual(photo.tobytes(), initial)
        self.assertEqual(output.size, photo.size)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], 1)
        def detail(im):
            gray = im.crop((75, 120, 255, 220)).convert("L")
            return ImageStat.Stat(ImageChops.difference(gray, gray.filter(ImageFilter.GaussianBlur(1)))).rms[0]
        self.assertGreater(detail(output), detail(photo)*1.5)

    def test_no_generation_for_auto_or_transparency(self):
        with patch.object(portrait, "_model", side_effect=AssertionError):
            photo = Image.new("RGB", (192, 220), "teal")
            print_ai.enhance(photo)
            photo.putalpha(100)
            result = print_ai.enhance(photo, restore=True)
            self.assertEqual(result.tobytes(), photo.tobytes())

    def test_odd_tile_boundaries_and_no_face(self):
        image = Image.linear_gradient("L").resize((431, 403)).convert("RGB")
        with patch.object(portrait, "_restore_face", side_effect=AssertionError):
            output = portrait.restore_photo(image, image, None)
        self.assertEqual(output.size, image.size)
        self.assertLess(max(ImageStat.Stat(ImageChops.difference(image, output)).rms), 4)
        # Стык плиток при 256 / 0.65 не должен оставлять вертикальную полосу.
        left = output.crop((393, 0, 394, 403))
        right = output.crop((394, 0, 395, 403))
        self.assertLess(max(ImageStat.Stat(ImageChops.difference(left, right)).rms), 2)

"""Локальное увеличение, границы полос, качество и защита исходников."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

import photo_converter as pc
import print_ai


class PrintTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def test_auto_uses_original_dimensions_for_preview_and_each_output(self):
        sizes = [(80, 40), (40, 4000), (8000, 40)]
        paths = []
        for i, size in enumerate(sizes):
            path = self.folder / f"{i}.png"
            Image.new("RGB", size).save(path)
            paths.append(path)
        out = self.folder / "result"
        job = pc.Batch(tuple(paths), self.folder, out, "PNG", (), auto=True)
        job.run_worker()
        self.assertEqual(job.errors, [])
        for path, size in zip(paths, [(120, 60), (50, 5000), (8960, 45)]):
            with Image.open(out / path.name) as result:
                self.assertEqual(result.size, size)
        preview, original = pc.preview_image(paths[1], (100, 100), auto=True)
        self.assertEqual(original, sizes[1])
        self.assertEqual(preview.height, 100)

    def test_sizes_and_off(self):
        self.assertEqual(print_ai.print_size((4000, 3000), 25), (5000, 3750))
        self.assertEqual(print_ai.print_size((451, 300), 50), (677, 450))
        for value in (-1, 51):
            with self.assertRaises(ValueError):
                print_ai.print_size((123, 123), value)
        flat = Image.new("RGB", (81, 41), (21, 33, 224))
        with patch.object(print_ai, "_model", side_effect=AssertionError):
            self.assertIs(print_ai.enhance(flat, 0), flat)
        self.assertEqual(print_ai.enhance(flat, 50).getextrema(), flat.getextrema())

    def test_soft_detail_and_alpha_across_stripes(self):
        image = Image.new("RGBA", (900, 600), (220, 90, 160, 77))
        draw = ImageDraw.Draw(image)
        for x in range(0, 900, 17):
            draw.line((x, 0, x+220, 600), (5, 80, 120, 255), width=7)
        progress = []
        result = print_ai.enhance(image, 50, progress.append)
        self.assertGreater(len(progress), 1)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], 1)
        base = image.resize(result.size, pc.RESAMPLE)
        self.assertEqual(result.getchannel("A").tobytes(), base.getchannel("A").tobytes())
        # Один проход и параллельная обработка должны дать идентичные пиксели.
        with patch.object(print_ai, "STRIPE_PIXELS", result.width*result.height):
            expected = print_ai.enhance(image, 50)
        self.assertEqual(result.tobytes(), expected.tobytes())
        diff = ImageChops.difference(result.convert("RGB"), base.convert("RGB"))
        change = max(peak for _, peak in diff.getextrema())
        self.assertGreater(change, 0)
        self.assertLessEqual(change, 16)

    def test_subpixel_prediction_recovers_curves_better_than_lanczos(self):
        canvas = Image.new("RGB", (1152, 864), "#262E42")
        draw = ImageDraw.Draw(canvas)
        for radius in range(40, 440, 36):
            draw.ellipse((576-radius, 432-radius, 576+radius, 432+radius),
                         outline="#E3D8D7", width=12)
        reference = canvas.resize((288, 216), pc.RESAMPLE)
        small = reference.resize((192, 144), Image.Resampling.BICUBIC)
        baseline = small.resize(reference.size, pc.RESAMPLE)
        restored = print_ai.enhance(small, 50)

        def error(image):
            return sum(ImageStat.Stat(ImageChops.difference(reference, image)).rms)

        self.assertLess(error(restored), error(baseline)*0.9)

    def test_blurred_jpeg_recovers_detail_and_matches_saved_png(self):
        reference = Image.new("RGB", (450, 300), "#c7a19a")
        draw = ImageDraw.Draw(reference)
        for x in range(5, 400, 60):
            draw.ellipse((x, 30, x+44, 268), fill="#492d30")
        source = self.folder / "soft.jpg"
        reference.resize((300, 200), pc.RESAMPLE).filter(
            ImageFilter.GaussianBlur(2.4)).save(source, quality=75)
        with patch.object(print_ai, "_softness", return_value=0):
            previous, _ = pc.preview_image(source, auto=True)
        preview, _ = pc.preview_image(source, auto=True)
        path = pc.convert_image(source, Path(source.name), self.folder / "out", "PNG", auto=True)
        with Image.open(path) as result:
            self.assertEqual(preview.tobytes(), result.tobytes())

        def error(image):
            return sum(ImageStat.Stat(ImageChops.difference(reference, image)).rms)

        self.assertLess(error(preview), error(previous)*0.95)
        self.assertEqual(print_ai._softness(reference.convert("L")), 0)

    def test_tiny_images_and_hidden_colors(self):
        for size in ((1, 1), (1, 10), (7, 1), (2, 2)):
            flat = Image.new("RGB", size, (20, 90, 250))
            result = print_ai.enhance(flat, 50)
            self.assertEqual(result.size, print_ai.print_size(size, 50))
            self.assertEqual(result.getextrema(), flat.getextrema())
        a = Image.new("RGBA", (30, 20), (0, 0, 0, 0))
        b = Image.new("RGBA", a.size, (255, 255, 255, 0))
        for image in (a, b):
            image.paste((175, 20, 100, 255), (8, 4, 25, 16))
        self.assertEqual(print_ai.enhance(a, 50).tobytes(), print_ai.enhance(b, 50).tobytes())

    def test_truncated_weights_rejected_before_native_call(self):
        path = self.folder / "bad.sr"
        path.write_bytes(b"bad")
        with patch.object(print_ai, "MODEL", path):
            with self.assertRaisesRegex(ValueError, "модель"):
                print_ai._model.__wrapped__()

    def test_jpeg_in_place_keeps_original_and_orientation(self):
        path = self.folder / "Портрет.jpg"
        exif = Image.Exif()
        exif[274] = 6
        exif[256], exif[257] = 80, 40
        exif[0x8769] = {40962: 80, 40963: 40}
        Image.new("RGB", (80, 40), "teal").save(path, exif=exif, dpi=(300, 300))
        original = path.read_bytes()
        new = pc.convert_image(path, Path(path.name), self.folder, "JPEG", auto=True)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(new.name, "Портрет (2).jpg")
        with Image.open(new) as result:
            self.assertEqual(result.size, (60, 120))
            self.assertEqual(result.info["dpi"], (300, 300))
            tags = result.getexif()
            self.assertNotIn(274, tags)
            self.assertEqual((tags[256], tags[257]), result.size)
            nested = tags.get_ifd(0x8769)
            self.assertEqual((nested[40962], nested[40963]), result.size)

    def test_print_all_encoders(self):
        src = self.folder / "фото.png"
        Image.new("RGBA", (80, 40), (160, 55, 60, 74)).save(src)
        for fmt in pc.SAVE_FORMATS:
            with self.subTest(fmt=fmt):
                new = pc.convert_image(src, Path(src.name), self.folder / "out", fmt, auto=True)
                with Image.open(new) as image:
                    self.assertEqual(image.size, (120, 60))
                    if fmt in {"PNG", "HEIC", "WebP"}:
                        self.assertAlmostEqual(image.getpixel((4, 4))[3], 74, delta=3)

    def test_model_error_creates_no_partial_output(self):
        src = self.folder / "фото.png"
        Image.new("RGB", (20, 20)).save(src)
        out = self.folder / "out"
        job = pc.Batch((src,), self.folder, out, "JPEG", (), auto=True)
        with patch.object(print_ai, "_model", side_effect=OSError("model missing")):
            job.run_worker()
        self.assertIn("model missing", job.errors[0])
        self.assertFalse(out.exists())
        self.assertTrue(src.exists())

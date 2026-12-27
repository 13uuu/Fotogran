"""Локальное увеличение, границы полос, качество и защита исходников."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw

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
        self.assertEqual(preview.height, 125)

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
        # Контрольный расчёт сразу на весь кадр, без разбиения на полосы.
        correction = print_ai.features(base.convert("L")).filter(print_ai._model(50))
        expected = ImageChops.add(base.convert("RGB"), correction, offset=-128)
        region = (1, 1, result.width-1, result.height-1)
        self.assertEqual(result.convert("RGB").crop(region).tobytes(), expected.crop(region).tobytes())
        diff = ImageChops.difference(result.convert("RGB"), base.convert("RGB"))
        change = max(peak for _, peak in diff.getextrema())
        self.assertGreater(change, 0)
        self.assertLessEqual(change, 8)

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

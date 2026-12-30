"""Коррекция в исходном разрешении, границы полос, качество и защита исходников."""
import random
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
        for path, size in zip(paths, sizes):
            with Image.open(out / path.name) as result:
                self.assertEqual(result.size, size)
        preview, original = pc.preview_image(paths[1], (100, 100), auto=True)
        self.assertEqual(original, sizes[1])
        self.assertEqual(preview.height, 100)

    def test_flat_and_disabled(self):
        flat = Image.new("RGB", (81, 41), (21, 33, 224))
        path = self.folder / "flat.png"
        flat.save(path)
        with patch.object(print_ai, "_model", side_effect=AssertionError):
            preview, _ = pc.preview_image(path)
            self.assertEqual(preview.tobytes(), flat.tobytes())
            pc.convert_image(path, Path(path.name), self.folder, "JPEG")
        self.assertEqual(print_ai.enhance(flat).tobytes(), flat.tobytes())

    def test_soft_detail_and_alpha_across_stripes(self):
        image = Image.new("RGBA", (900, 600), (220, 90, 160, 77))
        draw = ImageDraw.Draw(image)
        for x in range(0, 900, 17):
            draw.line((x, 0, x+220, 600), (5, 80, 120, 255), width=7)
        progress = []
        result = print_ai.enhance(image, progress.append)
        self.assertGreater(len(progress), 1)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], 1)
        self.assertEqual(result.size, image.size)
        base = image
        self.assertEqual(result.getchannel("A").tobytes(), base.getchannel("A").tobytes())
        # Один проход и параллельная обработка должны дать идентичные пиксели.
        with patch.object(print_ai, "STRIPE_PIXELS", result.width*result.height):
            expected = print_ai.enhance(image)
        self.assertEqual(result.tobytes(), expected.tobytes())
        diff = ImageChops.difference(result.convert("RGB"), base.convert("RGB"))
        change = max(peak for _, peak in diff.getextrema())
        self.assertGreater(change, 0)
        self.assertLessEqual(change, 6)

    def test_strength_tracks_blur_without_resizing(self):
        image = Image.new("RGB", (301, 181), "#393650")
        draw = ImageDraw.Draw(image)
        for radius in range(10, 87, 22):
            draw.ellipse((150-radius, 90-radius, 150+radius, 90+radius),
                         outline="#e3d8d7", width=9)
        changes = []
        for radius in (0, 1, 3):
            photo = image.filter(ImageFilter.GaussianBlur(radius))
            restored = print_ai.enhance(photo)
            self.assertEqual(restored.size, image.size)
            diff = ImageChops.difference(photo, restored)
            changes.append(ImageStat.Stat(diff).rms[0])
            if not radius:
                self.assertLessEqual(diff.getextrema()[0][1], 6)
        self.assertGreater(changes[0], 0)
        self.assertLess(changes[0], changes[1])
        self.assertLess(changes[1], changes[2])

    def test_recovers_broad_low_contrast_edges(self):
        target = Image.new("RGB", (400, 300), (110,)*3)
        ImageDraw.Draw(target).ellipse((35, 30, 365, 270), fill=(160,)*3)
        photo = target.filter(ImageFilter.GaussianBlur(8))
        restored = print_ai.enhance(photo)
        self.assertLess(self.error(target, restored), self.error(target, photo)*0.90)

    def test_large_photo_keeps_visible_fine_detail_in_preview(self):
        photo = Image.new("RGB", (1920, 120), "#96908a")
        draw = ImageDraw.Draw(photo)
        for x in range(0, photo.width, 28):
            draw.line((x, 0, x+60, 120), fill="#b5afb0", width=9)
        photo = photo.filter(ImageFilter.GaussianBlur(0.75))
        path = self.folder / "ткань.png"
        photo.save(path)
        before, _ = pc.preview_image(path, (480, 120))
        after, _ = pc.preview_image(path, (480, 120), auto=True)
        self.assertEqual(after.size, before.size)
        self.assertGreater(self.error(before, after), 3)
        out = pc.convert_image(path, Path(path.name), self.folder / "out", "PNG", auto=True)
        with Image.open(out) as saved:
            self.assertEqual(saved.size, photo.size)
            saved.thumbnail((480, 120), pc.RESAMPLE)
            self.assertEqual(after.tobytes(), saved.tobytes())

    def test_noise_is_reduced_and_alpha_preserved(self):
        rng = random.Random(42)
        image = Image.new("RGBA", (139, 127))
        image.putdata([(v, v, v, 235) for v in
                       (rng.randrange(95, 162) for _ in range(image.width*image.height))])
        before = image.tobytes()
        restored = print_ai.enhance(image)
        self.assertEqual(before, image.tobytes())
        self.assertEqual(restored.getchannel("A").tobytes(), image.getchannel("A").tobytes())
        self.assertLess(ImageStat.Stat(restored).stddev[0], ImageStat.Stat(image).stddev[0]*0.75)

    def test_small_jpeg_with_sharp_and_soft_regions(self):
        reference = Image.new("RGB", (800, 600), "#393650")
        draw = ImageDraw.Draw(reference)
        for x in range(-300, 800, 16):
            draw.line((x, 0, x+300, 600), fill="#b0aacb", width=6)
        draw.rectangle((0, 0, 800, 105), fill="#141421")
        for x in range(0, 800, 9):
            draw.line((x, 0, x+20, 105), fill="#ccd9f1", width=3)
        photo = reference.filter(ImageFilter.GaussianBlur(0.65))
        photo.paste(reference.crop((0, 0, 800, 105)))
        path = self.folder / "small.jpg"
        photo.save(path, quality=85)
        original, _ = pc.preview_image(path)
        preview, _ = pc.preview_image(path, auto=True)
        self.assertEqual(preview.size, (800, 600))
        self.assertLess(self.error(reference, preview), self.error(reference, original)*0.90)

    def test_small_flat_blocks_are_not_accentuated(self):
        image = Image.new("RGB", (200, 150), "#888888")
        draw = ImageDraw.Draw(image)
        for x in range(0, 200, 16):
            draw.rectangle((x, 0, x+7, 149), fill="#8e8e8e")
        self.assertLessEqual(self.error(image, print_ai.enhance(image)), 1)

    @staticmethod
    def error(reference, image):
        return sum(ImageStat.Stat(ImageChops.difference(reference, image)).rms)

    @staticmethod
    def pattern():
        reference = Image.new("RGB", (450, 300), "#c7a19a")
        draw = ImageDraw.Draw(reference)
        for x in range(5, 400, 60):
            draw.ellipse((x, 30, x+44, 268), fill="#492d30")
        return reference

    def test_recover_noisy_blur_on_odd_sized_photo(self):
        ref = self.pattern().crop((0, 0, 449, 299))
        rng = random.Random(42)
        grain = bytes(round(rng.gauss(128, 5)) for _ in range(ref.width * ref.height))
        noise = Image.frombytes("L", ref.size, grain).convert("RGB")
        image = ImageChops.add(ref.filter(ImageFilter.GaussianBlur(1.7)), noise, offset=-128)
        original = image.tobytes()
        for restore in (False, True):
            with patch.object(print_ai, "_model", wraps=print_ai._model) as model:
                result = print_ai.enhance(image, restore=restore)
                model.assert_called_once_with("recover")
            self.assertEqual(result.size, ref.size)
            self.assertLess(self.error(ref, result), self.error(ref, image) * 0.85)
            self.assertEqual(image.tobytes(), original)
        image.putalpha(noise.convert("L"))
        result = print_ai.enhance(image, restore=True)
        self.assertEqual(result.getchannel("A").tobytes(), grain)

    def test_backlit_restoration_survives_preview_and_export(self):
        image = Image.new("RGB", (800, 540), "#554747")
        image.paste("white", (0, 0, 140, 540))
        image.paste(self.pattern().filter(ImageFilter.GaussianBlur(2)), (225, 125))
        rng = random.Random(26)
        grain = bytes(round(rng.gauss(128, 5)) for _ in range(image.width * image.height))
        noise = Image.frombytes("L", image.size, grain).convert("RGB")
        image = ImageChops.add(image, noise, offset=-128)
        path = self.folder / "тени.jpg"
        image.save(path, quality=82)
        src = path.read_bytes()
        progress = []
        before, _ = pc.preview_image(path, (200, 135))
        auto, _ = pc.preview_image(path, (200, 135), auto=True)
        preview, _ = pc.preview_image(path, (200, 135), auto=True, restore=True)
        out = pc.convert_image(path, Path(path.name), self.folder / "out", "PNG",
                               auto=True, progress=progress.append, restore=True)
        with Image.open(out) as saved:
            self.assertEqual(saved.size, image.size)
            saved.thumbnail(preview.size, pc.RESAMPLE)
            self.assertEqual(saved.tobytes(), preview.tobytes())

        def shadow(photo):
            return ImageStat.Stat(photo.crop((42, 30, 55, 110)).convert("L")).mean[0]

        self.assertGreater(shadow(auto), shadow(before) + 5)
        self.assertGreater(shadow(preview), shadow(auto) + 8)
        # Даже в белом окне есть зерно и потери JPEG. Сравниваем с входным кадром.
        window = (5, 12, 26, 118)
        self.assertLess(self.error(before.crop(window), preview.crop(window)), 4)
        self.assertEqual(src, path.read_bytes())
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], 1)

    def test_blurred_jpeg_recovers_detail_and_matches_saved_png(self):
        reference = self.pattern()
        source = self.folder / "soft.jpg"
        reference.filter(
            ImageFilter.GaussianBlur(2.4)).save(source, quality=75)
        previous, _ = pc.preview_image(source)
        preview, _ = pc.preview_image(source, auto=True)
        path = pc.convert_image(source, Path(source.name), self.folder / "out", "PNG", auto=True)
        with Image.open(path) as result:
            self.assertEqual(preview.tobytes(), result.tobytes())

        self.assertLess(self.error(reference, preview), self.error(reference, previous)*0.95)
        self.assertEqual(print_ai._softness(reference.convert("L")), 0)

    def test_heavy_blur_and_noisy_jpeg(self):
        reference = self.pattern()
        for radius, noise in ((7, 0), (2.5, 14)):
            with self.subTest(radius=radius):
                image = reference.filter(ImageFilter.GaussianBlur(radius))
                if noise:
                    rng = random.Random(42)
                    grain = bytes(round(rng.gauss(128, noise)) for _ in range(len(image.tobytes())))
                    image = ImageChops.add(image, Image.frombytes("RGB", image.size, grain), offset=-128)
                path = self.folder / "soft.jpg"
                image.save(path, quality=70)
                original, _ = pc.preview_image(path)
                result, _ = pc.preview_image(path, auto=True)
                self.assertEqual(result.size, reference.size)
                self.assertLess(self.error(reference, result), self.error(reference, original)*0.88)

    def test_tiny_images_and_hidden_colors(self):
        for size in ((1, 1), (1, 10), (7, 1), (2, 2)):
            flat = Image.new("RGB", size, (20, 90, 250))
            result = print_ai.enhance(flat)
            self.assertEqual(result.size, size)
            self.assertEqual(result.getextrema(), flat.getextrema())
        a = Image.new("RGBA", (30, 20), (0, 0, 0, 0))
        b = Image.new("RGBA", a.size, (255, 255, 255, 0))
        for image in (a, b):
            image.paste((175, 20, 100, 255), (8, 4, 25, 16))
        self.assertEqual(print_ai.enhance(a).convert("RGBa").tobytes(),
                         print_ai.enhance(b).convert("RGBa").tobytes())

    def test_compressed_jpeg_reduces_error_and_matches_saved_result(self):
        reference = Image.new("RGB", (300, 200), "#545463")
        draw = ImageDraw.Draw(reference)
        for x in range(-120, 300, 17):
            draw.line((x, 0, x+129, 200), fill="#f0f3ff", width=4)
        source = self.folder / "сжатое фото.jpg"
        reference.save(source, quality=40)
        before = source.read_bytes()
        original, _ = pc.preview_image(source)
        preview, _ = pc.preview_image(source, auto=True)
        self.assertLess(self.error(reference, preview), self.error(reference, original)*0.90)
        path = pc.convert_image(source, Path(source.name), self.folder / "out", "PNG", auto=True)
        with Image.open(path) as result:
            self.assertEqual(result.size, reference.size)
            self.assertEqual(result.tobytes(), preview.tobytes())
        self.assertEqual(before, source.read_bytes())

    def test_truncated_weights_rejected_before_native_call(self):
        (self.folder / "assets").mkdir()
        with patch.object(print_ai, "ROOT", self.folder):
            for name in print_ai.MODELS:
                (self.folder / "assets" / f"{name}.sr").write_bytes(b"bad")
                with self.subTest(model=name), self.assertRaisesRegex(ValueError, "модель"):
                    print_ai._model.__wrapped__(name)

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
            self.assertEqual(result.size, (40, 80))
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
                if fmt == "PDF":
                    data = new.read_bytes()
                    self.assertTrue(data.startswith(b"%PDF-"))
                    self.assertIn(b"/Width 80", data)
                    self.assertIn(b"/Height 40", data)
                    continue
                with Image.open(new) as image:
                    self.assertEqual(image.size, (80, 40))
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

"""Проверки очереди, остановки, записи и подготовки снимков."""
from io import BytesIO
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PIL import Image

import photo_converter as pc


class BatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.out = self.root / "Результат"

    def test_workers_finish_without_tk_and_protect_same_name(self):
        paths = tuple(self.root / f"снимок.{ext}" for ext in ("png", "bmp", "jpg"))
        for path in paths:
            Image.new("RGB", (32, 24), "red").save(path)
        broken = self.root / "broken.png"
        broken.write_bytes(b"bad")
        self.out.mkdir()
        original = self.out / "снимок.jpg"
        original.write_bytes(b"untouched")
        batch = pc.Batch((*paths, broken), self.root, self.out, "JPEG", ())
        before = batch.report(running=True)
        with ThreadPoolExecutor(3) as pool:
            jobs = [pool.submit(batch.run_worker) for _ in range(3)]
            for job in jobs:
                job.result(timeout=10)
        report = batch.report(running=False)
        self.assertEqual(before.errors, [])
        self.assertEqual((report.processed, report.converted, report.skipped), (4, 2, 1))
        self.assertEqual(len(report.errors), 1)
        self.assertIn(broken.name, report.errors[0])
        self.assertEqual(original.read_bytes(), b"untouched")
        for i in [2, 3]:
            with Image.open(self.out / f"снимок ({i}).jpg") as result:
                self.assertEqual(result.size, (32, 24))
        self.assertFalse(list(self.out.glob("*.part")))

    def test_stop_finishes_current_file_only(self):
        files = tuple(self.root / f"{n}.png" for n in range(10))
        batch = pc.Batch(files, self.root, self.out, "JPEG", ())
        entered, finish = Event(), Event()

        def convert(*args):
            entered.set()
            finish.wait(5)
            return self.out / "0.jpg"

        with patch.object(pc, "convert_image", side_effect=convert) as convert_mock:
            with ThreadPoolExecutor(1) as pool:
                job = pool.submit(batch.run_worker)
                try:
                    self.assertTrue(entered.wait(5))
                    batch.stop.set()
                finally:
                    finish.set()
                job.result(timeout=5)
        self.assertEqual(convert_mock.call_count, 1)
        report = batch.report(running=False)
        self.assertTrue(report.stopped)
        self.assertEqual((report.processed, report.total), (1, 10))

    def test_cancelled_check_does_not_read_output(self):
        stop = Event()
        stop.set()
        with patch.object(pc.os, "scandir") as listing:
            self.assertEqual(pc.existing_outputs(
                (self.root / "test.png",), self.root, self.out, (".jpg",), stop
            ), [])
            listing.assert_not_called()

    def test_check_aliases_and_ignore_duplicates_for_skipped_photos(self):
        files = tuple(self.root / f"{i}.{ext}" for i, ext in enumerate(("JPG", "JpeG", "jpe")))
        for path in files:
            Image.new("RGB", (8, 8)).save(path, "JPEG")
        # Расширение совпадает, но настоящее содержимое нужно конвертировать.
        renamed = self.root / "переименован.jpg"
        Image.new("RGB", (8, 8)).save(renamed, "PNG")
        self.out.mkdir()
        duplicate = self.out / "2.jpg"
        duplicate.touch()
        for auto in (False, True):
            batch = pc.Batch((*files, renamed), self.root, self.out, "JPEG", (), auto)
            self.assertEqual(batch.check_outputs(), (3, [duplicate] if auto else []))
            batch.stop.set()
            with patch.object(Image, "open", side_effect=AssertionError):
                self.assertEqual(batch.check_outputs(), (0, []))

    def test_write_failure_removes_partial_file(self):
        source = self.root / "file.png"
        Image.new("RGB", (10, 5)).save(source)
        before = source.read_bytes()
        with patch.object(Image.Image, "save", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                pc.convert_image(source, Path(source.name), self.out, "JPEG")
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(source.read_bytes(), before)

    def test_preview_rotation_and_white_background(self):
        source = self.root / "портрет.png"
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGBA", (60, 40), (200, 30, 20, 0)).save(source, exif=exif)
        preview, size = pc.preview_image(source, (20, 30))
        self.assertEqual(size, (40, 60))
        self.assertEqual(preview.size, (20, 30))
        self.assertEqual(preview.getpixel((0, 0))[3], 0)
        for target in ["JPEG", "BMP"]:
            result = pc.convert_image(source, Path(source.name), self.out, target)
            with Image.open(result) as image:
                self.assertEqual(image.size, size)
                self.assertIsNone(image.getexif().get(274))
                self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))

    def test_transparency_key_still_converted(self):
        image = Image.new("RGB", (8, 8), "red")
        image.info["transparency"] = (255, 0, 0)
        self.assertEqual(pc.prepare_pixels(image, True)[0].getpixel((0, 0)), (255, 0, 0, 0))
        self.assertEqual(pc.prepare_pixels(image, False)[0].getpixel((0, 0)), (255, 255, 255))

    def test_pdf_output_only_preserves_album_and_existing_documents(self):
        self.assertIn("PDF", pc.SAVE_FORMATS)
        self.assertNotIn("PDF", pc.INPUT_FORMATS)
        album = self.root / "Семья"
        album.mkdir()
        (album / "скан.pdf").write_bytes(b"old")
        source = album / "кадр.png"
        Image.new("RGBA", (300, 150), (255, 0, 0, 0)).save(source)
        other = self.root / "photo.jpg"
        Image.new("RGB", (72, 48), "red").save(other)
        files, errors = pc.scan_folder(self.root, self.out, Event())
        self.assertEqual(errors, [])
        self.assertCountEqual(files, [source, other])
        batch = pc.Batch(tuple(files), self.root, self.out, "PDF", ())
        done = self.out / "Семья" / "кадр.pdf"
        done.parent.mkdir(parents=True)
        done.write_bytes(b"previous")
        self.assertEqual(batch.check_outputs(), (0, [done]))
        batch.run_worker()
        self.assertEqual(batch.errors, [])
        self.assertEqual(batch.converted, 2)
        self.assertEqual(done.read_bytes(), b"previous")
        self.assertTrue((self.out / "photo.pdf").is_file())
        pdf = done.with_name("кадр (2).pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertIn(b"/Count 1", pdf)
        self.assertIn(b"/MediaBox [ 0 0 72.0 36.0 ]", pdf)
        with Image.open(BytesIO(pdf[pdf.index(b"\xff\xd8"):])) as embedded:
            self.assertEqual(embedded.size, (300, 150))
            self.assertEqual(embedded.getpixel((5, 5)), (255, 255, 255))

    def test_pdf_rotates_before_export(self):
        photo = self.root / "portrait.jpg"
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (150, 300), "teal").save(photo, exif=exif)
        output = pc.convert_image(photo, Path(photo.name), self.out, "PDF")
        data = output.read_bytes()
        self.assertIn(b"/Width 300", data)
        self.assertIn(b"/Height 150", data)
        self.assertIn(b"/MediaBox [ 0 0 72.0 36.0 ]", data)

    def test_round_trip_all_available_formats(self):
        source = self.root / "photo.png"
        Image.new("RGBA", (64, 40), (60, 20, 120, 80)).save(source)
        for target in pc.SAVE_FORMATS:
            if target == "PNG" or target not in pc.INPUT_FORMATS:
                continue
            with self.subTest(target=target):
                encoded = pc.convert_image(source, Path(source.name), self.out, target)
                preview, size = pc.preview_image(encoded)
                self.assertEqual(size, (64, 40))
                self.assertEqual(preview.size, size)
                restored = pc.convert_image(encoded, Path(encoded.name), self.out, "PNG")
                with Image.open(restored) as image:
                    self.assertEqual(image.size, size)
                    if target in {"HEIC", "WebP"}:
                        self.assertEqual(image.mode, "RGBA")
                        self.assertAlmostEqual(image.getpixel((0, 0))[3], 80, delta=3)

    def test_windows_without_dll_can_choose_empty_folder(self):
        with patch.object(pc, "__file__", str(self.root / "photo_converter.py")), \
                patch.object(pc.filedialog, "askdirectory", return_value=str(self.root)):
            self.assertEqual(pc.windows_photo_folder(None, self.root), self.root)


if __name__ == "__main__":
    unittest.main()

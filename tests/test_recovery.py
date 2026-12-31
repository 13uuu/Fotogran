"""Дефекты создаются только на копиях тестовых изображений."""
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageFile

import photo_converter as pc
from photo_recovery import recover


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "Праздник.bin"
        self.jpeg = Path(__file__).with_name("grace_hopper.jpg").read_bytes()
        self.steps = []

    def read(self, data, partial=True, embedded=True):
        self.path.write_bytes(data)
        return recover(self.path, partial, embedded, lambda n, text: self.steps.append(n))

    def test_jpeg_repair_keeps_original_and_avoids_overwrite(self):
        data = bytes(2) + self.jpeg[2:]
        self.path.write_bytes(data)
        existing = self.folder / "Праздник — восстановлено.png"
        existing.write_bytes(b"keep")
        output, size, result = pc.save_recovered(self.path, self.folder, True, True,
                                                  lambda n, msg: self.steps.append(n))
        self.assertEqual(self.steps, sorted(self.steps))
        self.assertFalse(result.partial)
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(existing.read_bytes(), b"keep")
        with Image.open(output) as saved, Image.open(BytesIO(self.jpeg)) as original:
            self.assertEqual(size, original.size)
            self.assertEqual(saved.format, "PNG")
            self.assertEqual(saved.tobytes(), original.convert("RGB").tobytes())

    def test_jpeg_missing_first_sector_with_camera_reference(self):
        ref = self.folder / "Образец.jpg"
        with Image.open(BytesIO(self.jpeg)) as photo:
            photo.save(self.path, "JPEG", quality=90, exif=b"")
            Image.new("RGB", photo.size, "yellow").save(ref, quality=90)
        data = self.path.read_bytes()
        damaged = bytes(512) + data[512:]
        with self.assertRaisesRegex(ValueError, "камеры"):
            self.read(damaged)
        with self.assertRaises(ValueError):
            recover(self.path, False, False, lambda *_: None, ref)
        result = recover(self.path, True, True, lambda *_: None, ref)
        self.assertIn("образцу", result.detail)
        self.assertTrue(result.partial)
        self.assertEqual(self.path.read_bytes(), damaged)
        with Image.open(BytesIO(data)) as original:
            self.assertEqual(result.image.tobytes(), original.tobytes())

    def test_missing_quantization_uses_standard_tables(self):
        frame = self.jpeg.index(b"\xff\xc0")
        result = self.read(bytes(frame) + self.jpeg[frame:])
        self.assertTrue(result.partial)
        self.assertIn("стандартными", result.detail)
        self.assertEqual(result.image.size, (512, 600))

    def test_bad_reference_and_lost_scan(self):
        frame = self.jpeg.index(b"\xff\xc0")
        broken = bytes(frame) + self.jpeg[frame:]
        self.path.write_bytes(broken)
        ref = self.folder / "Другой.jpg"
        Image.new("RGB", (20, 20)).save(ref)
        with self.assertRaisesRegex(ValueError, "Размеры"):
            recover(self.path, True, True, lambda *_: None, ref)
        ref.write_bytes(b"Not JPEG")
        with self.assertRaisesRegex(ValueError, "образца"):
            recover(self.path, True, True, lambda *_: None, ref)
        self.path.write_bytes(b"broken" + bytes(400))
        ref.write_bytes(self.jpeg)
        with self.assertRaisesRegex(ValueError, "нулевых"):
            recover(self.path, True, True, lambda *_: None, ref)

    def test_png_garbage_prefix_and_embedded_truncation(self):
        f = BytesIO()
        Image.new("RGB", (80, 90), "blue").save(f, "PNG")
        self.assertEqual(self.read(b"garbage" + f.getvalue()).image.size, (80, 90))
        data = b"garbage" + self.jpeg[:len(self.jpeg)//2]
        with self.assertRaises(ValueError):
            self.read(data, False)
        result = self.read(data)
        self.assertTrue(result.partial)
        self.assertIn("вложенного", result.detail)

    def test_beta_compares_against_published_version(self):
        from unittest.mock import Mock
        import fotogran_updates as updates
        release = Mock(version="2.2.7")
        with patch.object(updates, "latest_release", return_value=release):
            self.assertIsNone(updates.newer_startup_release("2.2.7Beta"))
            release.version = "2.2.8"
            self.assertIs(updates.newer_startup_release("2.2.7Beta"), release)
        with self.assertRaises(ValueError):
            updates.version_parts("2.2.7Beta")

    def test_false_scan_same_size_as_report_has_private_diagnostics(self):
        import random
        data = random.Random(137).randbytes(4_196_039)
        self.assertIn(b"\xff\xda", data)
        with self.assertRaisesRegex(ValueError, "подтвердить") as failure:
            self.read(data)
        report = failure.exception.report
        self.assertIn("Байт=4196039", report)
        self.assertIn("SOS baseline=-1", report)
        self.assertNotIn(self.path.name, report)
        self.assertNotIn(str(self.folder), report)
        self.assertLess(len(report), 500)

    def test_scan_after_false_marker(self):
        frame = self.jpeg.index(b"\xff\xc0")
        data = b"\xff\xda" + bytes(frame-2) + self.jpeg[frame:]
        result = self.read(data)
        self.assertTrue(result.partial)
        self.assertEqual(result.image.size, (512, 600))

    def test_erased_scan_header_keeps_original_pixels(self):
        offset = self.jpeg.index(b"\xff\xda")
        for broken in (bytes(14), b"\xff\xda"+bytes(12)):
            data = self.jpeg[:offset] + broken + self.jpeg[offset+14:]
            with self.assertRaises(ValueError):
                self.read(data, False, False)
            result = self.read(data)
            self.assertTrue(result.partial)
            self.assertIn("заголовок скана", result.detail)
            with Image.open(BytesIO(self.jpeg)) as original:
                self.assertEqual(result.image.tobytes(), original.tobytes())

    def test_erased_header_uses_matching_reference_boundary_only(self):
        ref = self.folder / "Соседний.jpg"
        with Image.open(BytesIO(self.jpeg)) as original:
            image = original.copy()
            image.info.clear()
            image.save(self.path, "JPEG", quality=90)
            Image.new("RGB", image.size, "yellow").save(ref, quality=90)
        data = self.path.read_bytes()
        start = data.index(b"\xff\xda")+14
        damaged = bytes(start) + data[start:]
        self.path.write_bytes(damaged)
        result = recover(self.path, True, True, lambda *_: None, ref)
        self.assertTrue(result.partial)
        with Image.open(BytesIO(data)) as original:
            self.assertEqual(result.image.tobytes(), original.tobytes())
        self.path.write_bytes(bytes(start+512)+data[start+512:])
        with self.assertRaises(ValueError):
            recover(self.path, True, True, lambda *_: None, ref)

    def test_rejected_reference_does_not_hide_thumbnail(self):
        ref = self.folder / "Неверный.jpg"
        ref.write_bytes(b"bad")
        self.path.write_bytes(b"container"+self.jpeg)
        result = recover(self.path, True, True, lambda *_: None, ref)
        self.assertIn("встроенная", result.detail)

    def test_repeated_pages_reported_only_after_recovery_fails(self):
        import random
        pages = random.Random(574).randbytes(32*4096)
        data = pages*32 + pages[:1735]
        with self.assertRaisesRegex(ValueError, "1024 блоков") as failure:
            self.read(data)
        self.assertIn("32/1024", failure.exception.report)
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(list(self.folder.iterdir()), [self.path])
        result = self.read(data + self.jpeg)
        self.assertIn("встроенная", result.detail)
        self.assertEqual(result.image.size, (512, 600))

    def test_search_reads_matching_previews_only(self):
        src = self.folder / "IMG_0025.JPG"
        src.write_bytes(self.jpeg)
        sub = self.folder / "Снимки"
        sub.mkdir()
        names = {"IMG_0025.JPG", "img_E0025.jpeg", "IMG_0025 (1).jpg", "IMG_0025-копия.jpg"}
        for name in names | {"img_00254.jpg", "IMG_0026.jpg", "IMG_0025.txt"}:
            (sub / name).write_bytes(self.jpeg)
        (sub / "IMG_0025_2.jpg").write_bytes(b"bad")
        before = set(sub.iterdir())
        event = pc.Event()
        found, skipped = pc.find_photo_copies(self.folder, src, event)
        self.assertEqual(skipped, 1)
        self.assertEqual({p.name for p, _, _ in found}, names)
        self.assertEqual(len(found), len(names))
        for path, thumb, size in found:
            self.assertLessEqual(thumb.height, 165)
            self.assertEqual(size, (512, 600))
            self.assertEqual(path.read_bytes(), self.jpeg)
        self.assertEqual(set(sub.iterdir()), before)
        event.set()
        self.assertEqual(pc.find_photo_copies(self.folder, src, event), ([], 0))

    def test_copy_search_is_bounded(self):
        for i in range(13):
            (self.folder / f"Праздник ({i}).jpg").write_bytes(self.jpeg)
        found, _ = pc.find_photo_copies(self.folder, self.path, pc.Event())
        self.assertEqual(len(found), 12)

    def test_lost_jpeg_metadata(self):
        table = self.jpeg.index(b"\xff\xdb")
        result = self.read(bytes(table) + self.jpeg[table:], False, False)
        self.assertFalse(result.partial)
        self.assertEqual(result.image.size, (512, 600))

    def test_jpeg_missing_tail_is_partial_only(self):
        before = ImageFile.LOAD_TRUNCATED_IMAGES
        data = self.jpeg[:len(self.jpeg)//2]
        with self.assertRaises(ValueError):
            self.read(data, False, False)
        result = self.read(data)
        self.assertTrue(result.partial)
        self.assertEqual(result.image.width, 512)
        self.assertEqual(before, ImageFile.LOAD_TRUNCATED_IMAGES)

    def test_embedded_is_optional(self):
        data = b"broken header" + self.jpeg + b"tail"
        with self.assertRaises(ValueError):
            self.read(data, True, False)
        result = self.read(data, False)
        self.assertTrue(result.partial)
        self.assertIn("встроенная", result.detail)

    def test_png_salvages_only_complete_rows(self):
        image = Image.new("RGBA", (30, 45), (90, 8, 30, 160))
        f = BytesIO()
        image.save(f, "PNG", compress_level=0)
        data = f.getvalue()
        for damaged in (bytes(8)+data[8:], data[:-12], data[:29]+bytes(4)+data[33:]):
            result = self.read(damaged, False)
            self.assertFalse(result.partial)
            self.assertEqual(result.image.tobytes(), image.tobytes())
        cut = data[:len(data)//2]
        with self.assertRaises(ValueError):
            self.read(cut, False)
        result = self.read(cut)
        self.assertTrue(result.partial)
        self.assertTrue(0 < result.image.height < image.height)
        self.assertEqual(result.image.tobytes(), image.crop((0, 0, image.width, result.image.height)).tobytes())

    def test_rotation_and_missing_extension(self):
        image = Image.new("RGB", (36, 12))
        exif = Image.Exif()
        exif[274] = 6
        image.save(self.path, "JPEG", exif=exif)
        output, size, result = pc.save_recovered(self.path, self.folder, True, True, lambda *args: None)
        self.assertFalse(result.partial)
        self.assertEqual(size, (12, 36))
        with Image.open(output) as photo:
            self.assertNotIn(274, photo.getexif())

    def test_empty_zero_junk_and_limits(self):
        for data in (b"", bytes(1024), b"bad", b"\xff\xd8\xff\xda" + bytes(400)):
            with self.assertRaises(ValueError):
                self.read(data)
        with patch("photo_recovery.MAX_BYTES", 10), self.assertRaisesRegex(ValueError, "128"):
            self.read(self.jpeg)
        with patch("photo_recovery.MAX_PIXELS", 10), self.assertRaisesRegex(RuntimeError, "40"):
            self.read(self.jpeg)
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_write_failure_cleans_temporary_file(self):
        self.path.write_bytes(self.jpeg)
        with patch.object(pc, "publish_file", side_effect=OSError), self.assertRaises(OSError):
            pc.save_recovered(self.path, self.folder, True, True, lambda *args: None)
        self.assertEqual(list(self.folder.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), self.jpeg)

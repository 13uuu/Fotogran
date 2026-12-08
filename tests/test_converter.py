"""Проверки ядра конвертации без запуска графического интерфейса."""
import tempfile
import unittest
from pathlib import Path
from threading import Event

from PIL import Image

from photo_converter import convert_image, scan_folder, existing_outputs


class ConverterTests(unittest.TestCase):
    def test_scan_and_preserve_relative_path(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            output = source / "output"
            output.mkdir()
            (source / "sub").mkdir()
            picture = source / "sub" / "sample.png"
            Image.new("RGB", (20, 10), "red").save(picture)
            Image.new("RGB", (20, 10), "blue").save(output / "ignored.png")
            files, errors = scan_folder(source, output, Event())
            self.assertEqual(files, [picture])
            self.assertEqual(errors, [])
            result = convert_image(picture, picture.relative_to(source), output, "JPEG")
            self.assertEqual(result, output / "sub" / "sample.jpg")
            self.assertTrue(result.is_file())
            self.assertEqual(existing_outputs(tuple(files), source, output, (".jpg",)), [result])
            second = convert_image(picture, picture.relative_to(source), output, "JPEG")
            self.assertEqual(second, output / "sub" / "sample (2).jpg")

    def test_same_format_is_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            picture = root / "sample.png"
            Image.new("RGB", (12, 8), "red").save(picture)
            self.assertIsNone(convert_image(picture, Path("sample.png"), root / "output", "PNG"))


if __name__ == "__main__":
    unittest.main()

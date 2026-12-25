"""Интеграционные тесты Tk. Без дисплея пропускаются."""
import gc
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

import photo_converter as pc


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        # Каждый тест создаёт свой Tk. Освобождаем циклические ссылки на
        # предыдущее окно в главном потоке до запуска следующих рабочих потоков.
        gc.collect()
        try:
            self.root = pc.tk.Tk()
        except pc.tk.TclError as error:
            self.skipTest(str(error))
        self.root.withdraw()
        with patch.object(pc.fotogran_updates, "installed_directory", return_value=None):
            self.app = pc.ConverterApp(self.root)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(self.close_app)
        self.folder = Path(folder.name)
        self.source = self.folder / "тест.png"
        pc.Image.new("RGB", (30, 40)).save(self.source)
        self.app.choose_source(self.folder, True)
        self.wait_for(lambda: self.app.scan_job is None and self.app.preview_loaded is not None)

    def close_app(self):
        self.app.destroy()
        self.app.aux.shutdown(wait=True, cancel_futures=True)

    def wait_for(self, condition):
        until = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), until, self.app.status.get())
            self.root.update()
            time.sleep(0.005)

    def test_can_cancel_check_before_writing(self):
        entered = Event()

        def check(files, base, out, extensions, stop):
            entered.set()
            stop.wait(3)
            return []

        with patch.object(pc, "existing_outputs", side_effect=check):
            self.app.start_button.invoke()
            self.wait_for(entered.is_set)
            self.assertTrue(self.app.cancel_button.instate(["!disabled"]))
            self.app.cancel_button.invoke()
            self.wait_for(lambda: self.app.batch is None)
        self.assertFalse(self.app.output_folder().exists())
        self.assertTrue(self.app.open_button.instate(["disabled"]))
        self.assertTrue(self.app.start_button.instate(["!disabled"]))

    def test_windows_destination_uses_native_picker_and_cancel_keeps_selection(self):
        app = self.app
        destination = self.folder / "Папка для фото"
        destination.mkdir()
        with patch.object(pc.sys, "platform", "win32"), \
                patch.object(pc, "FolderPicker") as custom, \
                patch.object(pc.filedialog, "askdirectory", side_effect=[str(destination), ""]) as pick:
            app.out_button.invoke()
            pick.assert_called_once_with(
                parent=self.root, title="Папка сохранения", initialdir=str(self.folder), mustexist=True
            )
            self.wait_for(lambda: app.scan_job is None)
            self.assertEqual(app.output_folder(), destination)
            app.out_button.invoke()
            self.assertEqual(pick.call_args.kwargs["initialdir"], str(destination))
            self.assertEqual(app.output_folder(), destination)
            custom.assert_not_called()
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        self.assertTrue((destination / "тест.jpg").is_file())
        self.assertEqual(app.result_folder, destination)

    def test_custom_destination_picker_outside_windows(self):
        with patch.object(pc.sys, "platform", "linux"), \
                patch.object(pc.filedialog, "askdirectory") as native, \
                patch.object(pc, "FolderPicker") as custom:
            custom.return_value.show.return_value = None
            self.app.out_button.invoke()
            custom.assert_called_once_with(
                self.app, "Папка сохранения", self.folder, allow_create=True
            )
            native.assert_not_called()
            self.assertIsNone(self.app.explicit_output)

    def test_open_result_folder_and_reset_on_new_destination(self):
        app = self.app
        self.assertTrue(app.open_button.instate(["disabled"]))
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        default = self.folder / pc.DEFAULT_FOLDER
        self.assertTrue((default / "тест.jpg").is_file())
        self.assertTrue(app.open_button.instate(["!disabled"]))
        with patch.object(pc, "open_folder") as show:
            app.open_button.invoke()
            show.assert_called_once_with(default)
        app.choose_source(self.source, False)
        self.assertTrue(app.open_button.instate(["disabled"]))
        custom = self.folder / "Папка с пробелами"
        custom.mkdir()
        app.explicit_output = custom
        app.update_output()
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        with patch.object(pc, "open_folder") as show:
            app.open_button.invoke()
            show.assert_called_once_with(custom)
        app.reset_output()
        self.assertTrue(app.open_button.instate(["disabled"]))

    def test_missing_folder_shows_error_without_recreating_it(self):
        app = self.app
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        output = app.output_folder()
        output.rename(self.folder / "Перемещено")
        with patch.object(pc.messagebox, "showerror") as warning:
            app.open_button.invoke()
            warning.assert_called_once()
            self.assertIn(str(output), warning.call_args.args[1])
        self.assertFalse(output.exists())

    def test_skipped_file_does_not_enable_open_button(self):
        app = self.app
        app.to_format.set("PNG")
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        self.assertEqual(app.last_report.skipped, 1)
        self.assertTrue(app.open_button.instate(["disabled"]))
        self.assertFalse(app.output_folder().exists())

    def test_duplicate_prompt_and_report_reset(self):
        app = self.app
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        self.assertEqual(app.last_report.converted, 1)
        app.show_details()
        app.choose_source(self.source, False)
        self.assertIsNone(app.last_report)
        self.assertIn("не запускалась", app.details.state.get())
        output = app.output_folder()
        with patch.object(pc.messagebox, "askokcancel", return_value=False) as prompt:
            app.start_button.invoke()
            self.wait_for(lambda: app.batch is None)
            prompt.assert_called_once()
        self.assertEqual(len(list(output.glob("*.jpg"))), 1)
        with patch.object(pc.messagebox, "askokcancel", return_value=True):
            app.start_button.invoke()
            self.wait_for(lambda: app.batch is None)
        self.assertTrue((output / "тест (2).jpg").is_file())
        self.assertEqual(app.last_report.processed, 1)


if __name__ == "__main__":
    unittest.main()

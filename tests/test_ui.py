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
        app.sheet.dismiss()
        self.wait_for(lambda: app.sheet is None)
        for accepted in (False, True):
            app.start_button.invoke()
            self.wait_for(lambda: app.sheet is not None)
            self.assertIs(app.sheet.winfo_toplevel(), self.root)
            app.sheet.dismiss(accepted)
            self.wait_for(lambda: app.batch is None)
            self.assertEqual(len(list(output.glob("*.jpg"))), 2 if accepted else 1)
        self.assertTrue((output / "тест (2).jpg").is_file())
        self.assertEqual(app.last_report.processed, 1)

    def show_app(self):
        self.app.show()
        self.wait_for(lambda: self.root.winfo_viewable() and self.root.attributes("-alpha") == 1)
        self.root.update()

    def test_print_slider_mouse_keyboard_and_dimensions(self):
        self.show_app()
        app = self.app
        slider = app.print_slider
        self.assertEqual(slider.value, 0)
        self.assertNotIn("→", app.photo_size.get())
        slider.event_generate("<Button-1>", x=slider.winfo_width()//2, y=42)
        self.assertEqual(slider.value, 25)
        self.assertIn("30 × 40  →  38 × 50", app.photo_size.get())
        slider.focus_force()
        self.root.update()
        for key, value in (("Right", 30), ("End", 50), ("Home", 0), ("space", 25)):
            slider.event_generate(f"<{key}>")
            self.assertEqual(slider.value, value)
        app.toggle_theme()
        self.wait_for(lambda: not app.cover)
        self.assertEqual(slider.value, 25)
        self.assertEqual(slider["background"], pc.LIGHT["card"])

    def test_mia_can_hide_during_work(self):
        self.show_app()
        app = self.app
        app.print_slider.set(25)
        app.to_format.set("PNG")
        started, finish = Event(), Event()
        enhance = pc.print_ai.enhance

        def slow(*args):
            started.set()
            finish.wait(5)
            return enhance(*args)

        with patch.object(pc.print_ai, "enhance", side_effect=slow):
            app.start_button.invoke()
            try:
                self.wait_for(started.is_set)
                self.assertIsInstance(app.sheet, pc.MiaProgress)
                self.assertIs(app.sheet.winfo_toplevel(), self.root)
                self.assertIsNotNone(app.mia_icon)
                app.print_slider.set(50)
                self.assertEqual(app.print_slider.value, 25)
                app.escape(None)
                self.wait_for(lambda: app.sheet is None)
                self.assertFalse(app.batch.stop.is_set())
            finally:
                finish.set()
            self.wait_for(lambda: app.batch is None)
        with pc.Image.open(app.output_folder() / self.source.name) as result:
            self.assertEqual(result.size, (38, 50))
        self.assertEqual(app.last_report.converted, 1)

    def test_mia_cancellation_and_clean_return(self):
        self.show_app()
        app = self.app
        app.print_slider.set(50)
        app.files = [self.source, self.source]
        entered, finish = Event(), Event()
        enhance = pc.print_ai.enhance

        def slow(*args):
            entered.set()
            finish.wait(5)
            return enhance(*args)

        with patch.object(pc.print_ai, "enhance", side_effect=slow):
            app.start_button.invoke()
            try:
                self.wait_for(entered.is_set)
                app.sheet.stop.invoke()
                self.assertTrue(app.batch.stop.is_set())
            finally:
                finish.set()
            self.wait_for(lambda: app.batch is None and app.sheet is None)
        self.assertEqual(app.last_report.converted, 1)
        self.assertTrue(app.last_report.stopped)
        self.assertIsNone(self.root.grab_current())
        self.assertEqual(str(app.print_slider["state"]), "normal")

    def test_fullscreen_does_not_resize_or_capture_converter(self):
        self.show_app()
        geometry = self.root.winfo_geometry()
        changes = []
        self.root.bind("<Configure>", lambda e: changes.append(e.width) if e.widget == self.root else None)
        with patch.object(pc, "window_image") as capture:
            self.app.open_viewer()
            viewer = self.app.viewer
            self.wait_for(lambda: not viewer._transition)
            self.assertEqual(viewer.winfo_width(), pc.monitor_bounds(self.root)[2])
            self.assertEqual(self.root.winfo_geometry(), geometry)
            self.assertFalse(viewer.winfo_children())
            viewer.event_generate("<Button-1>", x=0, y=0)
            self.wait_for(lambda: self.app.viewer is None)
            capture.assert_not_called()
        self.assertEqual(changes, [])
        self.assertEqual(self.root.winfo_geometry(), geometry)
        self.assertFalse(viewer.overlay.winfo_exists())

    def test_zoom_coalesces_events_and_keeps_cursor_fixed(self):
        self.show_app()
        self.app.open_viewer()
        v = self.app.viewer
        self.wait_for(lambda: not v._transition)
        x, y = v.cx+30, v.cy-45
        cx, cy = v.cx, v.cy
        v.scale_at(x, y, 1.25)
        first = v._transition
        for _ in range(4):
            v.scale_at(x, y, v.target*1.25)
            self.assertEqual(first, v._transition)
        self.root.update_idletasks()
        self.assertGreater(v.zoom, 1)
        self.wait_for(lambda: not v._transition)
        self.assertAlmostEqual(v.zoom, 1.25**5)
        self.assertAlmostEqual((v.cx-x)/v.zoom, cx-x)
        self.assertAlmostEqual((v.cy-y)/v.zoom, cy-y)
        self.wait_for(lambda: bool(v.tiles))
        tiles = set(v.tiles.values())
        v.event_generate("<Button-1>", x=int(x), y=int(y))
        v.event_generate("<B1-Motion>", x=int(x)+20, y=int(y)+10)
        self.assertTrue(tiles.intersection(v.tiles.values()))
        v.scale_at(x, y, 100)
        self.assertEqual(v.target, 16)
        v.event_generate("<Escape>")
        self.wait_for(lambda: self.app.viewer is None)

    def test_early_escape_and_reopen(self):
        self.show_app()
        self.app.open_viewer()
        self.app.viewer.dismiss()
        self.wait_for(lambda: self.app.viewer is None)
        self.app.open_viewer()
        v = self.app.viewer
        v.scale_at(v.cx, v.cy, 2)
        self.wait_for(lambda: not v._transition)
        self.assertEqual(v.zoom, 2)
        v.event_generate("<F11>")
        self.wait_for(lambda: self.app.viewer is None)

    def test_fixed_window_starts_centered(self):
        self.show_app()
        root = self.root
        self.assertEqual(root.resizable(), (False, False))
        x, y, w, h = pc.monitor_bounds(root, work=True)
        if pc.sys.platform == "win32":
            hwnd = pc.wintypes.HWND(int(str(root.wm_frame()), 0))
            rect = pc.wintypes.RECT()
            self.assertTrue(pc.ctypes.windll.user32.GetWindowRect(hwnd, pc.ctypes.byref(rect)))
            left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
            if w >= 1100 and h >= 800 and root.tk.call("tk", "scaling") < 1.4:
                self.assertEqual((root.winfo_width(), root.winfo_height()), (1020, 710))
        else:
            left, top = root.winfo_x(), root.winfo_y()
            right, bottom = left+root.winfo_width(), top+root.winfo_height()
        self.assertLessEqual(abs(left+right - (2*x+w)), 1)
        self.assertLessEqual(abs(top+bottom - (2*y+h)), 1)
        self.assertLessEqual(right, x+w)
        self.assertLessEqual(bottom, y+h)

    @unittest.skipUnless(pc.sys.platform == "win32", "Команды системной рамки Windows")
    def test_windows_maximize_disabled_and_restore_from_taskbar(self):
        self.show_app()
        root = self.root
        hwnd = pc.wintypes.HWND(int(str(root.wm_frame()), 0))
        user = pc.ctypes.windll.user32
        initial = root.winfo_geometry()
        style = user.GetWindowLongW(hwnd, -16)
        self.assertFalse(style & 0x00010000)  # WS_MAXIMIZEBOX
        self.assertTrue(style & 0x00020000)  # WS_MINIMIZEBOX
        user.SendMessageW(hwnd, 0x0112, pc.SC_MAXIMIZE, 0)
        root.update()
        self.assertEqual(root.state(), "normal")
        self.assertEqual(root.winfo_geometry(), initial)
        user.PostMessageW(hwnd, 0x0112, pc.SC_MINIMIZE, 0)
        self.wait_for(lambda: root.state() == "iconic")
        user.ShowWindow(hwnd, 9)
        self.wait_for(lambda: root.state() == "normal" and root.attributes("-alpha") == 1)
        self.assertEqual(root.winfo_geometry(), initial)


if __name__ == "__main__":
    unittest.main()

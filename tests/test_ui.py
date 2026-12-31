"""Интеграционные тесты Tk. Без дисплея пропускаются."""
import gc
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PIL import ImageChops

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
        results = destination / "Конвертация"
        with patch.object(pc.sys, "platform", "win32"), \
                patch.object(pc, "FolderPicker") as custom, \
                patch.object(pc.filedialog, "askdirectory", side_effect=[str(destination), ""]) as pick:
            app.out_button.invoke()
            pick.assert_called_once_with(
                parent=self.root, title="Папка сохранения", initialdir=str(self.folder), mustexist=True
            )
            self.wait_for(lambda: app.scan_job is None)
            self.assertEqual(app.output_folder(), results)
            self.assertEqual(app.output_text.get(), app.panel_path(results))
            self.assertFalse(results.exists())
            app.out_button.invoke()
            self.assertEqual(pick.call_args.kwargs["initialdir"], str(destination))
            self.assertEqual(app.output_folder(), results)
            custom.assert_not_called()
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        self.assertTrue((results / "тест.jpg").is_file())
        self.assertFalse((destination / "тест.jpg").exists())
        self.assertEqual(app.result_folder, results)
        self.assertEqual(app.last_report.output, results)
        app.choose_source(self.folder, True)
        self.wait_for(lambda: app.scan_job is None)
        self.assertEqual(app.files, [self.source])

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
        self.assertEqual(app.file_button["text"], "Выбрать одно фото")
        with patch.object(pc.filedialog, "askopenfilename", return_value=str(self.source)):
            app.file_button.invoke()
        self.assertFalse(app.source_is_folder)
        self.assertTrue(app.open_button.instate(["disabled"]))
        custom = self.folder / "Папка с пробелами"
        custom.mkdir()
        app.explicit_output = custom
        app.update_output()
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        with patch.object(pc, "open_folder") as show:
            app.open_button.invoke()
            show.assert_called_once_with(custom / "Конвертация")
        app.reset_output()
        self.assertEqual(app.output_folder(), default)
        self.assertTrue(app.open_button.instate(["disabled"]))

    def test_missing_folder_shows_error_without_recreating_it(self):
        self.show_app()
        app = self.app
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        output = app.output_folder()
        output.rename(self.folder / "Перемещено")
        for theme in (pc.DARK, pc.LIGHT):
            with patch.object(pc, "window_image", return_value=pc.Image.new("RGB", (1020, 710))):
                app.open_button.invoke()
            dialog = app.sheet
            self.assertIsInstance(dialog, pc.Sheet)
            self.assertIs(dialog.winfo_toplevel(), self.root)
            self.assertEqual(dialog["background"], theme["card"])
            self.assertIsNotNone(dialog.backdrop)
            self.assertEqual(dialog.layer.itemcget(dialog.title, "text"), "Не удалось открыть папку")
            panel, = dialog.winfo_children()
            message, button = panel.winfo_children()
            self.assertIn(str(output), message["text"])
            self.assertEqual(button["text"], "ОК")
            self.assertIs(self.root.grab_current(), dialog.layer)
            if app.dark:
                button.invoke()
                self.wait_for(lambda: not app.sheet)
                app.toggle_theme()
                self.wait_for(lambda: not app.cover)
            else:
                app.escape(None)
                self.wait_for(lambda: not app.sheet)
            self.assertIsNone(self.root.grab_current())
        self.assertFalse(output.exists())

    def test_same_format_can_cancel_or_choose_another_format(self):
        self.show_app()
        app = self.app
        photo = self.folder / "Портрет.JPEG"
        pc.Image.new("RGB", (50, 80)).save(photo)
        original = photo.read_bytes()
        app.choose_source(photo, False)
        self.wait_for(lambda: app.preview_loaded == photo)
        for choose in (False, True):
            app.start_button.invoke()
            self.wait_for(lambda: app.sheet)
            sheet = app.sheet
            self.assertIs(sheet.winfo_toplevel(), self.root)
            self.assertEqual(sheet.layer.itemcget(sheet.title, "text"), "Формат уже совпадает")
            panel, = sheet.winfo_children()
            note, accept, cancel = panel.winfo_children()
            self.assertIn("JPEG", note["text"])
            self.assertEqual(accept["text"], "Выбрать формат")
            self.assertEqual(cancel["text"], "Отмена")
            self.assertIsNone(app.pool)
            if choose:
                accept.invoke()
            else:
                app.escape(None)
            self.wait_for(lambda: not app.sheet)
            self.assertEqual(bool(app.menu), choose)
            self.assertIsNone(app.batch)
            self.assertTrue(app.open_button.instate(["disabled"]))
            self.assertFalse(app.output_folder().exists())
        self.wait_for(lambda: not app.menu._transition)
        app.menu.event_generate("<Down>")
        app.menu.event_generate("<Return>")
        self.wait_for(lambda: not app.menu)
        self.assertEqual(app.to_format.get(), "PNG")
        app.start_button.invoke()
        self.wait_for(lambda: app.batch is None)
        self.assertTrue((app.output_folder() / "Портрет.png").exists())
        self.assertEqual(photo.read_bytes(), original)

    def test_mixed_folder_prompts_once_before_any_write(self):
        app = self.app
        photo = self.folder / "уже.jpg"
        pc.Image.new("RGB", (32, 24)).save(photo)
        app.choose_source(self.folder, True)
        self.wait_for(lambda: app.scan_job is None)
        self.assertEqual(app.from_format.get(), pc.AUTO)
        for accept in (False, True):
            app.start_button.invoke()
            self.wait_for(lambda: app.sheet)
            panel, = app.sheet.winfo_children()
            note, proceed, cancel = panel.winfo_children()
            self.assertIn("1 из 2", note["text"])
            self.assertIn("пропущены", note["text"])
            self.assertIsNone(app.pool)
            self.assertFalse(app.output_folder().exists())
            (proceed if accept else cancel).invoke()
            self.wait_for(lambda: not app.batch and not app.sheet)
        self.assertEqual(app.last_report.converted, 1)
        self.assertEqual(app.last_report.skipped, 1)
        self.assertEqual([p.name for p in app.output_folder().iterdir()], ["тест.jpg"])

    def test_same_format_and_duplicate_share_one_ai_prompt(self):
        self.show_app()
        app = self.app
        app.to_format.set("PNG")
        app.ai_switch.set(True, welcome=True)
        self.wait_for(lambda: not app.ai_switch._transition)
        app.output_folder().mkdir()
        existing = app.output_folder() / self.source.name
        existing.write_bytes(b"keep")
        app.start_button.invoke()
        self.wait_for(lambda: app.sheet)
        self.assertNotIsInstance(app.sheet, pc.MiaProgress)
        panel, = app.sheet.winfo_children()
        note, proceed, _ = panel.winfo_children()
        self.assertIn("уже в формате PNG", note["text"])
        self.assertIn(existing.name, note["text"])
        self.assertIsNone(app.pool)
        proceed.invoke()
        self.wait_for(lambda: isinstance(app.sheet, pc.MiaProgress))
        self.wait_for(lambda: not app.sheet and not app.batch)
        self.assertEqual(existing.read_bytes(), b"keep")
        self.assertTrue(existing.with_name("тест (2).png").is_file())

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

    def test_theme_uses_real_frames_and_keeps_preview(self):
        self.show_app()
        app = self.app
        preview = app.preview_photo
        size = self.root.winfo_width(), self.root.winfo_height()
        before = pc.Image.new("RGB", size, "#131526")
        after = pc.Image.new("RGB", size, "#f5eee4")
        button = app.theme_button
        x = button.winfo_rootx() - self.root.winfo_rootx() + button.winfo_width()//2
        y = button.winfo_rooty() - self.root.winfo_rooty() + button.winfo_height()//2
        with patch.object(pc, "window_image", side_effect=[before, after]) as grab, \
                patch.object(pc.tk, "Toplevel", side_effect=AssertionError("Лишнее окно")), \
                patch.object(app, "apply_theme", wraps=app.apply_theme) as apply:
            button.invoke()
            cover = app.cover
            self.assertIsNotNone(cover)
            for _ in range(3):
                self.root.update()
                button.invoke()
                self.assertIs(app.cover, cover)
            self.wait_for(lambda: not app.cover)
            self.assertFalse(app.dark)
            apply.assert_called_once_with()
            self.assertEqual(grab.call_count, 1 if pc.sys.platform == "win32" else 2)
        self.assertIs(app.preview_photo, preview)
        self.assertEqual(button.winfo_rootx() - self.root.winfo_rootx() + button.winfo_width()//2, x)
        self.assertIsNone(self.root.grab_current())
        mask = pc.wave_mask(size, x, y, 0.5)
        self.assertEqual(mask.getpixel((x, y)), 255)
        self.assertEqual(mask.getpixel((0, size[1]-1)), 0)
        with patch.object(pc, "window_image", return_value=None):
            app.toggle_theme()
        self.assertIsNone(app.cover)
        self.assertTrue(app.dark)
        self.assertIs(app.preview_photo, preview)

    def test_long_paths_keep_controls_inside_card(self):
        self.show_app()
        app = self.app
        card = app.start_button.master.master
        for button in (app.file_button, app.folder_button):
            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
        initial_y = app.start_button.winfo_rooty()
        app.explicit_output = self.folder / ("Ш"*65 + " Конвертация")
        app.choose_source(self.folder / ("W"*64 + ".jpg"), False)
        self.root.update()
        for value in (app.output_text.get(), app.source_text.get()):
            self.assertLessEqual(len(value.splitlines()), 2)
            for line in value.splitlines():
                self.assertLessEqual(app.path_font.measure(line), 248)
        self.assertTrue(app.source_text.get().endswith(".jpg"))
        self.assertEqual(initial_y, app.start_button.winfo_rooty())
        bottom = card.winfo_rooty() + card.winfo_height()
        for button in (app.start_button, app.cancel_button):
            self.assertGreaterEqual(bottom-button.winfo_rooty()-button.winfo_height(), 12)

    def test_restoration_preview_matches_batch_and_resets(self):
        self.show_app()
        app = self.app
        path = self.folder / "портрет.png"
        pc.Image.linear_gradient("L").rotate(30).convert("RGB").save(path)
        app.choose_source(path, False)
        self.wait_for(lambda: app.preview_loaded == path)
        self.assertFalse(app.restore_button.winfo_ismapped())
        app.ai_switch.set(True)
        self.wait_for(lambda: app.restore_button.winfo_ismapped() and not app.ai_switch._transition)
        app.restore_button.invoke()
        self.assertTrue(app.restore)
        self.assertIsNone(app.preview_job)
        app.ai_preview_button.invoke()
        app.sheet.started -= 3
        self.wait_for(lambda: not app.sheet)
        self.assertTrue(app.show_ai)
        self.assertNotEqual(app.preview_data.tobytes(), app.original_preview.tobytes())
        app.to_format.set("BMP")
        app.start_button.invoke()
        self.wait_for(lambda: isinstance(app.sheet, pc.MiaProgress))
        app.sheet.started -= 3
        self.wait_for(lambda: not app.batch and not app.sheet)
        with pc.Image.open(app.output_folder() / "портрет.bmp") as result:
            self.assertEqual(app.preview_data.tobytes(), result.tobytes())
        app.restore_button.invoke()
        self.assertFalse(app.show_ai)
        self.assertIsNone(app.ai_preview)
        app.restore_button.invoke()
        app.ai_switch.set(False)
        self.wait_for(lambda: not app.restore_button.winfo_ismapped())
        self.assertFalse(app.restore)

    def test_explicit_ai_preview_and_compare_without_saving(self):
        self.show_app()
        app = self.app
        switch = app.ai_switch
        self.assertFalse(switch.enabled)
        self.assertNotIn("→", app.photo_size.get())
        button = app.ai_preview_button
        self.assertFalse(button.winfo_ismapped())
        switch.event_generate("<Button-1>", x=200, y=18)
        self.wait_for(lambda: button.winfo_ismapped() and not switch._transition)
        self.assertIsNone(app.sheet)
        self.assertIsNone(app.preview_job)
        self.assertEqual(button["text"], "Предпросмотр с ИИ")
        self.assertLess(app.preview_heading.winfo_x()+app.preview_heading.winfo_width(), button.winfo_x())
        button.invoke()
        self.wait_for(lambda: isinstance(app.sheet, pc.MiaProgress))
        started = app.sheet.started
        self.assertIsNone(switch.burst)
        self.assertEqual(app.sheet.caption["text"], "Хм... Думаю что можно тут сделать.....")
        app.escape(None)
        self.assertFalse(app.sheet.closing)
        self.wait_for(lambda: not app.sheet)
        self.assertGreaterEqual(time.monotonic() - started, 3.0)
        self.assertEqual(app.preview_data.size, (30, 40))
        self.assertTrue(app.show_ai)
        self.assertEqual(button["text"], "Показать оригинал")
        bbox = app.canvas.bbox("picture")
        with patch.object(pc.print_ai, "enhance", side_effect=AssertionError):
            button.invoke()
            self.assertEqual(app.preview_data.size, (30, 40))
            self.assertEqual(app.canvas.bbox("picture"), bbox)
            button.invoke()
            self.assertIs(app.preview_data, app.ai_preview)
            self.assertIsNone(app.sheet)
            self.assertIsNone(app.preview_job)
        self.assertEqual(app.photo_size.get(), ".png · 30 × 40 пикс.")
        self.assertFalse(app.output_folder().exists())
        app.toggle_theme()
        self.wait_for(lambda: not app.cover)
        self.assertTrue(switch.enabled)
        self.assertEqual(switch["background"], pc.LIGHT["card"])
        switch.focus_force()
        self.root.update()
        switch.event_generate("<space>")
        self.wait_for(lambda: not switch.enabled and app.preview_data and app.preview_data.size == (30, 40))
        self.assertNotIn("→", app.photo_size.get())
        self.assertIsNone(app.ai_preview)
        self.assertFalse(button.winfo_ismapped())

    def check_sticker(self, name):
        art = self.app.sheet.art
        self.assertEqual(Path(art.frames.filename).name, name)
        start = art.frames.tell()
        first = pc.ImageTk.getimage(art.picture)
        self.wait_for(lambda: (art.frames.tell() - start) % art.frames.n_frames >= 4)
        self.assertTrue(ImageChops.difference(pc.ImageTk.getimage(art.picture), first).getbbox(alpha_only=False))
        return art

    def test_recovery_sheet_runs_separately_and_reports_failure(self):
        self.show_app()
        app = self.app
        app.recovery_button.invoke()
        warning = app.sheet
        self.assertNotIsInstance(warning, pc.RecoverySheet)
        message, accept, cancel = warning.winfo_children()[0].winfo_children()
        self.assertIn("Не все фотографии", message["text"])
        self.assertIn("ошибки", message["text"])
        self.assertEqual(accept["text"], "Продолжить")
        cancel.invoke()
        self.wait_for(lambda: app.sheet is None)
        app.recovery_button.invoke()
        app.sheet.winfo_children()[0].winfo_children()[1].invoke()
        self.wait_for(lambda: isinstance(app.sheet, pc.RecoverySheet))
        sheet = app.sheet
        self.assertTrue(sheet.start.instate(["disabled"]))
        target = self.folder / "Копии"
        with patch.object(pc.filedialog, "askopenfilename", return_value=str(self.source)), \
                patch.object(pc.filedialog, "askdirectory", return_value=str(target)):
            sheet.choose.invoke()
            sheet.destination.invoke()
            sheet.sample.invoke()
            self.assertIsNone(sheet.reference)
        sample = self.folder / "Камера.jpg"
        with patch.object(pc.filedialog, "askopenfilename", return_value=str(sample)):
            sheet.sample.invoke()
        self.assertEqual(sheet.reference, sample)
        sheet.sample.invoke()
        self.assertIsNone(sheet.reference)
        sheet.start.invoke()
        sheet.dismiss()
        self.assertFalse(sheet.closing)
        self.check_sticker("doctor.webp")
        self.wait_for(lambda: sheet.job is None)
        self.assertEqual(sheet.result.parent, target)
        self.assertTrue(sheet.result.is_file())
        self.assertIsNotNone(sheet.picture)
        sheet.form()
        self.assertTrue(sheet.start.instate(["disabled"]))
        broken = self.folder / "Пусто.jpg"
        broken.write_bytes(bytes(1024))
        with patch.object(pc.filedialog, "askopenfilename", return_value=str(broken)):
            sheet.choose.invoke()
        sheet.start.invoke()
        self.wait_for(lambda: sheet.job is None)
        self.assertIsNone(sheet.result)
        sheet.copy_button.invoke()
        copied = self.root.clipboard_get()
        self.assertIn("Байт=1024", copied)
        self.assertNotIn(broken.name, copied)
        self.assertNotIn(str(self.folder), copied)
        with patch.object(pc.filedialog, "askdirectory", return_value=""):
            sheet.find_button.invoke()
        self.assertIsNone(sheet.job)
        copy = self.folder / "Пусто (1).png"
        copy.write_bytes(self.source.read_bytes())
        with patch.object(pc.filedialog, "askdirectory", return_value=str(self.folder)):
            sheet.find_button.invoke()
        self.wait_for(lambda: sheet.job is None)
        self.assertEqual(sheet.matches[0][0], copy)
        self.assertIsNotNone(sheet.picture)
        self.assertIsNone(sheet.result)
        self.assertEqual(len(list(target.iterdir())), 1)
        names = str(sheet.partial), str(sheet.embedded)
        sheet.dismiss()
        self.wait_for(lambda: app.sheet is None)
        for name in names:
            self.assertFalse(self.root.tk.call("info", "exists", name))
        self.assertTrue(app.start_button.instate(["!disabled"]))

    def test_sticker_loop_and_cleanup(self):
        self.show_app()
        app = self.app
        pc.MiaWelcome(app)
        art = self.check_sticker("welcome.webp")
        self.assertEqual(art.frames.n_frames, 200)
        self.assertAlmostEqual(art.delay, 0.02)
        # Перейти через границу цикла без ожидания четырёх секунд.
        art.started = time.monotonic() - (art.frames.n_frames - 8)*art.delay
        self.wait_for(lambda: art.frames.tell() > 185)
        self.wait_for(lambda: art.frames.tell() < 15)
        app.escape(None)
        self.wait_for(lambda: not app.sheet)
        self.assertIsNone(art.timer)
        self.assertFalse(app.ai_switch.enabled)
        self.assertIsNone(app.ai_switch.burst)
        self.assertIsNone(self.root.grab_current())

    def test_sticker_missing_still_allows_welcome(self):
        self.show_app()
        with patch.object(pc.Image, "open", side_effect=FileNotFoundError):
            pc.MiaWelcome(self.app)
        self.assertIsNone(self.app.sheet.art.timer)
        self.app.sheet.start.invoke()
        self.wait_for(lambda: not self.app.sheet and self.app.ai_switch.enabled)

    def test_welcome_enables_auto_without_starting_a_batch(self):
        app = self.app
        app.install_directory = self.folder
        with patch.object(pc.fotogran_updates, "take_mia_welcome", return_value=True) as take:
            self.show_app()
            self.wait_for(lambda: app.sheet)
            take.assert_called_once_with(pc.APP_VERSION)
        self.assertIsInstance(app.sheet, pc.MiaWelcome)
        self.check_sticker("welcome.webp")
        self.assertEqual(app.sheet.start["text"], "Поехали!")
        app.sheet.start.invoke()
        self.wait_for(lambda: not app.sheet and app.ai_switch.burst is not None)
        self.assertEqual(app.preview_data.size, (30, 40))
        self.assertIsNone(app.preview_job)
        self.assertIsNone(app.batch)
        self.assertFalse(app.output_folder().exists())
        self.assertIsNotNone(app.ai_switch.burst)
        self.wait_for(lambda: app.ai_switch.burst is None)
        self.assertTrue(app.ai_switch.enabled)

    def test_burst_passes_click_to_switch(self):
        self.show_app()
        switch = self.app.ai_switch
        switch.set(True, welcome=True)
        self.wait_for(lambda: switch.burst and switch.burst.winfo_ismapped())
        layer = switch.burst
        layer.event_generate("<ButtonPress-1>", x=layer.winfo_width()//2, y=layer.winfo_height()//2)
        self.root.update()
        self.assertIsNone(switch.burst)
        self.assertFalse(switch.enabled)

    def test_ai_waits_for_a_readable_photo(self):
        self.show_app()
        app = self.app
        empty = self.folder / "empty"
        empty.mkdir()
        app.choose_source(empty, True)
        self.wait_for(lambda: app.scan_job is None)
        app.ai_switch.set(True)
        self.wait_for(lambda: not app.ai_switch._transition)
        self.assertTrue(app.ai_switch.enabled)
        self.assertIsNone(app.sheet)
        self.assertIsNone(app.preview_job)
        app.choose_source(empty, True)
        self.assertIsNone(app.sheet)
        self.wait_for(lambda: app.scan_job is None)
        self.assertIsNone(app.sheet)
        broken = self.folder / "broken.jpg"
        broken.write_bytes(b"not a photo")
        app.choose_source(broken, False)
        self.wait_for(lambda: app.preview_job is None)
        self.assertIsNone(app.sheet)
        self.assertIn("Не удалось", app.preview_text)
        self.assertIsNone(self.root.grab_current())
        app.choose_source(self.source, False)
        self.wait_for(lambda: app.preview_loaded == self.source)
        self.assertIsNone(app.sheet)
        self.assertEqual(app.preview_data.size, (30, 40))
        self.wait_for(app.ai_preview_button.winfo_ismapped)

    def test_folder_enhances_only_on_request_and_clears_comparison(self):
        self.show_app()
        app = self.app
        other = self.folder / "я.png"
        pc.Image.new("RGB", (80, 60), "red").save(other)
        with patch.object(pc.print_ai, "enhance", wraps=pc.print_ai.enhance) as enhance:
            app.ai_switch.set(True)
            app.choose_source(self.folder, True)
            self.wait_for(lambda: app.preview_loaded == self.source)
            app.next_button.invoke()
            self.wait_for(lambda: app.preview_loaded == other)
            self.assertEqual(app.preview_data.size, (80, 60))
            self.assertIsNone(app.sheet)
            enhance.assert_not_called()
            app.ai_preview_button.invoke()
            self.assertIsInstance(app.sheet, pc.MiaProgress)
            app.sheet.started -= 3
            self.wait_for(lambda: not app.sheet)
            self.assertEqual(app.preview_data.size, (80, 60))
            self.assertEqual(enhance.call_count, 1)
            app.prev_button.invoke()
            self.wait_for(lambda: app.preview_loaded == self.source)
            self.assertIsNone(app.ai_preview)
            self.assertFalse(app.show_ai)
            self.assertEqual(app.preview_data.size, (30, 40))
            app.next_button.invoke()
            self.wait_for(lambda: app.preview_loaded == other)
            self.assertEqual(app.preview_data.size, (80, 60))
            self.assertIsNone(app.sheet)
            self.assertFalse(app.output_folder().exists())
            app.reset_output()
            self.wait_for(lambda: app.scan_job is None and app.preview_job is None)
            self.assertEqual(enhance.call_count, 1)

    def test_fullscreen_respects_explicit_preview_and_reuses_result(self):
        self.show_app()
        app = self.app
        wide = self.folder / "wide.png"
        pc.Image.new("RGB", (1600, 100), "teal").save(wide)
        app.ai_switch.set(True)
        with patch.object(pc.print_ai, "enhance", wraps=pc.print_ai.enhance) as enhance:
            app.choose_source(wide, False)
            self.wait_for(lambda: app.preview_loaded == wide)
            app.open_viewer()
            self.wait_for(lambda: app.viewer.job is None)
            self.assertEqual(app.viewer.image.size, (1600, 100))
            app.escape(None)
            self.wait_for(lambda: app.viewer is None)
            enhance.assert_not_called()
            app.ai_preview_button.invoke()
            app.sheet.started -= 3
            self.wait_for(lambda: not app.sheet)
            app.open_viewer()
            self.assertIsNone(app.viewer.job)
            self.assertEqual(app.viewer.image.size, (1600, 100))
            view = app.viewer
            self.wait_for(lambda: not view._transition)
            view.scale_at(470, 450, 2)
            self.wait_for(lambda: not view._transition)
            position = view.cx, view.cy, view.zoom
            view.compare_button.invoke()
            self.wait_for(lambda: view.job is None)
            self.assertIs(view.image, view.original)
            self.assertEqual(view.image.size, (1600, 100))
            view.focus_force()
            view.event_generate("<KeyRelease-space>")
            self.wait_for(lambda: view.image is app.ai_preview)
            self.assertEqual((view.cx, view.cy, view.zoom), position)
            self.assertEqual(enhance.call_count, 1)
            app.escape(None)
            self.wait_for(lambda: app.viewer is None)

    def test_failed_ai_preview_keeps_original_and_allows_retry(self):
        self.show_app()
        app = self.app
        app.ai_switch.set(True)
        original = app.preview_data
        with patch.object(pc.print_ai, "enhance", side_effect=OSError("bad model")):
            app.ai_preview_button.invoke()
            app.sheet.started -= 3
            self.wait_for(lambda: not app.sheet)
        self.assertIs(app.preview_data, original)
        self.assertIn("Не удалось", app.preview_heading["text"])
        app.ai_preview_button.invoke()
        app.sheet.started -= 3
        self.wait_for(lambda: not app.sheet)
        self.assertTrue(app.show_ai)

    def test_stale_preview_cannot_open_mia(self):
        self.show_app()
        app = self.app
        entered, finish = Event(), Event()
        decode = pc.preview_image

        def slow(*args, **kwargs):
            entered.set()
            finish.wait(5)
            return decode(*args, **kwargs)

        with patch.object(pc, "preview_image", side_effect=slow):
            app.ai_switch.set(True)
            app.update_preview()
            try:
                self.wait_for(entered.is_set)
                self.assertIsNone(app.sheet)
                old_job = app.preview_job[1]
                app.files.clear()
                app.update_preview()
            finally:
                finish.set()
            self.wait_for(old_job.done)
            poll = app.poll_id
            self.wait_for(lambda: app.poll_id != poll)
            self.assertIsNone(app.sheet)
            self.assertIsNone(app.preview_data)

    def test_ai_waits_for_duplicate_confirmation_before_showing_mia(self):
        self.show_app()
        app = self.app
        app.ai_switch.set(True, welcome=True)
        self.wait_for(lambda: not app.ai_switch._transition)
        app.output_folder().mkdir()
        path = app.output_folder() / "тест.jpg"
        path.write_bytes(b"existing photo")
        app.start()
        self.wait_for(lambda: app.sheet)
        self.assertNotIsInstance(app.sheet, pc.MiaProgress)
        self.assertIsNone(app.pool)
        app.sheet.dismiss(True)
        self.wait_for(lambda: isinstance(app.sheet, pc.MiaProgress))
        self.wait_for(lambda: not app.sheet and not app.batch)
        self.assertEqual(path.read_bytes(), b"existing photo")
        self.assertTrue(path.with_name("тест (2).jpg").is_file())
        self.assertIsNone(self.root.grab_current())

    def test_mia_stays_until_conversion_finishes(self):
        self.show_app()
        app = self.app
        app.ai_switch.set(True, welcome=True)
        self.wait_for(lambda: not app.ai_switch._transition)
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
                self.wait_for(lambda: app.sheet)
                self.assertNotIsInstance(app.sheet, pc.MiaProgress)
                self.assertFalse(started.is_set())
                app.sheet.dismiss(True)
                self.wait_for(started.is_set)
                self.assertIsInstance(app.sheet, pc.MiaProgress)
                self.assertIs(app.sheet.winfo_toplevel(), self.root)
                sheet = app.sheet
                art = self.check_sticker("thinking.webp")
                sheet.started -= 4
                sheet.tick()
                self.assertFalse(sheet.closing)
                app.ai_switch.set(False)
                self.assertTrue(app.ai_switch.enabled)
                app.escape(None)
                app.close()
                self.assertFalse(sheet.closing)
                self.assertIs(self.root.grab_current(), sheet.layer)
                self.assertFalse(app.batch.stop.is_set())
            finally:
                finish.set()
            self.wait_for(lambda: app.batch is None and app.sheet is None)
        self.assertIsNone(art.timer)
        with pc.Image.open(app.output_folder() / self.source.name) as result:
            self.assertEqual(result.size, (30, 40))
        self.assertEqual(app.last_report.converted, 1)

    def test_mia_cancellation_and_clean_return(self):
        self.show_app()
        app = self.app
        app.ai_switch.set(True, welcome=True)
        self.wait_for(lambda: not app.ai_switch._transition)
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
        self.assertEqual(str(app.ai_switch["state"]), "normal")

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
        before = v.cx, v.cy
        with patch.object(v, "draw_tiles", wraps=v.draw_tiles) as paint:
            for i in range(1, 11):
                v.event_generate("<B1-Motion>", x=int(x)+2*i, y=int(y)+i)
            self.root.update_idletasks()
            self.assertEqual(paint.call_count, 1)
        self.assertAlmostEqual(v.cx, before[0]+20)
        self.assertAlmostEqual(v.cy, before[1]+10)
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

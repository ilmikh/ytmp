import io
import unittest
from unittest.mock import patch

import questionary
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from ytmp.cli import FORMATS
from ytmp.ui import DownloadProgress, select_format


class MenuTests(unittest.TestCase):
    def test_real_arrow_keys_and_enter_select_expected_format(self):
        original = questionary.select
        for keys, expected in (("\r", "best"), ("\x1b[B\r", "1080p"),
                               ("\x1b[B\x1b[B\r", "mp3"), ("\x1b[B\x1b[A\r", "best")):
            with self.subTest(keys=repr(keys)), create_pipe_input() as keyboard:
                keyboard.send_text(keys)
                def menu(*args, **kwargs):
                    return original(*args, **kwargs, input=keyboard, output=DummyOutput())
                with patch("sys.stdin.isatty", return_value=True), \
                        patch("sys.stdout.isatty", return_value=True), \
                        patch("ytmp.ui.questionary.select", side_effect=menu), \
                        patch("builtins.print"):
                    self.assertEqual(select_format(FORMATS), expected)

    def test_arrow_menu_returns_format_value(self):
        with patch("sys.stdin.isatty", return_value=True), \
                patch("sys.stdout.isatty", return_value=True), \
                patch("ytmp.ui.questionary.select") as menu, \
                patch("builtins.print"):
            menu.return_value.unsafe_ask.return_value = "mp3"
            self.assertEqual(select_format(FORMATS), "mp3")
        options = menu.call_args.kwargs
        self.assertFalse(options["use_shortcuts"])
        self.assertEqual([choice.value for choice in options["choices"]], list(FORMATS))

    def test_cancel_is_not_a_default_selection(self):
        with patch("sys.stdin.isatty", return_value=True), \
                patch("sys.stdout.isatty", return_value=True), \
                patch("ytmp.ui.questionary.select") as menu, \
                patch("builtins.print"):
            menu.return_value.unsafe_ask.return_value = None
            with self.assertRaises(KeyboardInterrupt):
                select_format(FORMATS)


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        self.display = DownloadProgress(Console(file=self.output, force_terminal=False))

    def test_stream_switch_does_not_double_count_and_clears_old_total(self):
        self.display.on_download({"status": "downloading", "filename": "video", "downloaded_bytes": 40,
                                  "total_bytes": 100, "info_dict": {"acodec": "none"}})
        self.display.on_download({"status": "downloading", "filename": "video", "downloaded_bytes": 30,
                                  "total_bytes": 100})  # Retry does not count the same bytes twice.
        self.display.on_download({"status": "finished", "filename": "video", "downloaded_bytes": 100})
        self.display.on_download({"status": "downloading", "filename": "audio", "downloaded_bytes": 20,
                                  "info_dict": {"vcodec": "none"}})
        task = self.display.progress.tasks[0]
        self.assertEqual(self.display.downloaded, 120)
        self.assertEqual(task.description, "Аудио")
        self.assertIsNone(task.total)
        self.assertEqual(task.completed, 20)

    def test_unknown_and_estimated_size_and_processing(self):
        self.display.on_download({"status": "downloading", "downloaded_bytes": 25})
        self.assertIsNone(self.display.progress.tasks[0].total)
        self.display.on_download({"status": "downloading", "downloaded_bytes": 40, "total_bytes_estimate": 100})
        self.assertEqual(self.display.progress.tasks[0].total, 100)
        self.display.on_download({"status": "finished", "downloaded_bytes": 90})
        self.display.on_postprocess({"status": "started"})
        self.assertEqual(self.display.progress.tasks[0].description, "Обработка файла")
        self.assertEqual(self.display.downloaded, 90)

    def test_redirected_output_has_no_redraws(self):
        with self.display:
            self.display.on_download({"status": "downloading", "downloaded_bytes": 10, "total_bytes": 100})
        self.assertEqual(self.output.getvalue(), "")

    def test_invalid_progress_data_does_not_crash_or_corrupt_counter(self):
        for value in (None, "NA", -1, float("nan"), float("inf")):
            self.display.on_download({"status": "downloading", "downloaded_bytes": value, "total_bytes": value})
        self.assertEqual(self.display.downloaded, 0)


if __name__ == "__main__":
    unittest.main()

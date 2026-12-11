"""User scenarios with temporary settings and no connection to YouTube."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ytmp import cli


URL = "https://www.youtube.com/watch?v=BaW_jenozKc"
SECOND_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.settings = self.root / "config" / "ytmp" / "config.json"
        self.config_patch = patch.object(cli, "config_path", return_value=self.settings)
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.enterContext(patch("ytmp.logs.log_path", return_value=self.root / "logs" / "ytmp.log"))
        self.enterContext(patch.object(cli, "log_path", return_value=self.root / "logs" / "ytmp.log"))
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.stdout))
        self.enterContext(contextlib.redirect_stderr(self.stderr))

    def test_default_folder_persists_and_output_override_is_temporary(self):
        folder = self.root / "saved videos"
        override = self.root / "one time"
        self.assertEqual(cli.main(["--set-default-dir", str(folder)]), 0)
        self.assertTrue(folder.is_dir())
        self.assertEqual(json.loads(self.settings.read_text())["download_dir"], str(folder))
        with patch.object(cli, "download", return_value=0) as download:
            self.assertEqual(cli.main([URL, "-f", "mp3", "-o", str(override)]), 0)
            download.assert_called_once_with([URL], override, "mp3")
        with patch.object(cli, "download", return_value=0) as download:
            self.assertEqual(cli.main([URL, "-f", "best"]), 0)
            download.assert_called_once_with([URL], folder, "best")

    def test_interactive_link_and_format_reprompt(self):
        with patch("builtins.input", side_effect=["bad link", URL]), \
                patch.object(cli, "select_format", return_value="1080p"), \
                patch.object(cli, "download", return_value=0) as download:
            self.assertEqual(cli.main([]), 0)
        self.assertEqual(download.call_args.args[0], [URL])
        self.assertEqual(download.call_args.args[2], "1080p")

    def test_batch_handles_bom_comments_duplicates_and_one_format_prompt(self):
        path = self.root / "links.txt"
        path.write_text("\ufeff# список\n\nhttps://youtu.be/BaW_jenozKc\n"
                        + URL + "&list=PL123\n" + SECOND_URL + "\n", encoding="utf-8")
        with patch.object(cli, "select_format", return_value="mp3") as prompt, \
                patch.object(cli, "download", return_value=0) as download:
            self.assertEqual(cli.main(["-i", str(path)]), 0)
        prompt.assert_called_once()
        self.assertEqual(download.call_args.args[0], [URL, SECOND_URL])
        self.assertEqual(download.call_args.args[2], "mp3")

    def test_bad_batch_line_stops_before_download(self):
        path = self.root / "links.txt"
        path.write_text(URL + "\nhttps://example.com/video\n")
        with patch.object(cli, "download") as download:
            self.assertEqual(cli.main(["-i", str(path), "-f", "best"]), 1)
        download.assert_not_called()
        self.assertIn("строка 2", self.stderr.getvalue())

    def test_missing_empty_and_non_utf8_files(self):
        path = self.root / "links.txt"
        self.assertEqual(cli.main(["-i", str(path), "-f", "best"]), 1)
        path.write_text("# empty\n\n")
        self.assertEqual(cli.main(["-i", str(path), "-f", "best"]), 1)
        path.write_bytes(b"\xff")
        self.assertEqual(cli.main(["-i", str(path), "-f", "best"]), 1)

    def test_corrupt_config_can_be_reset_without_deleting_downloads(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{")
        video = self.root / "keep.mp4"
        video.write_bytes(b"keep")
        self.assertEqual(cli.main(["--show-config"]), 1)
        self.assertEqual(cli.main(["--reset-config"]), 0)
        self.assertFalse(self.settings.exists())
        self.assertTrue(video.exists())
        self.assertEqual(cli.main(["--show-config"]), 0)

    def test_invalid_config_shapes(self):
        self.settings.parent.mkdir(parents=True)
        for value in ([], None, {"download_dir": None}, {"download_dir": ""}):
            self.settings.write_text(json.dumps(value))
            self.assertEqual(cli.main(["--show-config"]), 1)

    def test_rejects_conflicting_arguments(self):
        for arguments in ([URL, "-i", "links.txt"], ["--check", URL],
                          ["--show-config", "-f", "mp3"], ["--reset-config", "-o", "."]):
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit) as exc:
                cli.main(arguments)
            self.assertEqual(exc.exception.code, 2)

    def test_eof_and_interrupt_have_clean_exit_codes(self):
        with patch("builtins.input", side_effect=EOFError):
            self.assertEqual(cli.main([]), 2)
        with patch("builtins.input", side_effect=KeyboardInterrupt):
            self.assertEqual(cli.main([]), 130)

    def test_file_cannot_be_output_directory(self):
        path = self.root / "file"
        path.touch()
        self.assertEqual(cli.main([URL, "-f", "best", "-o", str(path)]), 1)

    def test_batch_continues_after_failure_and_returns_nonzero(self):
        runtime = ("deno", "/fake/deno")
        with patch.object(cli, "dependency_problems", return_value=[]), \
                patch.object(cli, "find_runtime", return_value=runtime), \
                patch.object(cli, "download_one", side_effect=[1, 0]) as run:
            result = cli.download([URL, SECOND_URL], self.root / "downloads", "best")
        self.assertEqual(result, 1)
        self.assertEqual(run.call_count, 2)
        self.assertIn("1/2", self.stdout.getvalue())

    def test_interrupted_child_stops_batch(self):
        with patch.object(cli, "dependency_problems", return_value=[]), \
                patch.object(cli, "find_runtime", return_value=("deno", "/fake/deno")), \
                patch.object(cli, "download_one", side_effect=KeyboardInterrupt) as run:
            with self.assertRaises(KeyboardInterrupt):
                cli.download([URL, SECOND_URL], self.root, "mp3")
        self.assertEqual(run.call_count, 1)

    def test_noninteractive_menu_explains_format_flag(self):
        with patch("sys.stdin.isatty", return_value=False):
            self.assertEqual(cli.main([URL]), 1)
        self.assertIn("--format", self.stderr.getvalue())

    def test_show_log_works_without_reading_config_or_creating_file(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{")
        self.assertEqual(cli.main(["--show-log"]), 0)
        self.assertIn(str(self.root / "logs" / "ytmp.log"), self.stdout.getvalue())
        self.assertFalse((self.root / "logs").exists())

    def test_backend_details_and_errors_go_to_log_only(self):
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError

        with cli.download_logger() as logger:
            def fail(urls):
                logger.debug("Extractor diagnostic only for the file")
                logger.warning("Detailed warning only for the file")
                raise DownloadError("Detailed failure only for the file")
            with patch.object(YoutubeDL, "download", side_effect=fail):
                result = cli.download_one(URL, self.root, "mp3", ("node", "/fake/node"), logger)
        self.assertEqual(result, 1)
        terminal = self.stdout.getvalue() + self.stderr.getvalue()
        self.assertNotIn("only for the file", terminal)
        self.assertIn("Подробности", terminal)
        log = (self.root / "logs" / "ytmp.log").read_text(encoding="utf-8")
        for message in ("Extractor diagnostic", "Detailed warning", "Detailed failure"):
            self.assertIn(message, log)

    def test_missing_components_explained_before_creating_folder(self):
        output = self.root / "unused"
        with patch.object(cli, "dependency_problems", return_value=["Не найден ffmpeg"]):
            with self.assertRaisesRegex(cli.UserError, "ffmpeg"):
                cli.download([URL], output, "best")
        self.assertFalse(output.exists())

    def test_runtime_uses_supported_node_if_deno_is_too_old(self):
        def version(command, **kwargs):
            text = "deno 1.0.0\n" if "deno" in command[0] else "v22.1.0\n"
            return subprocess.CompletedProcess(command, 0, stdout=text)
        with patch.object(cli.shutil, "which", side_effect=lambda name: "/bin/" + name), \
                patch.object(cli.subprocess, "run", side_effect=version):
            self.assertEqual(cli.find_runtime(), ("node", "/bin/node"))


class UrlTests(unittest.TestCase):
    def test_supported_urls_and_playlist_removal(self):
        for value in (URL, "https://youtu.be/BaW_jenozKc?t=4", URL + "&list=abc",
                      "https://m.youtube.com/shorts/BaW_jenozKc",
                      "https://www.youtube.com/live/BaW_jenozKc?si=abc",
                      "https://www.youtube.com/embed/BaW_jenozKc"):
            with self.subTest(value=value):
                self.assertEqual(cli.validate_url(value), URL)

    def test_invalid_urls(self):
        for value in ("", "--help", "file:///tmp/video.mp4", "https://notyoutube.com/watch?v=BaW_jenozKc",
                      "https://youtube.com.evil.test/watch?v=BaW_jenozKc",
                      "https://youtube.com/playlist?list=abc", "https://youtu.be/short",
                      "https://user:password@youtube.com/watch?v=BaW_jenozKc",
                      "https://youtube.com:bad/watch?v=BaW_jenozKc", "https://[bad"):
            with self.subTest(value=value), self.assertRaises(cli.UserError):
                cli.validate_url(value)


class YtDlpIntegrationTests(unittest.TestCase):
    """Exercise the real yt-dlp argument parser and format selector offline."""

    def test_real_format_selection_preserves_quality_and_fullhd_limit(self):
        from yt_dlp import YoutubeDL, parse_options

        formats = [
            {"format_id": "audio", "url": "https://example.com/a.m4a", "ext": "m4a",
             "acodec": "mp4a.40.2", "vcodec": "none", "abr": 128},
            *[{"format_id": str(height), "url": f"https://example.com/{height}.webm",
               "ext": "webm", "vcodec": "vp9", "acodec": "none", "height": height,
               "width": height * 16 // 9, "fps": 30} for height in (720, 1080, 2160)],
        ]
        for mode, expected in (("best", "2160+audio"), ("1080p", "1080+audio"), ("mp3", "audio")):
            with self.subTest(mode=mode):
                command = cli.build_command(URL, Path("folder with spaces"), mode, ("node", "/fake/node"))
                options = parse_options(command[3:]).ydl_opts
                options.update({"quiet": True, "skip_download": True})
                with YoutubeDL(options) as ydl:
                    info = ydl.process_ie_result({"id": "test", "title": "test", "formats": formats})
                self.assertEqual(info["format_id"], expected)
                self.assertTrue(options["noplaylist"])
                self.assertFalse(options["overwrites"])
                self.assertEqual(options["paths"]["home"], "folder with spaces")

    def test_fullhd_uses_lower_resolution_when_source_is_smaller(self):
        from yt_dlp import YoutubeDL, parse_options

        options = parse_options(cli.build_command(URL, Path("."), "1080p", ("deno", "/fake/deno"))[3:]).ydl_opts
        options.update({"quiet": True, "skip_download": True})
        with YoutubeDL(options) as ydl:
            info = ydl.process_ie_result({"id": "test", "title": "test", "formats": [
                {"format_id": "720", "url": "https://example.com/720.mp4", "ext": "mp4",
                 "vcodec": "avc1", "acodec": "mp4a", "height": 720, "width": 1280},
            ]})
        self.assertEqual(info["height"], 720)


if __name__ == "__main__":
    unittest.main()

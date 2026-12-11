"""Interactive YouTube downloader; yt-dlp handles extraction and transfers."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .logs import download_logger, log_path
from .ui import DownloadProgress, select_format


class UserError(Exception):
    """A problem that can be explained without a Python traceback."""


FORMATS = {
    "best": "MP4 — максимальное доступное качество",
    "1080p": "MP4 — до Full HD (1080p)",
    "mp3": "MP3 — только звук",
}


def config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "ytmp" / "config.json"


def default_download_dir() -> Path:
    return Path.home() / "Downloads" / "ytmp"


def absolute_path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def load_config() -> dict:
    path = config_path()
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise UserError(f"Не удалось прочитать настройки {path}: {exc}. "
                        "Исправьте файл или выполните ytmp --reset-config.") from exc
    if not isinstance(config, dict) or (
        "download_dir" in config and (
            not isinstance(config["download_dir"], str) or not config["download_dir"].strip()
        )
    ):
        raise UserError(f"Неверный формат настроек {path}. Выполните ytmp --reset-config.")
    return config


def save_config(config: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(config, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def validate_url(value: str) -> str:
    url = value.strip()
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in {"http", "https"} or parts.username or parts.password:
            raise ValueError
        if parts.port not in (None, 80, 443):
            raise ValueError
        video_id = None
        if host in {"youtu.be", "www.youtu.be"}:
            video_id = parts.path.strip("/")
        elif host == "youtube.com" or host.endswith(".youtube.com"):
            if parts.path.rstrip("/") == "/watch":
                video_id = parse_qs(parts.query).get("v", [None])[0]
            else:
                match = re.fullmatch(r"/(?:shorts|live|embed)/([^/]+)/?", parts.path)
                if match:
                    video_id = match.group(1)
        if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            raise ValueError
    except ValueError as exc:
        raise UserError(f"Нужна ссылка на видео YouTube (watch, youtu.be, shorts или live): {url}") from exc
    # Normalize the URL so a video linked with a playlist never downloads that playlist.
    return f"https://www.youtube.com/watch?v={video_id}"


def read_input_file(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        raise UserError(f"Не удалось прочитать файл ссылок {path}: {exc}") from exc
    urls = []
    seen = set()
    for line_number, line in enumerate(lines, start=1):
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        try:
            url = validate_url(value)
        except UserError as exc:
            raise UserError(f"{path}, строка {line_number}: {exc}") from exc
        if url not in seen:
            urls.append(url)
            seen.add(url)
    if not urls:
        raise UserError(f"В файле {path} нет ссылок на видео.")
    return urls


def prompt_url() -> str:
    while True:
        try:
            return validate_url(input("Ссылка на видео YouTube: "))
        except UserError as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)


def prompt_format() -> str:
    try:
        return select_format(FORMATS)
    except ValueError as exc:
        raise UserError(str(exc)) from exc


def find_runtime() -> tuple[str, str] | None:
    # Deno and Node have permission restrictions for YouTube challenge scripts.
    for name, minimum in (("deno", (2, 3, 0)), ("node", (22, 0, 0))):
        executable = shutil.which(name)
        if not executable:
            continue
        try:
            result = subprocess.run(
                [executable, "--version"], capture_output=True, text=True,
                timeout=5, check=False,
            )
            version = re.search(r"(\d+)\.(\d+)\.(\d+)", result.stdout)
            if result.returncode == 0 and version and tuple(map(int, version.groups())) >= minimum:
                return name, executable
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def dependency_problems() -> list[str]:
    problems = []
    if importlib.util.find_spec("yt_dlp") is None:
        problems.append('Не установлен yt-dlp. Выполните: python -m pip install -U "yt-dlp[default]"')
    elif importlib.util.find_spec("yt_dlp_ejs") is None:
        problems.append('Не установлен yt-dlp-ejs. Выполните: python -m pip install -U "yt-dlp[default]"')
    for program in ("ffmpeg", "ffprobe"):
        if shutil.which(program) is None:
            problems.append(f"Не найден {program}. Установите FFmpeg и добавьте его в PATH.")
    if find_runtime() is None:
        problems.append("Не найден Deno >= 2.3 или Node.js >= 22. Установите один из них и добавьте в PATH.")
    return problems


def build_command(url: str, output: Path, format_name: str, runtime: tuple[str, str]) -> list[str]:
    command = [
        sys.executable, "-m", "yt_dlp",
        "--ignore-config", "--no-plugin-dirs", "--no-playlist",
        "--no-overwrites", "--continue", "--newline",
        "--windows-filenames", "--retries", "5", "--fragment-retries", "5",
        "--socket-timeout", "30", "--js-runtimes", f"{runtime[0]}:{runtime[1]}",
        "--paths", str(output), "--output", f"%(title).150B [%(id)s] [{format_name}].%(ext)s",
    ]
    if format_name == "mp3":
        command.extend(["--format", "bestaudio/best", "--extract-audio",
                        "--audio-format", "mp3", "--audio-quality", "0"])
    else:
        selector = "bestvideo*+bestaudio/best"
        if format_name == "1080p":
            selector = "bestvideo*[height<=1080]+bestaudio/best[height<=1080]"
        command.extend(["--format", selector, "--format-sort", "res,fps",
                        "--merge-output-format", "mp4", "--remux-video", "mp4"])
    command.extend(["--", url])
    return command


def download_one(url: str, output: Path, format_name: str, runtime: tuple[str, str], logger) -> int:
    from yt_dlp import YoutubeDL, parse_options
    from yt_dlp.utils import DownloadError

    # Keep one set of format/output options for both the CLI and the embedded API.
    options = parse_options(build_command(url, output, format_name, runtime)[3:]).ydl_opts
    with DownloadProgress() as display:
        options.update({
            "logger": logger, "quiet": True, "noprogress": True, "verbose": True,
            "progress_hooks": [display.on_download],
            "postprocessor_hooks": [display.on_postprocess],
        })
        try:
            with YoutubeDL(options) as downloader:
                result = downloader.download([url])
        except DownloadError:
            logger.exception("Скачивание завершилось ошибкой: %s", url)
            result = 1
        except KeyboardInterrupt:
            logger.info("Скачивание отменено: %s", url)
            raise
    if result:
        print("Не удалось скачать видео. Подробности — в файле лога.", file=sys.stderr)
    else:
        detail = f"Скачано: {display.amount}" if display.downloaded else "Файл готов"
        print(f"Готово. {detail}.", flush=True)
    return result


def download(urls: list[str], output: Path, format_name: str) -> int:
    problems = dependency_problems()
    if problems:
        raise UserError("Не хватает компонентов:\n  " + "\n  ".join(problems))
    runtime = find_runtime()
    assert runtime is not None
    output.mkdir(parents=True, exist_ok=True)
    print(f"\nПапка: {output}\nФормат: {FORMATS[format_name]}\nЛог: {log_path()}", flush=True)
    failures = 0
    with download_logger() as logger:
        logger.info("Начало запуска: формат=%s папка=%s видео=%d", format_name, output, len(urls))
        for number, url in enumerate(urls, start=1):
            print(f"\n[{number}/{len(urls)}] {url}", flush=True)
            logger.info("Видео %d/%d: %s", number, len(urls), url)
            if download_one(url, output, format_name, runtime, logger):
                failures += 1
        logger.info("Конец запуска: успешно=%d ошибок=%d", len(urls) - failures, failures)
    print(f"\nОбработано без ошибок: {len(urls) - failures}/{len(urls)}. Ошибок: {failures}.")
    return 1 if failures else 0


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ytmp",
        description="Скачать видео YouTube в MP4 или извлечь звук в MP3.",
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Примеры:
  ytmp 'https://youtu.be/BaW_jenozKc'
  ytmp 'https://youtu.be/BaW_jenozKc' -o ./videos -f 1080p
  ytmp -i links.txt --format mp3
  ytmp --set-default-dir ~/Videos/YouTube
  ytmp --show-config

Без ссылки: запрос ссылки. Без --format: меню, ↑/↓ — выбор, Enter — скачать.
Вне интерактивного терминала укажите --format best, 1080p или mp3.
При скачивании: прогресс-бар, объём данных и скорость; подробности — в файле лога.
Файл -i: UTF-8, одна ссылка на строку; пустые строки и #комментарии пропускаются.
Папка без настроек: ~/Downloads/ytmp. -o меняет папку только для текущего запуска.
1080p — верхний предел; если исходник меньше, скачивается доступное качество.
В файлах указываются ID видео, существующие файлы не перезаписываются.
Ctrl+C отменяет работу; повторный запуск продолжает незавершённое скачивание.
""",
    )
    parser.add_argument("-h", "--help", action="help", help="показать эту справку")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("url", nargs="?", help="ссылка на одно видео YouTube")
    source.add_argument("-i", "--input", type=Path, metavar="FILE", help="текстовый файл ссылок")
    parser.add_argument("-o", "--output", type=Path, metavar="DIR", help="папка для текущего скачивания")
    parser.add_argument("-f", "--format", choices=FORMATS, help="формат без меню: best, 1080p или mp3")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--set-default-dir", type=Path, metavar="DIR", help="запомнить папку скачивания")
    actions.add_argument("--show-config", action="store_true", help="показать настройки и их расположение")
    actions.add_argument("--reset-config", action="store_true", help="сбросить настройки (скачанные файлы сохранятся)")
    actions.add_argument("--check", action="store_true", help="проверить компоненты для скачивания")
    actions.add_argument("--show-log", action="store_true", help="показать путь к файлу подробных логов")
    parser.add_argument("--version", action="version", version=f"ytmp {__version__}", help="показать версию утилиты")
    return parser


def run(argv: list[str] | None = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    action = args.set_default_dir is not None or args.show_config or args.reset_config or args.check or args.show_log
    if action and (args.url is not None or args.input is not None or args.output is not None or args.format):
        parser.error("настройки и --check запускаются отдельно от скачивания")
    if args.reset_config:
        config_path().unlink(missing_ok=True)
        print(f"Настройки сброшены. Папка по умолчанию: {default_download_dir()}")
        return 0
    if args.show_log:
        print(log_path())
        return 0
    if args.check:
        problems = dependency_problems()
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
        print("Всё готово: yt-dlp, yt-dlp-ejs, FFmpeg, ffprobe и JavaScript runtime найдены.")
        return 0
    config = load_config()
    if args.set_default_dir is not None:
        directory = absolute_path(args.set_default_dir)
        directory.mkdir(parents=True, exist_ok=True)
        config["download_dir"] = str(directory)
        save_config(config)
        print(f"Папка по умолчанию: {directory}")
        return 0
    directory = absolute_path(config.get("download_dir", default_download_dir()))
    if args.show_config:
        print(f"Файл настроек: {config_path()}\nПапка по умолчанию: {directory}\nЛог: {log_path()}")
        return 0
    if args.output is not None:
        directory = absolute_path(args.output)
    if directory.exists() and not directory.is_dir():
        raise UserError(f"Путь должен указывать на папку: {directory}")
    if args.input is not None:
        urls = read_input_file(args.input.expanduser())
    elif args.url is not None:
        urls = [validate_url(args.url)]
    else:
        urls = [prompt_url()]
    format_name = args.format or prompt_format()
    return download(urls, directory, format_name)


def main(argv: list[str] | None = None) -> int:
    try:
        return run(argv)
    except KeyboardInterrupt:
        print("\nОтменено.", file=sys.stderr)
        return 130
    except EOFError:
        print("\nВвод завершён. Передайте ссылку и --format для запуска без диалога.", file=sys.stderr)
        return 2
    except (UserError, OSError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1

"""Terminal interaction and a single, continuously updated download display."""

from __future__ import annotations

import math
import sys

import questionary
from rich.console import Console
from rich.filesize import decimal
from rich.progress import (
    BarColumn, DownloadColumn, Progress, SpinnerColumn, TaskProgressColumn,
    TextColumn, TimeRemainingColumn, TransferSpeedColumn,
)


def select_format(formats: dict[str, str]) -> str:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Меню со стрелками требует терминал. Передайте --format best, 1080p или mp3.")
    print("\nДля списка ссылок выбранный режим применяется ко всем видео.")
    result = questionary.select(
        "Как сохранить файл?",
        choices=[questionary.Choice(title=label, value=value) for value, label in formats.items()],
        default="best",
        instruction="(↑/↓ — выбор, Enter — скачать, Ctrl+C — отмена)",
        use_shortcuts=False,
        use_jk_keys=False,
    ).unsafe_ask()
    if result is None:
        raise KeyboardInterrupt
    return result


def byte_count(value) -> float:
    """Ignore missing and malformed size estimates instead of breaking a transfer."""
    if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
        return float(value)
    return 0.0


class DownloadProgress:
    def __init__(self, console: Console | None = None):
        self.console = console or Console(stderr=True)
        self.progress = Progress(
            SpinnerColumn(), TextColumn("{task.description}"), BarColumn(),
            TaskProgressColumn(), DownloadColumn(), TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=self.console, transient=True, refresh_per_second=5,
            # A pipe or redirected file gets the summary, without redraw sequences.
            disable=not self.console.is_terminal,
        )
        self.task = self.progress.add_task("Подготовка", total=None)
        self.streams: dict[str, float] = {}
        self.active_stream: str | None = None

    @property
    def downloaded(self) -> float:
        return sum(self.streams.values())

    @property
    def amount(self) -> str:
        return decimal(int(self.downloaded))

    def __enter__(self):
        self.progress.start()
        return self

    def __exit__(self, *exc):
        self.progress.stop()

    def on_download(self, event: dict) -> None:
        if event.get("status") not in {"downloading", "finished"}:
            return
        info = event.get("info_dict") or {}
        key = str(event.get("filename") or info.get("format_id") or "default")
        downloaded = byte_count(event.get("downloaded_bytes"))
        self.streams[key] = max(self.streams.get(key, 0), downloaded)
        total = byte_count(event.get("total_bytes")) or byte_count(event.get("total_bytes_estimate"))
        if event.get("status") == "finished":
            total = max(total, downloaded)
        label = "Загрузка"
        if info.get("vcodec") == "none":
            label = "Аудио"
        elif info.get("acodec") == "none":
            label = "Видео"
        if self.active_stream != key:
            self.progress.remove_task(self.task)
            self.task = self.progress.add_task(label, total=total or None)
            self.active_stream = key
        self.progress.update(
            self.task, completed=downloaded, description=label,
            total=max(total, downloaded) if total else None,
        )

    def on_postprocess(self, event: dict) -> None:
        if event.get("status") not in {"started", "processing"}:
            return
        self.progress.remove_task(self.task)
        self.task = self.progress.add_task("Обработка файла", total=None, completed=self.downloaded)

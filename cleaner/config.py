"""Application configuration, per-user storage and v1.0 data migration."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "FlipZero"
LEGACY_APP_NAME = "TelegramCleaner"
INTERVALS = (5, 15, 30, 60, 120, 360, 720, 1440)


def data_dir() -> Path:
    base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME


def migrate_legacy() -> list[str]:
    """Copy old settings and DPAPI blob (never delete source or replace current)."""
    current = data_dir()
    previous = current.parent / LEGACY_APP_NAME
    copied = []
    if previous == current or not previous.is_dir():
        return copied
    current.mkdir(parents=True, exist_ok=True)
    for name in ("settings.json", "auth.dpapi"):
        src, target = previous / name, current / name
        if src.is_file() and not target.exists():
            # Exclusive create: do not race with another instance or overwrite.
            with src.open("rb") as inp:
                try:
                    with target.open("xb") as out:
                        shutil.copyfileobj(inp, out)
                except FileExistsError:
                    continue
            copied.append(name)
    return copied


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@dataclass
class Settings:
    selected: set[str] = field(default_factory=set)
    protected: set[str] = field(default_factory=set)
    hidden: set[str] = field(default_factory=set)
    auto_enabled: bool = False
    interval_minutes: int = 60
    show_private: bool = False
    show_bots: bool = False
    theme: str = "light"
    language: str = "ru"
    log_retention_days: int | None = 90
    minimize_to_tray: bool = False
    close_to_tray: bool = True
    check_updates_automatically: bool = True
    skipped_update_version: str = ""
    analytics_enabled: bool = False

    def normalize(self) -> None:
        self.selected = {str(i) for i in self.selected if str(i).lstrip("-").isdigit()}
        self.protected = {str(i) for i in self.protected if str(i).lstrip("-").isdigit()}
        self.hidden = {str(i) for i in self.hidden if str(i).lstrip("-").isdigit()}
        self.selected -= self.protected | self.hidden
        self.protected -= self.hidden
        if self.interval_minutes not in INTERVALS:
            self.interval_minutes = 60
        if self.theme not in {"light", "dark"}:
            self.theme = "light"
        if self.language not in {"ru", "en"}:
            self.language = "ru"
        if self.log_retention_days is not None and (type(self.log_retention_days) is not int or self.log_retention_days not in (30, 90, 365)):
            self.log_retention_days = 90
        self.show_private = self.show_private is True
        self.show_bots = self.show_bots is True
        self.minimize_to_tray = self.minimize_to_tray is True
        self.close_to_tray = True
        self.check_updates_automatically = self.check_updates_automatically is True
        self.analytics_enabled = self.analytics_enabled is True
        if not isinstance(self.skipped_update_version, str) or len(self.skipped_update_version) > 24:
            self.skipped_update_version = ""

    def toggle_selected(self, dialog_id: str) -> bool:
        dialog_id = str(dialog_id)
        if dialog_id in self.protected or dialog_id in self.hidden:
            return False
        if dialog_id in self.selected:
            self.selected.remove(dialog_id)
        else:
            self.selected.add(dialog_id)
        return True

    def toggle_protected(self, dialog_id: str) -> None:
        dialog_id = str(dialog_id)
        if dialog_id in self.protected:
            self.protected.remove(dialog_id)
        else:
            self.protected.add(dialog_id)
            self.selected.discard(dialog_id)

    def toggle_hidden(self, dialog_id: str) -> bool:
        """Toggle local-only hiding. True means newly hidden."""
        dialog_id = str(dialog_id)
        if dialog_id in self.hidden:
            self.hidden.remove(dialog_id)
            return False
        self.hidden.add(dialog_id)
        self.selected.discard(dialog_id)
        self.protected.discard(dialog_id)
        return True

    def allowed_ids(self, dialogs: list[dict]) -> list[str]:
        return [str(d["id"]) for d in dialogs
                if str(d["id"]) in self.selected
                and str(d["id"]) not in self.protected
                and str(d["id"]) not in self.hidden
                and (d["kind"] != "private" or self.show_private)
                and (d["kind"] != "bot" or self.show_bots)]


class SettingsStore:
    def __init__(self, path: Path | None = None):
        self.path = path if path is not None else data_dir() / "settings.json"

    def load(self) -> Settings:
        if not self.path.is_file():
            return Settings()
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
            s = Settings(
                selected=set(obj.get("selected", [])),
                protected=set(obj.get("protected", [])),
                hidden=set(obj.get("hidden", [])),
                auto_enabled=obj.get("auto_enabled") is True,
                interval_minutes=int(obj.get("interval_minutes", 60)),
                show_private=obj.get("show_private") is True,
                # Old releases grouped bots together with private chats. Keep
                # their effective visibility unchanged when migrating settings.
                show_bots=(obj.get("show_bots") is True if "show_bots" in obj
                           else obj.get("show_private") is True),
                theme=obj.get("theme", "light"),
                language=obj.get("language", "ru"),
                log_retention_days=obj.get("log_retention_days", 90),
                minimize_to_tray=obj.get("minimize_to_tray") is True,
                close_to_tray=True,  # v1.5.4: close button always hides to tray
                check_updates_automatically=obj.get("check_updates_automatically", True) is True,
                skipped_update_version=obj.get("skipped_update_version", ""),
                analytics_enabled=obj.get("analytics_enabled") is True,
            )
            s.normalize()
            return s
        except (OSError, ValueError, TypeError, AttributeError):
            return Settings()  # fail closed on damaged settings

    def save(self, settings: Settings) -> None:
        settings.normalize()
        obj = {
            "version": 2,
            "selected": sorted(settings.selected),
            "protected": sorted(settings.protected),
            "hidden": sorted(settings.hidden),
            "auto_enabled": settings.auto_enabled,
            "interval_minutes": settings.interval_minutes,
            "show_private": settings.show_private,
            "show_bots": settings.show_bots,
            "theme": settings.theme,
            "language": settings.language,
            "log_retention_days": settings.log_retention_days,
            "minimize_to_tray": settings.minimize_to_tray,
            "close_to_tray": settings.close_to_tray,
            "check_updates_automatically": settings.check_updates_automatically,
            "skipped_update_version": settings.skipped_update_version,
            "analytics_enabled": settings.analytics_enabled,
        }
        atomic_write(self.path, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))

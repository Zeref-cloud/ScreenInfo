"""Small JSON-file store. One process owns it, writes are atomic."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
from pathlib import Path

DEFAULTS = {
    "settings": {"password": None, "secret": None, "port": 8770},
    "tvs": {},
    "media": {},
    "playlists": {},
    "schedules": {},
}


def new_id(n: int = 8) -> str:
    return secrets.token_hex(n)


# Typed by hand on a TV remote, so no look-alike characters.
CODE_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"


def new_code(n: int = 6) -> str:
    return "".join(secrets.choice(CODE_CHARS) for _ in range(n))


class Store:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir)
        self.media_dir = self.dir / "media"
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "screeninfo.json"
        self.data = json.loads(json.dumps(DEFAULTS))
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text("utf-8"))
            except ValueError:
                # Keep the broken file so nothing is silently lost.
                self.path.replace(self.path.with_suffix(".broken.json"))
                loaded = {}
            for key, default in DEFAULTS.items():
                if isinstance(loaded.get(key), dict):
                    self.data[key] = {**default, **loaded[key]}
        if not self.data["settings"]["secret"]:
            self.data["settings"]["secret"] = secrets.token_hex(32)
            self.save()

    def __getitem__(self, key: str) -> dict:
        return self.data[key]

    def save(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=1, ensure_ascii=False)
        os.replace(tmp, self.path)

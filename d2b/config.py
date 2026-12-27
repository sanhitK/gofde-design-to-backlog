"""Configuration and secret redaction (R-32, R-17). Secrets live in `.env` or the environment only."""
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

REQUIRED = ("figma_pat", "github_pat", "repo_name")
_TOKEN_SHAPES = re.compile(r"github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|figd_[A-Za-z0-9_-]{10,}")


class ConfigError(Exception):
    """Configuration is missing or unreadable. Names keys only, never values."""


@dataclass(frozen=True, repr=False)
class Settings:
    figma_pat: str
    github_pat: str
    repo_name: str

    def __repr__(self) -> str:
        return f"Settings(repo_name={self.repo_name!r}, figma_pat=<hidden>, github_pat=<hidden>)"

    def secrets(self) -> list[str]:
        return [self.figma_pat, self.github_pat]


def parse_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.lstrip("﻿").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def load_settings(env_file: str | Path | None, environ: Mapping[str, str] | None = None) -> Settings:
    environ = os.environ if environ is None else environ
    from_file: dict[str, str] = {}
    if env_file is not None:
        path = Path(env_file)
        if path.exists():
            try:
                from_file = parse_env_text(path.read_text())
            except OSError:
                raise ConfigError(f"could not read {path}") from None

    def lookup(name: str) -> str | None:
        for source in (environ, from_file):  # real environment wins over the file
            for key in (name, name.upper()):
                value = source.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    found = {name: lookup(name) for name in REQUIRED}
    missing = [name for name, value in found.items() if not value]
    if missing:
        raise ConfigError(f"missing configuration: {', '.join(missing)} (set them in .env or the environment)")
    return Settings(**found)


def permission_warning(path: str | Path) -> str | None:
    try:
        mode = Path(path).stat().st_mode
    except OSError:
        return None
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return f"warning: {path} is readable by other users; run: chmod 600 {path}"
    return None


def redact(text: object, secrets: list | tuple = ()) -> str:
    out = str(text)
    for secret in secrets:
        if isinstance(secret, str) and len(secret) >= 8:
            out = out.replace(secret, "<hidden>")
    return _TOKEN_SHAPES.sub("<hidden>", out)

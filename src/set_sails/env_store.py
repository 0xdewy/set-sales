"""Safe `.env` reader/writer (chmod 600). Secrets are never rendered back in plaintext."""

from __future__ import annotations

import os
from pathlib import Path

ENV_PATH = Path(".env")


def mask_secret(value: str) -> str:
    if not value:
        return "Not set"
    if len(value) <= 6:
        return "Configured"
    return f"Configured (••••{value[-4:]})"


def update_env(updates: dict[str, str], path: Path = ENV_PATH) -> None:
    """Update or append keys in `.env`, preserving comments and untouched keys."""
    lines = path.read_text().splitlines() if path.exists() else []
    remaining = {k: v.replace("\r", "").replace("\n", "") for k, v in updates.items()}
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k, _, _ = stripped.partition("=")
            k = k.strip()
            if k in remaining:
                out.append(f"{k}={remaining.pop(k)}")
                continue
        out.append(line)
    for k, v in remaining.items():
        out.append(f"{k}={v}")
    content = "\n".join(out) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

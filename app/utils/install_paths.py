"""Installation identity and scheduler launch arguments for the existing MAH layout."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shlex
import subprocess
import sys


def is_packed() -> bool:
    return bool(getattr(sys, "frozen", False) or globals().get("__compiled__") is not None)


def resolve_install_anchor() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    compiled = globals().get("__compiled__")
    if compiled is not None:
        return Path(getattr(compiled, "onefile_argv0", None) or sys.argv[0]).resolve()
    return (Path(__file__).resolve().parents[2] / "main.py").resolve()


def normalize_install_anchor(anchor: Path | str) -> Path:
    return Path(os.path.normcase(str(Path(anchor).resolve())))


def resolve_schedule_instance_id() -> str:
    return hashlib.sha256(str(normalize_install_anchor(resolve_install_anchor())).encode("utf-8")).hexdigest()[:8]


def resolve_schedule_task_folder() -> str:
    return f"MFW-ChainFlow Assistant-{resolve_schedule_instance_id()}"


def resolve_schedule_launch_argv(config_id: str, *, force_start: bool, reuse_existing: bool = True, schedule_id: str | None = None) -> tuple[str, list[str]]:
    from mfw_cli import StartupOptions, build_startup_argv
    args = build_startup_argv(StartupOptions(config_id=config_id, direct_run=True, force_restart=force_start, reuse_existing=reuse_existing, schedule_id=schedule_id))
    anchor = resolve_install_anchor()
    if is_packed() or anchor.suffix.lower() in {".exe", ".bin"}:
        return str(anchor), args
    return str(Path(sys.executable).resolve()), [str(anchor), *args]


def resolve_schedule_launch_command(config_id: str, *, force_start: bool, reuse_existing: bool = True, schedule_id: str | None = None) -> tuple[str, str]:
    executable, args = resolve_schedule_launch_argv(config_id, force_start=force_start, reuse_existing=reuse_existing, schedule_id=schedule_id)
    arguments = subprocess.list2cmdline(args) if sys.platform == "win32" else shlex.join(args)
    return executable, arguments

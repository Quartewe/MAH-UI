"""Crontab transport and surgical updates to this installation's entries."""
from __future__ import annotations

import shlex
import subprocess

from app.core.service.system_scheduler.base import validate_entry_id
from app.utils.install_paths import resolve_schedule_instance_id, resolve_schedule_launch_argv

MFW_CRON_BEGIN = "# BEGIN MFW-ChainFlow Assistant schedules"
MFW_CRON_END = "# END MFW-ChainFlow Assistant schedules"
MFW_CRON_ENTRY_PREFIX = "# mfw-schedule:"


def build_managed_lines(entry) -> list[str]:
    from .cron_expr import build_cron_schedule_lines
    executable, arguments = resolve_schedule_launch_argv(
        entry.config_id, force_start=entry.force_start,
        reuse_existing=entry.reuse_existing, schedule_id=entry.entry_id,
    )
    # Cron interprets percent before invoking the shell, including inside quotes.
    job = shlex.join([executable, *arguments]).replace("%", r"\%")
    if "\n" in job or "\r" in job:
        raise ValueError("Cron arguments cannot contain newlines")
    if entry.run_elevated:
        job = "sudo -n " + job
    prefix = "" if entry.enabled else "# disabled "
    return [prefix + line + " " + job for line in build_cron_schedule_lines(entry)]


def replace_managed_entry(content: str, instance_id: str, entry_id: str, lines: list[str] | None) -> str:
    """Preserve every unselected line, including unknown jobs in our own block."""
    validate_entry_id(entry_id)
    begin = f"{MFW_CRON_BEGIN} ({instance_id})"
    end = f"{MFW_CRON_END} ({instance_id})"
    marker = MFW_CRON_ENTRY_PREFIX + entry_id
    source = content.splitlines(keepends=True)
    starts = [i for i, line in enumerate(source) if line.rstrip("\r\n") == begin]
    ends = [i for i, line in enumerate(source) if line.rstrip("\r\n") == end]
    if len(starts) != len(ends) or len(starts) > 1 or (starts and ends[0] <= starts[0]):
        raise ValueError("Malformed managed crontab block")
    replacement = [] if lines is None else [marker + "\n", *(line + "\n" for line in lines)]
    if not starts:
        if lines is None:
            return content
        return content + ("" if not content or content.endswith("\n") else "\n") + begin + "\n" + "".join(replacement) + end + "\n"
    start, stop = starts[0], ends[0]
    markers = [i for i in range(start + 1, stop) if source[i].rstrip("\r\n") == marker]
    if len(markers) > 1:
        raise ValueError("Duplicate schedule marker")
    if markers:
        first = markers[0]
        last = first + 1
        # Entries generated here contain one schedule line. Reject ambiguous
        # blocks instead of deleting user lines placed after that entry.
        if last >= stop or source[last].startswith("# mfw-schedule:"):
            raise ValueError("Missing managed schedule line")
        line = source[last].removeprefix("# disabled ")
        fields = line.split(None, 5)
        if len(fields) != 6 or "--schedule-id=" + entry_id not in shlex.split(fields[5]):
            raise ValueError("Unrecognized managed schedule line")
        return "".join(source[:first] + replacement + source[last + 1:])
    return "".join(source[:stop] + replacement + source[stop:])


def read_user_crontab() -> str:
    result = subprocess.run(
        ["crontab", "-l"], capture_output=True, text=True, encoding="utf-8",
        errors="strict", timeout=30, check=False, env=_cron_environment(),
    )
    if result.returncode == 0:
        return result.stdout
    if result.returncode == 1 and "no crontab for " in result.stderr.lower():
        return ""
    raise RuntimeError(result.stderr.strip() or "Cannot read user crontab")


def _cron_environment():
    import os
    return {**os.environ, "LC_ALL": "C"}


def write_user_crontab(content: str) -> bool:
    result = subprocess.run(
        ["crontab", "-"], input=content, capture_output=True, text=True,
        encoding="utf-8", errors="strict", timeout=30, check=False,
        env=_cron_environment(),
    )
    return result.returncode == 0

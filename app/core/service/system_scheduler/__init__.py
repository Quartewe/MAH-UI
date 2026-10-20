"""Select a backend without querying or modifying the operating system."""
import sys


def create_system_scheduler():
    if sys.platform == "win32":
        from .windows import WindowsTaskSchedulerBackend
        return WindowsTaskSchedulerBackend()
    if sys.platform in ("linux", "darwin"):
        from .crontab import CrontabSchedulerBackend
        return CrontabSchedulerBackend()
    from .base import NoopSystemSchedulerBackend
    return NoopSystemSchedulerBackend()

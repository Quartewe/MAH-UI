"""OS trigger boundary. JSON remains the authority for schedule definitions."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod


def validate_entry_id(entry_id: str) -> None:
    if not isinstance(entry_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", entry_id):
        raise ValueError("Invalid schedule identifier")


class SystemSchedulerBackend(ABC):
    is_supported = True

    @abstractmethod
    def install(self, entry) -> bool:
        """Replace this known entry, including its enabled state."""

    @abstractmethod
    def remove(self, entry_id: str) -> bool:
        """Remove only the explicitly requested entry in this installation."""


class NoopSystemSchedulerBackend(SystemSchedulerBackend):
    is_supported = False

    def install(self, entry) -> bool:
        return True

    def remove(self, entry_id: str) -> bool:
        return True

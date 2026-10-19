"""Block host command execution before pytest imports application test modules.

Tests for process-based behavior must mock the production boundary explicitly.
The test suite must never invoke the application's real shutdown, reboot, or
external-program commands on the developer's machine.
"""

from contextlib import ExitStack
from functools import partial
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

import psutil
import pytest


_command_guards = None
_blocked_operations = []


def _deny_host_command(operation, *args, **kwargs):
    _blocked_operations.append(operation)
    raise RuntimeError(
        f"Real host operation {operation} is disabled in tests. "
        "Mock the application's process or system-command boundary."
    )


def _file_handlers():
    loggers = [logging.getLogger()] + [
        entry for entry in logging.Logger.manager.loggerDict.values()
        if isinstance(entry, logging.Logger)
    ]
    return {
        handler for logger in loggers for handler in logger.handlers
        if isinstance(handler, logging.FileHandler)
    }


def _close_test_file_handlers(original_handlers):
    created_handlers = _file_handlers() - original_handlers
    loggers = [logging.getLogger()] + [
        entry for entry in logging.Logger.manager.loggerDict.values()
        if isinstance(entry, logging.Logger)
    ]
    for logger in loggers:
        for handler in created_handlers:
            logger.removeHandler(handler)
    for handler in created_handlers:
        handler.close()


def pytest_configure(config):
    global _command_guards
    _command_guards = ExitStack()
    _blocked_operations.clear()
    # Isolate import-time application settings, keys, logs and data writes.
    # Keep repository imports absolute after switching the working directory.
    repository = str(Path(__file__).resolve().parents[1])
    if repository not in sys.path:
        sys.path.insert(0, repository)
        _command_guards.callback(sys.path.remove, repository)
    runtime = Path(_command_guards.enter_context(
        tempfile.TemporaryDirectory(prefix="mah-ui-tests-")
    ))
    _command_guards.enter_context(patch.dict(os.environ, {
        "LOCALAPPDATA": str(runtime / "local-appdata"),
        "APPDATA": str(runtime / "appdata"),
        "XDG_CONFIG_HOME": str(runtime / "config-home"),
        "QT_QPA_PLATFORM": "offscreen",
    }))
    original_cwd = Path.cwd()
    os.chdir(runtime)
    _command_guards.callback(os.chdir, original_cwd)
    _command_guards.callback(_close_test_file_handlers, _file_handlers())
    # pytest_configure runs before collection, so module-import side effects are
    # covered as well as test bodies. Popen also covers subprocess.run/call and
    # asyncio's standard subprocess implementation.
    _command_guards.enter_context(
        patch.object(subprocess.Popen, "__init__", partial(_deny_host_command, "subprocess.Popen"))
    )
    for name in (
        "system", "popen", "startfile", "kill", "killpg",
        "execl", "execle", "execlp", "execlpe",
        "execv", "execve", "execvp", "execvpe",
        "spawnl", "spawnle", "spawnlp", "spawnlpe",
        "spawnv", "spawnve", "spawnvp", "spawnvpe",
    ):
        if hasattr(os, name):
            _command_guards.enter_context(patch.object(
                os, name, partial(_deny_host_command, f"os.{name}")
            ))
    for name in ("terminate", "kill", "send_signal", "suspend", "resume"):
        _command_guards.enter_context(patch.object(
            psutil.Process, name, partial(_deny_host_command, f"psutil.Process.{name}")
        ))


def pytest_runtest_teardown(item, nextitem):
    if _blocked_operations:
        pytest.fail("Blocked real host operations: " + ", ".join(_blocked_operations))


def pytest_sessionfinish(session, exitstatus):
    # Application code may catch the exception; the session must still fail.
    if _blocked_operations:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_unconfigure(config):
    global _command_guards
    if _command_guards is not None:
        _command_guards.close()
        _command_guards = None

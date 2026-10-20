"""Single-runner application commands, independent of the IPC transport."""
from __future__ import annotations

import asyncio
import logging
from collections import deque

from app.ipc.protocol import IpcCommand, IpcRequest, IpcResponse, IpcStatus

logger = logging.getLogger(__name__)


class AppCommandDispatcher:
    def __init__(self, loop):
        self._loop = loop
        self._startup_ready = False
        self._window = None
        self._coordinator = None
        self._pending = deque()
        self._run_task = None
        self._control_task = None
        self._reserved = False
        self._replacement_pending = False
        self._shutting_down = False
        self._closed = False
        self._responses = {}
        self._cancelled_runs = set()

    @property
    def ready(self):
        return self._startup_ready and self._window is not None and self._coordinator is not None

    @property
    def run_reserved(self):
        return self._reserved

    def attach_window(self, window, *, ready=True):
        self._window = window
        self._coordinator = window.service_coordinator
        self._coordinator.schedule_service.dispatcher = self
        window.command_dispatcher = self
        if ready:
            self.set_ready()

    def set_ready(self):
        self._startup_ready = True
        while self._pending:
            request = self._pending.popleft()
            self._responses[request.request_id] = self._admit(request)

    def submit_startup(self, request):
        return self.submit(request, allow_pending=True)

    def _runner_active(self):
        active = getattr(self._coordinator.task_runner, "_execution_task", None)
        return self._coordinator.run_manager.is_running or (active is not None and not active.done())

    def _busy(self):
        return self._reserved or bool(self.ready and (self._runner_active()
            or getattr(self._coordinator.schedule_service, "busy", False)))

    def _response(self, request, status, code):
        return IpcResponse(status=status, request_id=request.request_id, code=code)

    def submit(self, request, *, allow_pending=False):
        if request.request_id in self._responses:
            return self._responses[request.request_id]
        if self._closed:
            return self._response(request, IpcStatus.ERROR, "dispatcher_closed")
        if self._shutting_down and request.command not in {IpcCommand.STATUS, IpcCommand.SHUTDOWN}:
            return self._response(request, IpcStatus.BUSY, "shutting_down")
        params = request.params
        if params.get("triggered_at") is not None and not isinstance(params["triggered_at"], str):
            return self._response(request, IpcStatus.INVALID, "invalid_triggered_at")
        for field in ("config_id", "schedule_id"):
            if params.get(field) is not None and (not isinstance(params[field], str) or not params[field].strip()):
                return self._response(request, IpcStatus.INVALID, "invalid_" + field)
        if not isinstance(params.get("force_restart", False), bool):
            return self._response(request, IpcStatus.INVALID, "invalid_force_restart")
        if request.command == IpcCommand.SWITCH_CONFIG and not params.get("config_id"):
            return self._response(request, IpcStatus.INVALID, "invalid_config_id")
        if not self.ready and request.command == IpcCommand.RUN and params.get("schedule_id") and self._window is not None:
            response = self._admit(request)
            if response.succeeded:
                self._responses[request.request_id] = response
            return response
        if not self.ready and request.command in {IpcCommand.STATUS, IpcCommand.STOP, IpcCommand.SHUTDOWN, IpcCommand.ACTIVATE} and self._window is not None:
            return self._admit(request)
        if not self.ready:
            if not allow_pending and request.command != IpcCommand.ACTIVATE:
                return self._response(request, IpcStatus.BUSY, "application_not_ready")
            self._pending.append(request)
            response = self._response(request, IpcStatus.ACCEPTED, "pending_startup")
            self._responses[request.request_id] = response
            return response
        response = self._admit(request)
        if response.succeeded:
            self._responses[request.request_id] = response
            if len(self._responses) > 256:
                self._responses.pop(next(iter(self._responses)))
        return response

    def _admit(self, request):
        command, params = request.command, request.params
        coordinator = self._coordinator
        config_id = params.get("config_id")
        if config_id and coordinator.config.get_config(config_id) is None:
            return self._response(request, IpcStatus.NOT_FOUND, "config_not_found")
        if command == IpcCommand.STATUS:
            return IpcResponse.ok(request, data={"ready": self.ready, "running": self._busy(), "active_config_id": coordinator.config.current_config_id, "shutting_down": self._shutting_down})
        if command == IpcCommand.ACTIVATE:
            self._window.showNormal()
            self._window.raise_()
            self._window.activateWindow()
            return IpcResponse.ok(request)
        if command == IpcCommand.SHUTDOWN:
            self._shutting_down = True
            # MainWindow.close owns the full R1/R4 cleanup and pending confirmation.
            self._window.close()
            return self._response(request, IpcStatus.ACCEPTED, "closing")
        if self._shutting_down:
            return self._response(request, IpcStatus.BUSY, "shutting_down")
        if command == IpcCommand.STOP:
            if self._control_task is None or self._control_task.done():
                self._control_task = self._loop.create_task(self._stop())
            return self._response(request, IpcStatus.ACCEPTED, "stopping")
        if command == IpcCommand.SWITCH_CONFIG:
            if self._busy():
                return self._response(request, IpcStatus.BUSY, "task_running")
            if not coordinator.select_config(config_id):
                return self._response(request, IpcStatus.NOT_FOUND, "config_not_found")
            return IpcResponse.ok(request)
        if command != IpcCommand.RUN:
            return self._response(request, IpcStatus.INVALID, "unknown_command")
        if params.get("schedule_id"):
            service = coordinator.schedule_service
            if not hasattr(service, "submit_system_trigger"):
                return self._response(request, IpcStatus.ERROR, "scheduler_not_ready")
            if not service.submit_system_trigger(params["schedule_id"], params.get("triggered_at")):
                if getattr(service, "last_error", ""):
                    return self._response(request, IpcStatus.ERROR, "schedule_submission_failed")
                return self._response(request, IpcStatus.INVALID, "schedule_not_due")
            return self._response(request, IpcStatus.ACCEPTED, "schedule_queued")
        force = params.get("force_restart", False)
        if self._replacement_pending or (self._busy() and not force):
            return self._response(request, IpcStatus.BUSY, "task_running")
        if self._control_task is not None and not self._control_task.done():
            return self._response(request, IpcStatus.BUSY, "stopping")
        previous = self._run_task
        self._replacement_pending = bool(force and self._busy())
        self._reserved = True
        self._run_task = self._loop.create_task(self._run(config_id, force, previous))
        return self._response(request, IpcStatus.ACCEPTED, "run_submitted")

    async def _stop(self):
        runner = self._coordinator.task_runner
        active = getattr(runner, "_execution_task", None)
        scheduled = getattr(self._coordinator.schedule_service, "_current_task", None)
        prepare_stop = getattr(self._coordinator.schedule_service, "prepare_stop", None)
        if prepare_stop is not None:
            prepare_stop()
        manual = self._run_task
        if manual is not None and not manual.done() and manual is not asyncio.current_task():
            self._cancelled_runs.add(manual)
        await self._coordinator.stop_task(manual=True)
        if active is not None and active is not asyncio.current_task():
            await asyncio.shield(active)
        if scheduled is not None and scheduled is not asyncio.current_task():
            await asyncio.shield(scheduled)
        if manual is not None and manual is not asyncio.current_task():
            await asyncio.shield(manual)

    async def _run(self, config_id, force, previous=None):
        try:
            if force:
                await self._stop()
                if previous is not None and not previous.done():
                    await asyncio.shield(previous)
            self._replacement_pending = False
            if asyncio.current_task() in self._cancelled_runs or self._shutting_down or self._closed or self._runner_active():
                return
            if config_id and not self._coordinator.select_config(config_id):
                return
            await self._coordinator.run_tasks_flow()
        except Exception:
            logger.exception("Submitted task flow failed")
        finally:
            self._cancelled_runs.discard(asyncio.current_task())
            if self._run_task is asyncio.current_task():
                self._reserved = False
                self._replacement_pending = False

    def begin_close(self):
        self._closed = True
        self._shutting_down = True
        self._pending.clear()

    async def close(self):
        self.begin_close()
        if self._coordinator is not None:
            await self._stop()
        tasks = [t for t in (self._run_task, self._control_task) if t is not None and not t.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

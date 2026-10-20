"""Single installation lock and local IPC, with graceful restart only."""
from __future__ import annotations

import hashlib
from datetime import datetime
import os
import tempfile
import time
from app.ipc.local_client import LocalIpcClient
from app.ipc.protocol import IpcCommand, IpcRequest
from app.utils.install_paths import normalize_install_anchor

class _SingleInstanceLock:
    """跨平台进程互斥（同一二进制/脚本只允许一个主进程运行）。

    - Windows: msvcrt.locking(非阻塞)
    - macOS/Linux: fcntl.flock(非阻塞)

    只要当前进程不退出且文件句柄不关闭，锁就会一直持有；进程崩溃时 OS 会自动释放锁。
    """

    def __init__(self, lock_key: str):
        self.lock_key = str(lock_key)
        self._fp = None
        self.lock_path = None

    @staticmethod
    def _make_lock_path(lock_key: str) -> str:
        # 只做“同一二进制互斥”：用可执行文件绝对路径做 key，避免不同安装目录互相影响。
        h = hashlib.sha256(lock_key.encode("utf-8")).hexdigest()[:16]
        filename = f"mfw_single_instance_{h}.lock"
        return os.path.join(tempfile.gettempdir(), filename)

    def acquire(self) -> bool:
        if self._fp is not None:
            return True

        self.lock_path = self._make_lock_path(self.lock_key)
        os.makedirs(os.path.dirname(self.lock_path), exist_ok=True)

        # a+：文件不存在时创建；不截断
        self._fp = open(self.lock_path, "a+", encoding="utf-8")
        self._fp.seek(0)

        try:
            if os.name == "nt":
                import msvcrt

                # 确保文件至少 1 字节，否则某些环境下锁定长度可能有坑
                self._fp.seek(0, os.SEEK_END)
                if self._fp.tell() == 0:
                    self._fp.write("0")
                    self._fp.flush()
                self._fp.seek(0)
                msvcrt.locking(self._fp.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except Exception:
            try:
                self._fp.close()
            except Exception:
                pass
            self._fp = None
            return False

    def release(self) -> None:
        if self._fp is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._fp.seek(0)
                msvcrt.locking(self._fp.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fp.fileno(), fcntl.LOCK_UN)
        finally:
            try:
                self._fp.close()
            finally:
                self._fp = None



class SingleInstanceGuard:
    def __init__(self, instance_key: str):
        self.instance_key = str(normalize_install_anchor(instance_key))
        digest = hashlib.sha256(self.instance_key.encode("utf-8")).hexdigest()[:16]
        self.server_name = f"mfw_single_instance_{digest}"
        self._lock = _SingleInstanceLock(self.instance_key)
        # Older MAH versions hash the case-preserving absolute anchor. Hold
        # that lock too so a still-running pre-IPC process cannot be bypassed.
        legacy_key = os.path.abspath(instance_key)
        self._legacy_lock = _SingleInstanceLock(legacy_key) if legacy_key != self.instance_key else None
        self._owns_lock = False
        self._server = None

    def acquire(self) -> bool:
        if self._owns_lock:
            return True
        if not self._lock.acquire():
            return False
        if self._legacy_lock is not None and not self._legacy_lock.acquire():
            self._lock.release()
            return False
        self._owns_lock = True
        return True

    def release(self) -> None:
        self.stop_activation_server()
        if self._legacy_lock is not None:
            self._legacy_lock.release()
        self._lock.release()
        self._owns_lock = False

    def send_command(self, request):
        return LocalIpcClient(self.server_name).send_command(request)

    def start_activation_server(self, handler, parent=None) -> bool:
        if not self._owns_lock:
            raise RuntimeError("Only the primary lock owner can start IPC")
        from app.ipc.local_server import LocalIpcServer
        self._server = LocalIpcServer(self.server_name, parent)
        self._server.set_command_handler(handler)
        return self._server.start()

    def stop_activation_server(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None

    def wait_and_acquire(self, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.acquire():
                return True
            time.sleep(0.1)
        return False


def startup_request(options):
    if options.direct_run:
        return IpcRequest(IpcCommand.RUN, {"config_id": options.config_id, "force_restart": options.force_restart, "schedule_id": options.schedule_id, "triggered_at": datetime.now().isoformat() if options.schedule_id else None})
    if options.config_id:
        return IpcRequest(IpcCommand.SWITCH_CONFIG, {"config_id": options.config_id})
    return IpcRequest(IpcCommand.ACTIVATE)


def route_existing_instance(guard, options) -> bool:
    """Return True only when this process acquired the primary lock after restart."""
    from app.utils.startup_strategy import decide_existing_instance_action, ExistingInstanceAction
    action = decide_existing_instance_action(existing_instance=True, reuse_existing=options.reuse_existing, force_restart=options.force_restart)
    if action == ExistingInstanceAction.RESTART:
        response = guard.send_command(IpcRequest(IpcCommand.SHUTDOWN, {"reason": "restart"}))
        if not response.succeeded:
            raise RuntimeError(f"Existing instance rejected restart: {response.code}")
        if not guard.wait_and_acquire():
            raise RuntimeError("Existing instance did not finish shutdown")
        return True
    if options.schedule_id and action == ExistingInstanceAction.ACTIVATE:
        raise RuntimeError("Schedule requires reuse-existing or force-restart while the application is running")
    request = startup_request(options) if action == ExistingInstanceAction.REUSE else IpcRequest(IpcCommand.ACTIVATE)
    response = guard.send_command(request)
    if not response.succeeded:
        raise RuntimeError(f"Existing instance rejected command: {response.status.value} ({response.code})")
    return False

"""管理本进程的预热容器、用户沙箱和运行租约。"""
import os
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from uuid import uuid4

import docker

from ..config import SANDBOX_IDLE_TIMEOUT_MINUTES, SANDBOX_WARM_POOL_SIZE
from ..log_utils import sandbox_logger
from ..observability import measured
from .custom_opensandbox import CustomOpenSandbox
from .sandbox_cleanup import DOCKER_ERRORS, INSTANCE_LABEL, PID_LABEL, SCOPE, SCOPE_LABEL, owner_is_alive
from .sandbox_setup import SandboxConfig, create_secure_sandbox


@dataclass
class SandboxEntry:
    sandbox: CustomOpenSandbox
    last_active: float = field(default_factory=time.monotonic)


class SandboxManager:
    def __init__(self, warm_pool_size: int = SANDBOX_WARM_POOL_SIZE,
                 idle_timeout_minutes: int = SANDBOX_IDLE_TIMEOUT_MINUTES):
        self._warm_pool_size = max(0, warm_pool_size)
        self._idle_timeout = max(0, idle_timeout_minutes) * 60
        self._instance = uuid4().hex
        self._condition = threading.Condition()
        self._warm: list[SandboxEntry] = []
        self._users: dict[str, SandboxEntry] = {}
        self._leases: dict[str, int] = {}
        self._building: set[str] = set()
        self._refilling = False
        self._closing = False

    def start(self) -> None:
        with self._condition:
            self._closing = False

    def maintain(self) -> None:
        self.cleanup_idle_sandboxes()
        try:
            self._reap_containers()
        except DOCKER_ERRORS as exc:
            sandbox_logger.warning("Sandbox reconciliation failed: %s", exc)
        self.ensure_warm_pool()

    def ensure_warm_pool(self) -> None:
        with self._condition:
            needed = self._warm_pool_size - len(self._warm)
            if self._closing or self._refilling or needed <= 0:
                return
            self._refilling = True
        try:
            for _ in range(needed):
                with self._condition:
                    if self._closing:
                        break
                entry = self._create_entry("warm")
                with self._condition:
                    self._warm.append(entry)
        except Exception as exc:
            sandbox_logger.warning("Failed to refill sandbox warm pool: %s", exc)
        finally:
            with self._condition:
                self._refilling = False
                self._condition.notify_all()

    @measured("sandbox.create")
    def _create_entry(self, kind: str) -> SandboxEntry:
        config = SandboxConfig(
            name=f"erp-sandbox-{kind}-{uuid4().hex[:12]}",
            runtimes=[],
            labels={SCOPE_LABEL: SCOPE, INSTANCE_LABEL: self._instance, PID_LABEL: str(os.getpid())},
        )
        sandbox = create_secure_sandbox(config)
        try:
            setup = sandbox.execute("mkdir -p /workspace/data /workspace/analysis /workspace/output /skills")
            if setup.exit_code != 0:
                raise RuntimeError(f"Sandbox directory setup failed: {setup.output}")
            return SandboxEntry(sandbox)
        except BaseException:
            self._dispose(sandbox)
            raise

    def get_sandbox(self, user_id: str) -> CustomOpenSandbox:
        return self._get_or_create(user_id)

    def rebuild(self, user_id: str = "default_user") -> CustomOpenSandbox:
        """故障后建立新容器。用户租约独立记录，重建期间仍然有效。"""
        return self._get_or_create(user_id, rebuild=True)

    def _get_or_create(self, user_id: str, *, rebuild: bool = False) -> CustomOpenSandbox:
        with self._condition:
            self._condition.wait_for(lambda: self._closing or user_id not in self._building)
            if self._closing:
                raise RuntimeError("Sandbox manager is shutting down")
            self._building.add(user_id)
            current = self._users.get(user_id)
        try:
            if current is not None and not rebuild and current.sandbox.ping():
                self.touch(user_id)
                return current.sandbox
            if current is not None:
                with self._condition:
                    self._users.pop(user_id, None)
                self._dispose(current.sandbox)

            entry = self._take_warm() or self._create_entry("user")
            with self._condition:
                self._users[user_id] = entry
                entry.last_active = time.monotonic()
                if self._closing:
                    raise RuntimeError("Sandbox manager is shutting down")
            return entry.sandbox
        finally:
            with self._condition:
                self._building.discard(user_id)
                self._condition.notify_all()

    @measured("sandbox.claim_attempt")
    def _take_warm(self) -> SandboxEntry | None:
        while True:
            with self._condition:
                if not self._warm:
                    return None
                entry = self._warm.pop()
            if entry.sandbox.ping():
                return entry
            self._dispose(entry.sandbox)

    def discard_uninitialized(self, user_id: str, sandbox: CustomOpenSandbox) -> None:
        """清理项目文件或 Skills 未能初始化的沙箱。"""
        with self._condition:
            entry = self._users.get(user_id)
            if entry is None or entry.sandbox is not sandbox or user_id in self._leases:
                return
            self._users.pop(user_id)
        self._dispose(sandbox)

    def touch(self, user_id: str) -> None:
        with self._condition:
            if entry := self._users.get(user_id):
                entry.last_active = time.monotonic()

    def acquire_lease(self, user_id: str) -> bool:
        with self._condition:
            if self._closing:
                return False
            self._leases[user_id] = self._leases.get(user_id, 0) + 1
            self.touch(user_id)
            return True

    def release_lease(self, user_id: str) -> None:
        with self._condition:
            count = self._leases.get(user_id, 0)
            if count <= 1:
                self._leases.pop(user_id, None)
            else:
                self._leases[user_id] = count - 1
            self.touch(user_id)

    def cleanup_idle_sandboxes(self) -> None:
        with self._condition:
            if self._closing:
                return
            expired = []
            now = time.monotonic()
            for user_id, entry in list(self._users.items()):
                if user_id in self._building or user_id in self._leases:
                    continue
                if now - entry.last_active >= self._idle_timeout:
                    expired.append(self._users.pop(user_id))
            healthy_warm = []
            for entry in self._warm:
                if entry.sandbox.ping():
                    healthy_warm.append(entry)
                else:
                    expired.append(entry)
            self._warm = healthy_warm
        for entry in expired:
            self._dispose(entry.sandbox)

    def shutdown(self) -> None:
        """等待正在创建的容器登记后，回收本实例的容器。"""
        with self._condition:
            self._closing = True
            self._condition.notify_all()
            self._condition.wait_for(lambda: not self._refilling and not self._building)
            entries = [*self._warm, *self._users.values()]
            self._warm.clear()
            self._users.clear()
            self._leases.clear()
        for entry in entries:
            self._dispose(entry.sandbox)
        try:
            self._reap_containers(shutdown=True)
        except DOCKER_ERRORS as exc:
            sandbox_logger.warning("Sandbox shutdown reconciliation failed: %s", exc)

    def _reap_containers(self, *, shutdown: bool = False) -> None:
        with closing(docker.from_env(timeout=10)) as client:
            containers = client.containers.list(
                all=True, ignore_removed=True, filters={"label": f"{SCOPE_LABEL}={SCOPE}"}
            )
            with self._condition:
                known = {entry.sandbox.container_id for entry in [*self._warm, *self._users.values()]}
                creating = self._refilling or bool(self._building)
            live_owners = {}
            for container in containers:
                labels = container.labels
                owner = labels.get(INSTANCE_LABEL)
                if labels.get(SCOPE_LABEL) != SCOPE or not owner:
                    continue
                try:
                    pid = int(labels.get(PID_LABEL, ""))
                except ValueError:
                    continue
                if pid <= 0:
                    continue
                if owner == self._instance and pid == os.getpid():
                    reclaim = shutdown or (not creating and container.id not in known)
                elif shutdown:
                    continue
                else:
                    if pid not in live_owners:
                        live_owners[pid] = owner_is_alive(pid)
                    reclaim = not live_owners[pid]
                if reclaim:
                    try:
                        container.remove(force=True)
                        sandbox_logger.info("Reclaimed sandbox container: %s", container.name)
                    except docker.errors.NotFound:
                        pass
                    except DOCKER_ERRORS as exc:
                        sandbox_logger.warning("Could not reclaim sandbox %s: %s", container.name, exc)

    @staticmethod
    def _dispose(sandbox: CustomOpenSandbox) -> None:
        try:
            sandbox.destroy_container()
        except DOCKER_ERRORS as exc:
            sandbox_logger.warning("Docker removal failed for %s: %s", sandbox.container_name, exc)
            sandbox.destroy()


sandbox_manager = SandboxManager()

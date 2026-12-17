"""Docker 沙箱归属标记和旧版预热容器清理。"""
import argparse
import hashlib
import os
import re
import socket
from contextlib import closing

import docker
from requests.exceptions import RequestException

from .sandbox_setup import PROJECT_ROOT


SCOPE_LABEL = "com.crossborder-ec.sandbox.scope"
INSTANCE_LABEL = "com.crossborder-ec.sandbox.instance"
PID_LABEL = "com.crossborder-ec.sandbox.pid"
DOCKER_ERRORS = (docker.errors.DockerException, RequestException)
SCOPE = hashlib.sha256(
    f"{socket.gethostname().casefold()}:{os.path.normcase(str(PROJECT_ROOT))}".encode()
).hexdigest()
LEGACY_NAME = re.compile(r"erp-sandbox-warm-[0-9a-f]{12}")
LEGACY_IMAGE = re.compile(r"(?:python:3\.(?:11|12)-slim|erp-agent-chart-sandbox:local)")


def owner_is_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER (PID absent)
        try:
            return kernel.WaitForSingleObject(handle, 0) != 0  # WAIT_OBJECT_0 (process exited)
        finally:
            kernel.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def legacy_warm_containers(client):
    for container in client.containers.list(
        all=True, ignore_removed=True, filters={"status": "exited", "name": "erp-sandbox-warm-"}
    ):
        config = container.attrs.get("Config", {})
        host = container.attrs.get("HostConfig", {})
        labels = config.get("Labels") or {}
        if (
            container.status == "exited"
            and LEGACY_NAME.fullmatch(container.name)
            and LEGACY_IMAGE.fullmatch(config.get("Image", ""))
            and config.get("Cmd") == ["sleep", "infinity"]
            and not container.attrs.get("Mounts")
            and not host.get("Binds")
            and not any(label.startswith(("com.docker.compose.", "com.crossborder-ec.sandbox.")) for label in labels)
        ):
            yield container


def main() -> int:
    parser = argparse.ArgumentParser(description="列出已退出的旧版项目预热容器。")
    parser.add_argument("--apply", action="store_true", help="删除列出的容器。默认仅查看。")
    options = parser.parse_args()
    failures = 0
    with closing(docker.from_env(timeout=10)) as client:
        containers = list(legacy_warm_containers(client))
        for container in containers:
            print(f"{container.id[:12]} {container.name}")
            if options.apply:
                try:
                    container.remove()  # refuse removal if the container has started again
                except docker.errors.NotFound:
                    pass
                except DOCKER_ERRORS as exc:
                    failures += 1
                    print(f"  {exc}")
    print(f"Matched: {len(containers)}. Removed: {len(containers) - failures if options.apply else 0}.")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())

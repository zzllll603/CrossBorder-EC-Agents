"""Run one process while showing and persisting its combined output.

Windows CMD does not ship with a ``tee`` command.  This tiny helper is used by
the .cmd launchers so every service has both a live console and a log file.
It intentionally treats process output as bytes: Python, Uvicorn and npm may
use different console encodings on Windows, and decoding/re-encoding here
would corrupt Chinese log messages.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

ROOT = Path(__file__).resolve().parent.parent
MODULES = {
    "erp": ("erp_api.log", ["src.erp_api.main"]),
    "mcp": ("mcp_server.log", ["src.mcp_server.server_main"]),
    "api": ("web_api.log", ["src.api_view.web_main"]),
    "rag": ("rag_worker.log", ["src.ecommerce.rag.cli", "worker"]),
}


def main() -> int:
    args = sys.argv[1:]
    if len(args) == 1:
        args[0] = args[0].lower()
    cwd = None
    if len(args) == 1 and args[0] in MODULES:
        log_name, module = MODULES[args[0]]
        log_path = ROOT / "logs" / log_name
        command = [sys.executable, "-X", "utf8", "-m", *module]
        cwd = ROOT
    elif args == ["frontend"]:
        log_path = ROOT / "logs" / "frontend.log"
        command = ["cmd.exe", "/d", "/c", "npm", "run", "dev", "--", "--webpack", "--port", "3000"]
        cwd = ROOT / "frontend"
        if not (cwd / "node_modules" / "next").is_dir():
            print(f"Frontend dependencies are missing. Run npm ci in {cwd}", file=sys.stderr)
            return 1
    elif len(args) >= 2:
        log_path = Path(args[0])
        command = args[1:]
    else:
        print("Usage: tee_output.py SERVICE | LOG_FILE COMMAND [ARG ...]", file=sys.stderr)
        return 2

    log_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import msvcrt

        from windows_job import own_process_tree

        with log_path.with_suffix(".lock").open("a+b") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                print(f"Service instance already running or lock unavailable ({log_path.name}): {exc}", file=sys.stderr)
                return 1
            try:
                own_process_tree()
            except OSError as exc:
                print(f"Cannot start the Windows service supervisor: {exc}", file=sys.stderr)
                return 1
            return run_logged(log_path, command, cwd)
    return run_logged(log_path, command, cwd)


def run_logged(log_path: Path, command: list[str], cwd: Path | None) -> int:
    print(f"Live log: {log_path}", flush=True)
    with log_path.open("ab") as log_file:
        header = (
            f"\n{'=' * 24} started {datetime.now().isoformat(timespec='seconds')} "
            f"{'=' * 24}\n"
        ).encode("utf-8")
        log_file.write(header)
        log_file.flush()

        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
            )
        except OSError as exc:
            message = f"Unable to start {' '.join(command)!r}: {exc}\n".encode("utf-8")
            sys.stdout.buffer.write(message)
            log_file.write(message)
            return 1

        assert process.stdout is not None
        lines: Queue[bytes | None] = Queue(maxsize=256)

        def read_output() -> None:
            with process.stdout as output:
                for line in iter(output.readline, b""):
                    lines.put(line)
            lines.put(None)

        # Keep the main thread off a blocking Windows pipe read so Ctrl+C is delivered
        # promptly even if a child process is idle or holds the pipe open.
        Thread(target=read_output, daemon=True).start()
        try:
            while True:
                try:
                    line = lines.get(timeout=0.2)
                except Empty:
                    if (code := process.poll()) is not None:
                        return code
                    continue
                if line is None:
                    break
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
                log_file.write(line)
                log_file.flush()
            return process.wait()
        except KeyboardInterrupt:
            # The service shares this console and receives Ctrl+C as well.
            # Give its normal shutdown a chance before Windows closes the job.
            try:
                process.wait(timeout=8)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                if os.name != "nt":
                    process.kill()
                    process.wait()
            return 130


if __name__ == "__main__":
    raise SystemExit(main())

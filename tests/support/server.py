import contextlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
SERVER_SCRIPT = ROOT_DIR / "live_server.py"
EXAMPLE_DIR = ROOT_DIR / "example"


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_chrome() -> str | None:
    for candidate in ("chromium", "chromium-browser", "google-chrome"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


@contextlib.contextmanager
def running_server(target_path: Path | str, extra_args: list[str] | None = None, startup_timeout: float = 6.0):
    port = find_free_port()
    url = f"http://127.0.0.1:{port}"
    stderr_file = tempfile.TemporaryFile(mode="w+b")
    cmd = [sys.executable, str(SERVER_SCRIPT), str(target_path), "--port", str(port)]
    if extra_args:
        cmd.extend(extra_args)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=stderr_file,
    )

    def read_stderr() -> str:
        stderr_file.flush()
        stderr_file.seek(0)
        return stderr_file.read().decode("utf-8", errors="replace")

    try:
        deadline = time.monotonic() + startup_timeout
        last_err = None
        started = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"live_server.py exited early with code {proc.returncode}\nSTDERR:\n{read_stderr()[-2000:]}"
                )
            try:
                urllib.request.urlopen(f"{url}/", timeout=1)
                started = True
                break
            except Exception as exc:
                last_err = exc
                time.sleep(0.05)
        if not started:
            raise RuntimeError(
                f"live_server.py failed to start at {url} ({last_err})\nSTDERR:\n{read_stderr()[-2000:]}"
            )
        yield url, port, proc, read_stderr
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        stderr_file.close()

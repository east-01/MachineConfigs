"""Subprocess helpers that apply the consumer exit-code contract."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from typing import Dict, List, Optional, Sequence, Tuple

from .model import FAILED, Result, status_for_exit_code


# False once the operator may have left (stage 3 on Windows): a child that
# tries to ask then gets end of input instead of waiting.
_attended = True


def set_attended(value: bool) -> None:
    global _attended
    _attended = value


EXIT_TIMED_OUT = 124
# A child's child (a just-installed app that started itself, say) can keep the
# pipes open for good; output gets this long to arrive after the child ends.
_OUTPUT_GRACE_SECONDS = 5
_deadline: Optional[float] = None


@contextmanager
def time_limit(seconds: float):
    """Mutating children started inside are stopped, with their children, when it runs out."""
    global _deadline
    previous, _deadline = _deadline, time.monotonic() + seconds
    try:
        yield
    finally:
        _deadline = previous


def stop_tree(child: subprocess.Popen) -> None:
    """Stop a child this runner started, and what it started."""
    if os.name == "nt":
        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        try:
            subprocess.run([taskkill, "/PID", str(child.pid), "/T", "/F"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        child.kill()
    except OSError:
        pass  # it has ended already


def resolve(argv: Sequence[str]) -> List[str]:
    """On Windows, find commands such as `code` that are .cmd files.

    CreateProcess only adds .exe by itself. Callers pass fixed or allowlisted
    arguments, so a batch file never sees text that cmd.exe could interpret.
    """
    command = list(argv)
    if os.name == "nt" and not os.path.dirname(command[0]):
        command[0] = shutil.which(command[0]) or command[0]
    return command


def capture(argv: Sequence[str], env: Optional[Dict[str, str]] = None,
            timeout: Optional[float] = 120) -> Tuple[int, str, str]:
    """Run a read-only command and capture its output. Never uses a shell."""
    try:
        child = subprocess.Popen(
            resolve(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_merged(env),
        )
    except FileNotFoundError:
        return 127, "", f"{argv[0]} is not available"
    except OSError as error:
        return 126, "", str(error)
    try:
        stdout, stderr = child.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # subprocess.run would now wait without limit for whoever holds the pipes.
        stop_tree(child)
        try:
            child.communicate(timeout=_OUTPUT_GRACE_SECONDS)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            pass
        return EXIT_TIMED_OUT, "", f"{argv[0]} timed out"
    except BaseException:
        stop_tree(child)
        raise
    return child.returncode, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace")


def interactive(argv: Sequence[str], env: Optional[Dict[str, str]] = None) -> int:
    """Run a mutating command; diagnostics never contaminate report stdout."""
    code, _ = interactive_tee_stderr(argv, env=env)
    return code


# Only the tail of a consumer's stderr is kept, to name the failure reason.
_STDERR_TAIL_BYTES = 4096


def interactive_tee_stderr(argv: Sequence[str],
                           env: Optional[Dict[str, str]] = None, *, channel=None) -> Tuple[int, str]:
    """Like `interactive`, but also remember the tail of stderr.

    stdin stays attached to the terminal. Both output streams are forwarded to
    stderr as they arrive, keeping JSON stdout clean. Only the stderr tail is
    retained, so noisy stdout cannot hide the consumer's failure reason.
    """
    try:
        with channel if channel else nullcontext({}) as options:
            child = subprocess.Popen(list(argv), env=_merged(env), stdout=subprocess.PIPE,
                                     stdin=None if _attended else subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, **options)
    except FileNotFoundError:
        return 127, f"{argv[0]} is not available"
    except OSError as error:
        return 126, str(error)
    sink = getattr(sys.stderr, "buffer", None)
    lock = threading.Lock()

    def forward(chunk: bytes) -> None:
        with lock:
            if sink is not None:
                sink.write(chunk)
                sink.flush()
            else:
                sys.stderr.write(chunk.decode("utf-8", "replace"))
                sys.stderr.flush()

    def forward_stdout() -> None:
        assert child.stdout is not None
        try:
            while True:
                chunk = os.read(child.stdout.fileno(), 1024)
                if not chunk:
                    break
                forward(chunk)
        finally:
            child.stdout.close()

    # Drain both pipes concurrently: an installer may fill either one before
    # writing to the other. Capturing them sequentially can deadlock.
    stdout_thread = threading.Thread(target=forward_stdout, daemon=True)
    stdout_thread.start()
    tail = bytearray()

    def forward_stderr() -> None:
        assert child.stderr is not None
        try:
            while True:
                chunk = os.read(child.stderr.fileno(), 1024)
                if not chunk:
                    break
                forward(chunk)
                tail.extend(chunk)
                del tail[:-_STDERR_TAIL_BYTES]
        finally:
            child.stderr.close()

    stderr_thread = threading.Thread(target=forward_stderr, daemon=True)
    stderr_thread.start()
    # Wait for the child, not for its pipes to close.
    deadline = _deadline
    stopped = False
    while True:
        try:
            code = child.wait(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if deadline is not None and not stopped and time.monotonic() >= deadline:
                stopped = True
                stop_tree(child)
    until = time.monotonic() + _OUTPUT_GRACE_SECONDS
    for thread in (stdout_thread, stderr_thread):
        thread.join(max(0.0, until - time.monotonic()))
    text = bytes(tail).decode("utf-8", "replace")
    if stopped:
        return EXIT_TIMED_OUT, text.rstrip() + "\nstopped: it reached its time limit"
    return code, text


def interactive_capture_stdout(argv: Sequence[str],
                               env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    """Run a command that prompts on the terminal and returns a value on stdout.

    stdin and stderr stay attached to the operator's terminal (prompts such as
    a password are typed straight into the child); only stdout is captured, in
    memory, for the caller to parse. Never uses a shell and never logs it.
    """
    try:
        completed = subprocess.run(list(argv), env=_merged(env), stdout=subprocess.PIPE, check=False)
    except FileNotFoundError:
        return 127, ""
    except OSError:
        return 126, ""
    return completed.returncode, completed.stdout.decode("utf-8", "replace")


def last_line(*texts: str) -> str:
    for text in texts:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if lines:
            return lines[-1]
    return ""


def consumer_probe(argv: List[str], env: Optional[Dict[str, str]] = None) -> Result:
    """Run a consumer in verify mode and map its exit code to a status."""
    code, stdout, stderr = capture(argv, env=env)
    status = status_for_exit_code(code)
    if status == FAILED:
        detail = last_line(stderr, stdout) or f"consumer exited {code}"
        return Result(FAILED, f"{detail} (exit {code})")
    if code == 0:
        return Result(status, last_line(stdout, stderr))
    return Result(status, last_line(stderr, stdout))


def consumer_apply(argv: List[str], env: Optional[Dict[str, str]] = None, *, channel=None) -> Result:
    """Run a consumer in apply mode with the terminal attached (it may prompt).

    On failure the consumer's last stderr line becomes the detail, so the
    report says why (for example which 1Password item could not be read).
    """
    code, stderr_tail = interactive_tee_stderr(argv, env=env, channel=channel)
    status = status_for_exit_code(code)
    if code == 0:
        line = last_line(stderr_tail)
        if line.startswith("MCFG package: "):
            return Result(status, line.removeprefix("MCFG package: "))
        return Result(status, "applied")
    reason = last_line(stderr_tail)
    return Result(status, f"{reason} (exit {code})" if reason else f"consumer exited {code}")


def consumer_replace(argv: List[str], env: Optional[Dict[str, str]] = None) -> Result:
    """Consent was collected by the CLI; retain the consumer's backup receipt."""
    code, stdout, stderr = capture(argv, env=env)
    status = status_for_exit_code(code)
    if code == 0:
        return Result(status, stdout.strip() or last_line(stderr) or "replaced")
    detail = last_line(stderr, stdout) or f"consumer exited {code}"
    return Result(status, detail)


def _merged(env: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    if not env:
        return None
    merged = dict(os.environ)
    merged.update(env)
    return merged

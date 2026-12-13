"""Subprocess helpers that apply the consumer exit-code contract."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

from .model import FAILED, Result, status_for_exit_code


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
        completed = subprocess.run(
            resolve(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_merged(env),
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return 127, "", f"{argv[0]} is not available"
    except subprocess.TimeoutExpired:
        return 124, "", f"{argv[0]} timed out"
    except OSError as error:
        return 126, "", str(error)
    return (
        completed.returncode,
        completed.stdout.decode("utf-8", "replace"),
        completed.stderr.decode("utf-8", "replace"),
    )


def interactive(argv: Sequence[str], env: Optional[Dict[str, str]] = None) -> int:
    """Run a mutating command attached to the operator's terminal."""
    try:
        return subprocess.run(list(argv), env=_merged(env), check=False).returncode
    except FileNotFoundError:
        return 127
    except OSError:
        return 126


# Only the tail of a consumer's stderr is kept, to name the failure reason.
_STDERR_TAIL_BYTES = 4096


def interactive_tee_stderr(argv: Sequence[str],
                           env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    """Like `interactive`, but also remember the tail of stderr.

    stdin and stdout stay attached to the terminal. stderr is forwarded to the
    terminal as it arrives (byte by byte, so prompts without a newline still
    show) and only its last few KiB are kept in memory, never written anywhere.
    """
    try:
        child = subprocess.Popen(list(argv), env=_merged(env), stderr=subprocess.PIPE)
    except FileNotFoundError:
        return 127, f"{argv[0]} is not available"
    except OSError as error:
        return 126, str(error)
    sink = getattr(sys.stderr, "buffer", None)
    tail = b""
    assert child.stderr is not None
    descriptor = child.stderr.fileno()
    while True:
        chunk = os.read(descriptor, 1024)
        if not chunk:
            break
        if sink is not None:
            sink.write(chunk)
            sink.flush()
        else:
            sys.stderr.write(chunk.decode("utf-8", "replace"))
            sys.stderr.flush()
        tail = (tail + chunk)[-_STDERR_TAIL_BYTES:]
    child.stderr.close()
    return child.wait(), tail.decode("utf-8", "replace")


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


def consumer_apply(argv: List[str], env: Optional[Dict[str, str]] = None) -> Result:
    """Run a consumer in apply mode with the terminal attached (it may prompt).

    On failure the consumer's last stderr line becomes the detail, so the
    report says why (for example which 1Password item could not be read).
    """
    code, stderr_tail = interactive_tee_stderr(argv, env=env)
    status = status_for_exit_code(code)
    if code == 0:
        return Result(status, "applied")
    reason = last_line(stderr_tail)
    return Result(status, f"{reason} (exit {code})" if reason else f"consumer exited {code}")


def _merged(env: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    if not env:
        return None
    merged = dict(os.environ)
    merged.update(env)
    return merged

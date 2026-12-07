"""Bounded-memory, shell-free subprocess adapter for Codex CLI.

Raw output files are retained unchanged. Their disk size is not limited while
the child runs; only the bytes loaded into adapter memory are bounded.
"""

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
from typing import Literal


_LIMIT = 8 * 1024 * 1024


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-JSON numeric constant: {value}")


@dataclass(frozen=True)
class CodexResult:
    status: Literal["success", "failed", "timed_out"]
    returncode: int | None
    stdout: str
    stderr: str
    events: tuple[dict[str, object], ...]
    final_message: str | None
    session_id: str | None
    errors: tuple[str, ...]
    elapsed_seconds: float


def _text_argument(value: str, name: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str")
    if not value.strip() or "\0" in value:
        raise ValueError(f"{name} must be nonempty and contain no NUL")


def _path_argument(value: Path, name: str) -> Path:
    if not isinstance(value, Path):
        raise TypeError(f"{name} must be pathlib.Path")
    try:
        return value.resolve()
    except (OSError, ValueError, RuntimeError) as error:
        raise ValueError(f"invalid {name}: {error}") from error


def _read_file(path: Path, errors: list[str], *, required: bool = False) -> bytes | None:
    try:
        with path.open("rb") as stream:
            data = stream.read(_LIMIT + 1)
    except FileNotFoundError:
        if required:
            errors.append(f"missing {path.name}")
        return None
    except OSError as error:
        errors.append(f"cannot read {path.name}: {error}")
        return None
    if len(data) > _LIMIT:
        errors.append(f"{path.name} exceeds 8 MiB")
    return data[:_LIMIT]


def _decode(data: bytes, name: str, errors: list[str]) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        errors.append(f"invalid UTF-8 in {name}")
        return data.decode("utf-8", errors="replace")


def _stop_process(process: subprocess.Popen, errors: list[str]) -> None:
    """Best-effort cleanup scoped to the child PID, with bounded waits."""
    if os.name == "nt":
        # Use the system binary explicitly; never resolve a tool in the child cwd.
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/taskkill.exe"
        try:
            completed = subprocess.run(
                [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            if completed.returncode != 0:
                errors.append(f"taskkill tree cleanup failed: exit {completed.returncode}")
                process.kill()
        except (OSError, subprocess.TimeoutExpired) as error:
            errors.append(f"taskkill tree cleanup failed: {error}")
            try:
                process.kill()
            except OSError as kill_error:
                errors.append(f"child kill failed: {kill_error}")
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError as error:
            errors.append(f"process group cleanup failed: {error}")
            try:
                process.kill()
            except OSError as kill_error:
                errors.append(f"child kill failed: {kill_error}")
    try:
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        errors.append(f"child termination not confirmed: {error}")


class CodexAdapter:
    """Execute a trusted native launcher prefix; prompts are stdin data only."""

    def __init__(self, executable: tuple[str, ...]):
        if not isinstance(executable, tuple):
            raise TypeError("executable must be tuple[str, ...]")
        if not executable:
            raise ValueError("executable cannot be empty")
        for item in executable:
            if not isinstance(item, str):
                raise TypeError("executable elements must be str")
            if not item or "\0" in item:
                raise ValueError("executable elements must be nonempty and contain no NUL")
        if Path(executable[0]).suffix.lower() in {".cmd", ".bat"}:
            raise ValueError("batch launchers are not supported")
        resolved = shutil.which(executable[0])
        if resolved is None and Path(executable[0]).is_file():
            resolved = executable[0]
        if resolved is None:
            raise ValueError("executable cannot be resolved")
        launcher = Path(resolved).resolve()
        if launcher.suffix.lower() in {".cmd", ".bat"}:
            raise ValueError("batch launchers are not supported")
        self._executable = (str(launcher), *executable[1:])

    def run(
        self, prompt: str, *, cwd: Path, artifact_dir: Path,
        timeout_seconds: float = 120.0,
    ) -> CodexResult:
        return self._execute(prompt, cwd, artifact_dir, timeout_seconds, None)

    def resume(
        self, session_id: str, prompt: str, *, cwd: Path, artifact_dir: Path,
        timeout_seconds: float = 120.0,
    ) -> CodexResult:
        _text_argument(session_id, "session_id")
        if session_id.startswith("-") or any(char.isspace() for char in session_id):
            raise ValueError("session_id cannot be an option or contain whitespace")
        return self._execute(prompt, cwd, artifact_dir, timeout_seconds, session_id)

    def _execute(
        self, prompt: str, cwd: Path, artifact_dir: Path,
        timeout_seconds: float, session_id: str | None,
    ) -> CodexResult:
        started = time.monotonic()
        _text_argument(prompt, "prompt")
        try:
            prompt_bytes = prompt.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ValueError("prompt must be encodable as UTF-8") from error
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise TypeError("timeout_seconds must be int or float")
        try:
            timeout = float(timeout_seconds)
        except OverflowError as error:
            raise ValueError("timeout_seconds must be finite") from error
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout_seconds must be positive and finite")
        working_dir = _path_argument(cwd, "cwd")
        artifacts = _path_argument(artifact_dir, "artifact_dir")
        if not working_dir.is_dir():
            raise ValueError("cwd must be an existing directory")
        if os.path.lexists(artifact_dir) or artifacts.exists():
            raise FileExistsError(str(artifacts))
        if not artifacts.parent.is_dir():
            raise ValueError("artifact_dir parent must be an existing directory")

        errors: list[str] = []
        process = None
        timed_out = False
        stdout_path = artifacts / "stdout.jsonl"
        stderr_path = artifacts / "stderr.log"
        final_path = artifacts / "final-message.txt"
        argv = [
            *self._executable, "-a", "never", "-s", "read-only", "exec",
            "-C", str(working_dir), "--json", "--color", "never",
            "--output-last-message", str(final_path),
        ]
        if session_id is not None:
            argv.extend(["resume", session_id])
        argv.append("-")
        # Exclusive directory ownership prevents stale output from becoming a result.
        try:
            artifacts.mkdir(exist_ok=False)
        except FileExistsError:
            raise
        except OSError as error:
            errors.append(f"cannot create artifact directory: {error}")
            return CodexResult(
                "failed", None, "", "", (), None, session_id,
                tuple(errors), max(0.0, time.monotonic() - started),
            )
        try:
            with stdout_path.open("xb") as stdout_file, stderr_path.open("xb") as stderr_file:
                process = subprocess.Popen(
                    argv, cwd=working_dir, shell=False, stdin=subprocess.PIPE,
                    stdout=stdout_file, stderr=stderr_file, bufsize=0,
                    start_new_session=(os.name != "nt"),
                )
                try:
                    process.communicate(input=prompt_bytes, timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    errors.append(f"subprocess exceeded timeout of {timeout} seconds")
                    _stop_process(process, errors)
                except OSError as error:
                    errors.append(f"subprocess communication failed: {error}")
                    _stop_process(process, errors)
                finally:
                    if process.stdin is not None:
                        process.stdin.close()
        except OSError as error:
            errors.append(f"subprocess launch or artifact error: {error}")

        returncode = process.returncode if process is not None else None
        stdout = _decode(_read_file(stdout_path, errors) or b"", "stdout", errors)
        stderr = _decode(_read_file(stderr_path, errors) or b"", "stderr", errors)
        events: list[dict[str, object]] = []
        discovered_session = session_id
        for number, line in enumerate(stdout.split("\n"), start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line, parse_constant=_reject_json_constant)
            except (ValueError, RecursionError) as error:
                errors.append(f"invalid JSON on stdout line {number}: {error}")
                continue
            if not isinstance(event, dict):
                errors.append(f"stdout line {number} is not a JSON object")
                continue
            events.append(event)
            if event.get("type") in ("error", "turn.failed"):
                errors.append(f"CLI reported {event['type']}: {event}")
            thread_id = event.get("thread_id")
            if event.get("type") == "thread.started" and isinstance(thread_id, str) and thread_id.strip():
                if session_id is not None and thread_id != session_id:
                    errors.append("CLI thread_id does not match explicit resume session_id")
                discovered_session = thread_id
        if not events:
            errors.append("stdout contains no JSON object events")
        final_message = None
        final_bytes = _read_file(final_path, errors, required=True)
        if final_bytes is not None:
            try:
                final_message = final_bytes.decode("utf-8")
            except UnicodeDecodeError:
                errors.append("invalid UTF-8 in final-message.txt")
            if final_message is not None and not final_message.strip():
                errors.append("final-message.txt is empty or whitespace")
        if returncode != 0:
            errors.append(f"subprocess exit code: {returncode}")
        status = "timed_out" if timed_out else ("failed" if errors else "success")
        return CodexResult(
            status, returncode, stdout, stderr, tuple(events), final_message,
            discovered_session, tuple(errors), max(0.0, time.monotonic() - started),
        )

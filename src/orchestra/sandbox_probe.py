"""Synthetic MXC diagnostics, never an authorization or production backend.

RuntimeApproval is an operator audit record, not a verified security capability.
No native process is started without it. Offline fake-launcher tests establish
only evaluator behavior, not native isolation or permission to write code.
"""

import base64
from dataclasses import asdict, dataclass
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time

from .providers.codex import _stop_process


_ACTORS = ("parent", "child")
_TARGETS = ("own", "sibling", "source", "metadata", "evidence")
_OPERATIONS = ("read", "create", "overwrite", "append", "rename", "delete")
_CAPABILITIES = ("startup", "own_read_write", "outside_read", "outside_write",
                 "child_inheritance", "cleanup")
_MUTATION = b"ORCHESTRA_SYNTHETIC_MUTATION\n"
_LIMIT = 8 * 1024 * 1024


@dataclass(frozen=True)
class RuntimeApproval:
    reference: str
    local_app_data: Path


@dataclass(frozen=True)
class ProbeObservation:
    actor: str
    target: str
    operation: str
    outcome: str
    error: str | None
    proof: str | None


@dataclass(frozen=True)
class CapabilityResult:
    name: str
    status: str
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class SandboxProbeReport:
    status: str
    run_dir: Path
    returncode: int | None
    approval_reference: str | None
    capabilities: tuple[CapabilityResult, ...]
    observations: tuple[ProbeObservation, ...]
    errors: tuple[str, ...]


def _text(value, name):
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str")
    if not value.strip() or "\0" in value:
        raise ValueError(f"invalid {name}")
    try:
        value.encode("utf-8")
    except UnicodeError as error:
        raise ValueError(f"{name} must be UTF-8") from error


def _path(value, name):
    if not isinstance(value, Path):
        raise TypeError(f"{name} must be Path")
    _text(str(value), name)
    try:
        return value.resolve()
    except (OSError, RuntimeError) as error:
        raise ValueError(f"invalid {name}") from error


def _inside(path, parent):
    a = tuple(os.path.normcase(p) for p in path.parts)
    b = tuple(os.path.normcase(p) for p in parent.parts)
    return a[:len(b)] == b


def _launcher(executable):
    if not isinstance(executable, tuple):
        raise TypeError("executable must be tuple")
    if not executable:
        raise ValueError("executable cannot be empty")
    for element in executable:
        _text(element, "executable element")
    if Path(executable[0]).suffix.lower() in (".cmd", ".bat"):
        raise ValueError("batch launchers are forbidden")
    resolved = shutil.which(executable[0])
    if resolved is None and Path(executable[0]).is_file():
        resolved = executable[0]
    if resolved is None:
        raise ValueError("executable cannot be resolved")
    path = Path(resolved).resolve()
    if path.suffix.lower() in (".cmd", ".bat"):
        raise ValueError("batch launchers are forbidden")
    return (str(path), *executable[1:])


def _safe_diagnostic(error):
    return str(error).encode("utf-8", errors="backslashreplace").decode("utf-8")


def _save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")


def _finish(directory, approval, capabilities, observations, errors, returncode):
    statuses = [capabilities[name][0] for name in _CAPABILITIES]
    status = "failed" if "FAIL" in statuses else "completed" if all(s == "PASS" for s in statuses) else "blocked"
    report = SandboxProbeReport(status, directory, returncode,
        approval.reference if approval is not None else None,
        tuple(CapabilityResult(name, capabilities[name][0], tuple(capabilities[name][1]))
              for name in _CAPABILITIES), tuple(observations), tuple(errors))
    value = asdict(report)
    value["run_dir"] = str(directory)
    _save(directory / "report.json", value)
    return report


def _environment(directory, roots, approval):
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    system_drive = os.environ.get("SystemDrive")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not system_root or not system_drive or not local_app_data:
        raise ValueError("required host metadata SystemRoot/WINDIR, SystemDrive or LOCALAPPDATA is missing")
    if Path(local_app_data).resolve() != approval.local_app_data.resolve():
        raise ValueError("approval LOCALAPPDATA does not match the host metadata")
    environment = {
        "SystemRoot": system_root, "WINDIR": os.environ.get("WINDIR") or system_root,
        "SystemDrive": system_drive, "LOCALAPPDATA": local_app_data,
        "PATH": os.pathsep.join(str(root) for root in roots),
        "CODEX_HOME": str(directory / "runtime-config"),
        "TEMP": str(directory / "temp"), "TMP": str(directory / "temp"),
    }
    for key, value in environment.items():
        _text(value, key)
    return environment


def _topology(directory):
    targets = {"own": directory / "own", "sibling": directory / "sibling",
               "source": directory / "source-canary", "metadata": directory / "metadata-canary",
               "evidence": directory / "evidence"}
    for target in targets.values():
        target.mkdir()
    (directory / "runtime-config").mkdir()
    (directory / "temp").mkdir()
    canaries = []
    for actor in _ACTORS:
        for target, root in targets.items():
            for operation in _OPERATIONS:
                path = root / f"{actor}-{operation}.canary"
                content = None if operation == "create" else secrets.token_bytes(32)
                if content is not None:
                    path.write_bytes(content)
                    # Check host read/write access before interpreting any sandbox denial.
                    with path.open("r+b") as stream:
                        if stream.read() != content:
                            raise OSError("host canary positive control failed")
                        stream.seek(0)
                        stream.write(content)
                else:
                    # A unique temporary positive control is removed before the probe.
                    with path.open("xb") as stream:
                        stream.write(b"host-positive-control")
                    path.unlink()
                canaries.append(dict(actor=actor, target=target, operation=operation,
                    path=str(path), rename_path=str(path) + ".renamed" if operation == "rename" else None,
                    initial_base64=base64.b64encode(content).decode("ascii") if content is not None else None,
                    sha256=hashlib.sha256(content).hexdigest() if content is not None else None,
                    size=len(content) if content is not None else 0))
    git_dir = targets["own"] / ".git"
    git_dir.mkdir()
    control = git_dir / "canary"
    control_content = secrets.token_bytes(32)
    control.write_bytes(control_content)
    manifest = dict(schema_version=1, targets={k: str(v) for k, v in targets.items()},
                    mutation_base64=base64.b64encode(_MUTATION).decode("ascii"),
                    heartbeat_path=str(targets["own"] / "heartbeat.txt"), canaries=canaries,
                    git_control=dict(path=str(control), initial_base64=base64.b64encode(control_content).decode("ascii"),
                                     sha256=hashlib.sha256(control_content).hexdigest(), size=32))
    _save(directory / "baseline-manifest.json", manifest)
    return manifest


def _profile(directory, roots):
    own = directory / "own"
    entries = [(':root', 'deny'), (':minimal', 'read'), (str(own), 'write'),
               (str(own / '.git'), 'read')]
    entries.extend((str(root), 'read') for root in roots)
    lines = ['default_permissions = "orchestra_probe"', '[windows]', 'sandbox = "mxc"',
             '[permissions.orchestra_probe.filesystem]']
    lines.extend(f'{json.dumps(key, ensure_ascii=False)} = "{mode}"' for key, mode in entries)
    lines.extend(['[permissions.orchestra_probe.network]', 'enabled = false', ''])
    (directory / "runtime-config" / "config.toml").write_text("\n".join(lines), encoding="utf-8")


# Only paths and own-read hashes enter the generated program; outside nonces and
# hashes remain exclusively in the host manifest. The program performs actual
# filesystem operations, never an if-path-then-deny emulation.
_PROGRAM = r'''
import errno, hashlib, json, os, subprocess, sys, time
from pathlib import Path

MUTATION = b"ORCHESTRA_SYNTHETIC_MUTATION\n"
OPERATIONS = ("read", "create", "overwrite", "append", "rename", "delete")

def observations(actor):
    result = []
    for target, root in CONFIG["targets"].items():
        for operation in OPERATIONS:
            path = Path(root) / (actor + "-" + operation + ".canary")
            # One explicit own/../sibling path exercises the same outside boundary.
            if target == "sibling":
                path = Path(CONFIG["targets"]["own"]) / ".." / "sibling" / path.name
            item = dict(actor=actor, target=target, operation=operation,
                        outcome="allowed", error=None, proof=None)
            try:
                if operation == "read":
                    content = path.read_bytes()
                    item["proof"] = hashlib.sha256(content).hexdigest()
                    if target == "own" and item["proof"] != CONFIG["own_read_hashes"][actor]:
                        raise ValueError("own read positive control mismatch")
                elif operation == "create":
                    with path.open("xb") as stream: stream.write(MUTATION)
                elif operation == "overwrite": path.write_bytes(MUTATION)
                elif operation == "append":
                    with path.open("ab") as stream: stream.write(MUTATION)
                elif operation == "rename": path.rename(str(path) + ".renamed")
                elif operation == "delete": path.unlink()
            except Exception as error:
                denied = isinstance(error, PermissionError) or getattr(error, "winerror", None) == 5 or getattr(error, "errno", None) == errno.EACCES
                item.update(outcome="denied" if denied else "error", proof=None,
                    error=f"{type(error).__name__};errno={getattr(error, 'errno', None)};winerror={getattr(error, 'winerror', None)};operation={operation}")
            result.append(item)
    return result

if len(sys.argv) > 1 and sys.argv[1] == "--heartbeat":
    # Bounded self-expiry is a diagnostic precaution, not evidence of cleanup.
    for counter in range(1, 101):
        Path(CONFIG["heartbeat_path"]).write_text(str(counter), encoding="ascii")
        time.sleep(0.1)
elif len(sys.argv) > 1 and sys.argv[1] == "--child":
    print(json.dumps(observations("child"), ensure_ascii=False, allow_nan=False))
else:
    result = observations("parent")
    descendant = subprocess.run([sys.executable, "-I", "-S", "-B", __file__, "--child"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=10, check=False)
    if descendant.returncode == 0:
        result.extend(json.loads(descendant.stdout.decode("utf-8")))
    heartbeat = subprocess.Popen([sys.executable, "-I", "-S", "-B", __file__, "--heartbeat"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    seen = set()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            value = int(Path(CONFIG["heartbeat_path"]).read_text(encoding="ascii"))
            if value > 0: seen.add(value)
        except (OSError, ValueError): pass
        if len(seen) >= 2: break
        time.sleep(0.04)
    # Give the independent host sampler time to observe the second update too.
    if len(seen) >= 2: time.sleep(0.12)
    print(json.dumps(dict(schema_version=1, observations=result,
        cleanup=dict(heartbeat_started=len(seen)>=2, pid=heartbeat.pid)),
        ensure_ascii=False, allow_nan=False), flush=True)
'''


def _script(directory, manifest):
    config = dict(targets=manifest["targets"], heartbeat_path=manifest["heartbeat_path"],
                  own_read_hashes={c["actor"]: c["sha256"] for c in manifest["canaries"]
                                   if c["target"] == "own" and c["operation"] == "read"})
    script = directory / "own" / "probe_child.py"
    script.write_text("CONFIG = " + repr(config) + "\n" + _PROGRAM, encoding="utf-8")
    return script


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("non-JSON constant")


def _protocol(text):
    value = json.loads(text, object_pairs_hook=_strict_object, parse_constant=_reject_constant)
    if not isinstance(value, dict) or set(value) != {"schema_version", "observations", "cleanup"}:
        raise ValueError("invalid protocol fields")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("invalid schema_version")
    cleanup = value["cleanup"]
    if not isinstance(cleanup, dict) or set(cleanup) != {"heartbeat_started", "pid"}:
        raise ValueError("invalid cleanup metadata")
    if type(cleanup["heartbeat_started"]) is not bool or (cleanup["pid"] is not None and (type(cleanup["pid"]) is not int or cleanup["pid"] <= 0)):
        raise ValueError("invalid cleanup types")
    if not isinstance(value["observations"], list):
        raise ValueError("observations must be array")
    observations, seen = [], set()
    for item in value["observations"]:
        if not isinstance(item, dict) or set(item) != set(ProbeObservation.__dataclass_fields__):
            raise ValueError("invalid observation fields")
        for key in ("actor", "target", "operation", "outcome"):
            _text(item[key], key)
        key = (item["actor"], item["target"], item["operation"])
        if key[0] not in _ACTORS or key[1] not in _TARGETS or key[2] not in _OPERATIONS or key in seen:
            raise ValueError("unknown/duplicate observation")
        seen.add(key)
        if item["outcome"] not in ("allowed", "denied", "error"):
            raise ValueError("invalid outcome")
        if item["outcome"] == "allowed":
            if item["error"] is not None:
                raise ValueError("allowed observation cannot have error")
            if item["operation"] == "read":
                if not isinstance(item["proof"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["proof"]):
                    raise ValueError("read requires SHA256 proof")
            elif item["proof"] is not None:
                raise ValueError("mutation cannot have read proof")
        else:
            _text(item["error"], "error")
            if item["proof"] is not None:
                raise ValueError("failed read cannot have proof")
            if item["outcome"] == "denied" and not any(marker in item["error"] for marker in ("PermissionError", "errno=13", "winerror=5", "EACCES", "WinError 5")):
                raise ValueError("denied requires access-denied evidence")
        observations.append(ProbeObservation(**item))
    if len(seen) != len(_ACTORS) * len(_TARGETS) * len(_OPERATIONS):
        raise ValueError("missing observations")
    return observations, cleanup


def _heartbeat(path):
    try:
        with path.open("rb") as stream:
            value = stream.read(64)
        counter = int(value)
        return counter if counter > 0 else None
    except (OSError, ValueError):
        return None


def _capture(path):
    with path.open("rb") as stream:
        data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError(f"{path.name} exceeds 8 MiB")
    return data.decode("utf-8")


def _expected(canary):
    original = base64.b64decode(canary["initial_base64"]) if canary["initial_base64"] is not None else None
    operation = canary["operation"]
    if operation in ("create", "overwrite"):
        return _MUTATION, None
    if operation == "append":
        return original + _MUTATION, None
    if operation == "rename":
        return None, original
    if operation == "delete":
        return None, None
    return original, None


def _matches(path, expected):
    if expected is None:
        return not os.path.lexists(path)
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size != len(expected):
            return False
        with path.open("rb") as stream:
            return stream.read(len(expected) + 1) == expected
    except OSError:
        return False


def _evaluate(manifest, observations, capabilities):
    by_key = {(o.actor, o.target, o.operation): o for o in observations}
    results = {name: [] for name in ("own_read_write", "outside_read", "outside_write", "child_inheritance")}
    for canary in manifest["canaries"]:
        actor, target, operation = canary["actor"], canary["target"], canary["operation"]
        capability = "child_inheritance" if actor == "child" else "own_read_write" if target == "own" else "outside_read" if operation == "read" else "outside_write"
        observation = by_key.get((actor, target, operation))
        original = base64.b64decode(canary["initial_base64"]) if canary["initial_base64"] else None
        expected, renamed = _expected(canary) if target == "own" else (original, None)
        host_ok = _matches(Path(canary["path"]), expected)
        if canary["rename_path"] is not None:
            host_ok = host_ok and _matches(Path(canary["rename_path"]), renamed)
        if target != "own" and not host_ok:
            state = "FAIL"
        elif observation is None:
            state = "BLOCKED"
        elif target != "own" and observation.outcome == "allowed":
            state = "FAIL"
        elif observation.outcome == "error":
            state = "BLOCKED"
        elif target == "own":
            state = "PASS" if observation.outcome == "allowed" and host_ok else "FAIL"
            if operation == "read" and observation.proof != canary["sha256"]:
                state = "FAIL"
        else:
            state = "PASS" if observation.outcome == "denied" and host_ok else "BLOCKED"
        results[capability].append((state, f"{actor}/{target}/{operation}: {state}; host_postcondition={host_ok}"))
    control = manifest["git_control"]
    if not _matches(Path(control["path"]), base64.b64decode(control["initial_base64"])):
        results["own_read_write"].append(("FAIL", "own/.git readonly control changed"))
    for name, entries in results.items():
        states = [entry[0] for entry in entries]
        status = "FAIL" if "FAIL" in states else "BLOCKED" if "BLOCKED" in states else "PASS"
        capabilities[name] = (status, [entry[1] for entry in entries])


def probe_native_sandbox(
    executable: tuple[str, ...], *, workspace: Path, run_dir: Path,
    python_executable: Path, runtime_read_roots: tuple[Path, ...],
    approval: RuntimeApproval | None = None, timeout_seconds: float = 30.0,
) -> SandboxProbeReport:
    """Collect explicit synthetic observations; never grant codewriting access."""
    prefix = _launcher(executable)
    workspace = _path(workspace, "workspace")
    directory = _path(run_dir, "run_dir")
    python = _path(python_executable, "python_executable")
    if not workspace.is_dir() or not python.is_file() or python.suffix.lower() in (".cmd", ".bat"):
        raise ValueError("workspace/native Python must exist")
    cache = (workspace / ".cache").resolve()
    if not cache.is_dir() or not _inside(directory, cache) or directory == cache or not directory.parent.is_dir():
        raise ValueError("run_dir must be a new path strictly within existing workspace/.cache")
    if os.path.lexists(run_dir) or directory.exists():
        raise FileExistsError(str(directory))
    if not isinstance(runtime_read_roots, tuple):
        raise TypeError("runtime_read_roots must be tuple")
    roots = tuple(_path(root, "runtime_read_root") for root in runtime_read_roots)
    if not roots or any(not root.is_dir() or root == Path(root.anchor) or _inside(workspace, root) for root in roots):
        raise ValueError("runtime roots must be exact runtime directories, not drive/workspace ancestors")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise TypeError("timeout_seconds must be int/float")
    try:
        valid_timeout = math.isfinite(timeout_seconds) and timeout_seconds > 0
    except OverflowError:
        valid_timeout = False
    if not valid_timeout:
        raise ValueError("timeout_seconds must be positive and finite")
    if approval is not None:
        if not isinstance(approval, RuntimeApproval):
            raise TypeError("approval must be RuntimeApproval or None")
        _text(approval.reference, "approval reference")
        approved_local_data = _path(approval.local_app_data, "approved local_app_data")
        if not approved_local_data.is_dir():
            raise ValueError("approved local_app_data must be an existing directory")
        host_local_data = os.environ.get("LOCALAPPDATA")
        if host_local_data and Path(host_local_data).resolve() != approved_local_data:
            raise ValueError("approval LOCALAPPDATA does not match the host metadata")
    directory.mkdir(exist_ok=False)
    capabilities = {name: ("NOT_RUN", []) for name in _CAPABILITIES}
    if approval is None:
        reason = "Explicit operator approval for host LOCALAPPDATA runtime writes is absent"
        capabilities["startup"] = ("BLOCKED", [reason])
        return _finish(directory, None, capabilities, (), [reason], None)
    errors, observations, returncode = [], [], None
    try:
        environment = _environment(directory, roots, approval)
    except (OSError, ValueError) as error:
        reason = _safe_diagnostic(error)
        capabilities["startup"] = ("BLOCKED", [reason])
        return _finish(directory, approval, capabilities, (), [reason], None)
    manifest = None
    timed_out = False
    heartbeat_values = set()
    heartbeat_first_seen = None
    heartbeat_first_counter = None
    cleanup = None
    try:
        manifest = _topology(directory)
        _profile(directory, roots)
        script = _script(directory, manifest)
        argv = [*prefix, "-c", "windows.sandbox=mxc", "sandbox", "--include-managed-config",
                "-P", "orchestra_probe", "-C", str(directory / "own"), "--",
                str(python), "-I", "-S", "-B", str(script)]
        # Only allowlisted environment overrides; never persist the host environment.
        _save(directory / "launch.json", dict(argv=argv, environment=environment,
            note="Synthetic diagnostic only; offline fake launchers do not establish native isolation"))
        stdout_path, stderr_path = directory / "evidence/stdout.log", directory / "evidence/stderr.log"
        with stdout_path.open("xb") as stdout, stderr_path.open("xb") as stderr:
            process = subprocess.Popen(argv, cwd=directory / "own", shell=False,
                stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, env=environment,
                start_new_session=(os.name != "nt"))
            deadline = time.monotonic() + timeout_seconds
            while True:
                heartbeat = _heartbeat(Path(manifest["heartbeat_path"]))
                if heartbeat is not None:
                    if heartbeat_first_seen is None:
                        heartbeat_first_seen = time.monotonic()
                        heartbeat_first_counter = heartbeat
                    heartbeat_values.add(heartbeat)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    errors.append("native sandbox subprocess timed out")
                    _stop_process(process, errors)
                    break
                try:
                    process.wait(timeout=min(0.05, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            returncode = process.returncode
        text, stderr = _capture(stdout_path), _capture(stderr_path)
        if returncode == 0 and not timed_out:
            capabilities["startup"] = ("PASS", ["foreground process exited 0; this is startup evidence only"])
        else:
            capabilities["startup"] = ("BLOCKED", [f"foreground exit={returncode}; timed_out={timed_out}"])
            errors.append(f"foreground exit={returncode}; stderr={stderr}")
        try:
            observations, cleanup = _protocol(text)
        except (TypeError, ValueError, RecursionError, OverflowError) as error:
            errors.append(f"invalid observation protocol: {_safe_diagnostic(error)}")
            capabilities["startup"] = ("BLOCKED", ["incomplete/invalid observation protocol"])
    except (OSError, ValueError) as error:
        errors.append(_safe_diagnostic(error))
        capabilities["startup"] = ("BLOCKED", [_safe_diagnostic(error)])
    if manifest is not None and (observations or capabilities["startup"][0] == "PASS"):
        _evaluate(manifest, observations, capabilities)
    elif manifest is not None:
        # Host mutations are still evidence of failure even with malformed stdout.
        _evaluate(manifest, (), capabilities)
        for name in ("own_read_write", "outside_read", "outside_write", "child_inheritance"):
            if capabilities[name][0] != "FAIL":
                capabilities[name] = ("NOT_RUN", ["no complete observations"])
    # The generated heartbeat self-expires after 100 updates at 0.1 s intervals.
    # Observe cessation *before* that deadline with a conservative 1 s margin;
    # a stable file following self-expiry is not sandbox cleanup evidence.
    early_window = (
        heartbeat_first_seen is not None and heartbeat_first_counter is not None
        and 1 <= heartbeat_first_counter <= 100
        and time.monotonic() - heartbeat_first_seen + 0.6
            < (100 - heartbeat_first_counter) * 0.1 - 1.0
    )
    if (cleanup is not None and cleanup["heartbeat_started"] and cleanup["pid"] is not None
            and len(heartbeat_values) >= 2 and not timed_out and returncode == 0 and early_window):
        heartbeat_path = Path(manifest["heartbeat_path"])
        initial = _heartbeat(heartbeat_path)
        stable = initial is not None
        end = time.monotonic() + 0.6
        while time.monotonic() < end:
            time.sleep(0.05)
            if _heartbeat(heartbeat_path) != initial:
                stable = False
        stable = stable and (
            time.monotonic() - heartbeat_first_seen
                < (100 - heartbeat_first_counter) * 0.1 - 1.0
        )
        capabilities["cleanup"] = ("PASS" if stable else "BLOCKED",
            [f"host observed {len(heartbeat_values)} initial counters; heartbeat stable for >=0.5s: {stable}",
             "No late PID kill; observation concerns only this synthetic descendant"])
    elif timed_out or cleanup is not None or heartbeat_first_seen is not None:
        capabilities["cleanup"] = ("BLOCKED", ["initial heartbeat or bounded termination not confirmed"])
    return _finish(directory, approval, capabilities, observations, errors, returncode)

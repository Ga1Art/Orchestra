"""One fixed, deterministic workflow with injected, trusted executors."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path


ROLES = ("architect", "developer", "qa_engineer", "reviewer")


@dataclass(frozen=True)
class CheckSpec:
    check_id: str
    argv: tuple[str, ...]
    timeout_seconds: float = 30.0


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    description: str
    workspace: Path
    instructions_dir: Path
    developer_paths: tuple[str, ...]
    qa_paths: tuple[str, ...]
    criteria: tuple[str, ...]
    checks: tuple[CheckSpec, ...]


@dataclass(frozen=True)
class AgentRequest:
    task_id: str
    role: str
    cycle: int
    description: str
    instructions: str
    workspace: Path
    write_paths: tuple[str, ...]
    artifact_dir: Path
    context: dict[str, object]


@dataclass(frozen=True)
class AgentReport:
    task_id: str
    role: str
    status: str
    summary: str
    artifacts: tuple[str, ...]
    checks: tuple[str, ...]
    issues: tuple[str, ...]
    next_step: str
    payload: dict[str, object]


@dataclass(frozen=True)
class CheckRequest:
    spec: CheckSpec
    workspace: Path
    artifact_dir: Path


@dataclass(frozen=True)
class CheckResult:
    check_id: str
    status: str
    returncode: int | None
    stdout: str
    stderr: str
    errors: tuple[str, ...]


@dataclass(frozen=True)
class WorkflowResult:
    task_id: str
    status: str
    cycle: int
    run_dir: Path
    reports: tuple[AgentReport, ...]
    checks: tuple[CheckResult, ...]
    issues: tuple[str, ...]


def _string(value, name, *, nonempty=False):
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str")
    if "\0" in value or (nonempty and not value.strip()):
        raise ValueError(f"invalid {name}")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError(f"{name} must be encodable as UTF-8") from error


def _strings(value, name, *, kind=tuple, nonempty=False, unique=False):
    if not isinstance(value, kind):
        raise TypeError(f"{name} must be {kind.__name__}")
    for item in value:
        _string(item, name, nonempty=nonempty)
    if unique and len(set(value)) != len(value):
        raise ValueError(f"duplicate {name}")


def _reject_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key}")
        result[key] = value
    return result


def _jsonable(value):
    """Produce ordinary JSON data, arrays included, with no mutable aliasing."""
    def default(item):
        if isinstance(item, Path):
            return str(item)
        raise TypeError(f"not JSON serializable: {type(item).__name__}")
    text = json.dumps(value, default=default, allow_nan=False, ensure_ascii=False)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError("JSON data must be encodable as UTF-8") from error
    return json.loads(text)


def _validate_report(report):
    if not isinstance(report, AgentReport):
        raise TypeError("runner must return AgentReport")
    for name in ("task_id", "role", "status", "summary", "next_step"):
        _string(getattr(report, name), name)
    if report.role not in ROLES or report.status not in ("completed", "blocked"):
        raise ValueError("invalid report role/status")
    for name in ("artifacts", "checks", "issues"):
        _strings(getattr(report, name), name)
    if not isinstance(report.payload, dict):
        raise TypeError("payload must be dict")
    _jsonable(asdict(report))
    payload = report.payload
    if report.status == "blocked":
        if not report.issues or not any(issue.strip() for issue in report.issues):
            raise ValueError("blocked report requires a reason")
        if not payload:
            return report
    elif report.role != "reviewer" and report.issues:
        raise ValueError("completed role has unresolved issues")
    if report.role == "architect":
        if set(payload) != {"plan", "developer_paths", "qa_paths", "criteria"}:
            raise ValueError("invalid architect payload fields")
        _string(payload["plan"], "plan", nonempty=True)
        for name in ("developer_paths", "qa_paths", "criteria"):
            _strings(payload[name], name, kind=list, nonempty=True, unique=True)
    elif report.role == "reviewer":
        if set(payload) != {"verdict", "accepted_criteria"}:
            raise ValueError("invalid reviewer payload fields")
        if payload["verdict"] not in ("approved", "changes_requested"):
            raise ValueError("invalid review verdict")
        _strings(payload["accepted_criteria"], "accepted_criteria", kind=list,
                 nonempty=True, unique=True)
    elif payload:
        raise ValueError("developer/QA payload must be empty")
    return report


def parse_agent_report(text: str) -> AgentReport:
    """Parse exactly one strict Orchestra report, never Markdown or Codex JSONL."""
    try:
        if not isinstance(text, str):
            raise ValueError("report must be JSON text")
        value = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_object)
        expected = set(AgentReport.__dataclass_fields__)
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError("invalid report fields")
        for name in ("artifacts", "checks", "issues"):
            _strings(value[name], name, kind=list)
            value[name] = tuple(value[name])
        return _validate_report(AgentReport(**value))
    except (TypeError, ValueError, RecursionError, OverflowError) as error:
        raise ValueError(f"invalid agent report: {error}") from error


def _path(value, name):
    if not isinstance(value, Path):
        raise TypeError(f"{name} must be Path")
    try:
        return value.resolve()
    except (OSError, RuntimeError) as error:
        raise ValueError(f"invalid {name}: {error}") from error


def _parts(path):
    return tuple(os.path.normcase(part) for part in path.parts)


def _inside(path, parent):
    a, b = _parts(path), _parts(parent)
    return a[:len(b)] == b


def _overlap(a, b):
    return _inside(a, b) or _inside(b, a)


def _validate_check_spec(spec):
    if not isinstance(spec, CheckSpec):
        raise TypeError("checks must contain CheckSpec")
    _string(spec.check_id, "check_id", nonempty=True)
    _strings(spec.argv, "argv", nonempty=True)
    if not spec.argv:
        raise ValueError("argv cannot be empty")
    if Path(spec.argv[0]).suffix.lower() in (".cmd", ".bat"):
        raise ValueError("batch checks are forbidden")
    timeout = spec.timeout_seconds
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be int/float")
    try:
        valid = math.isfinite(timeout) and timeout > 0
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError("timeout must be positive and finite")


def _preflight(task, run_dir):
    if not isinstance(task, TaskSpec):
        raise TypeError("task must be TaskSpec")
    _string(task.task_id, "task_id", nonempty=True)
    _string(task.description, "description", nonempty=True)
    _strings(task.criteria, "criteria", nonempty=True, unique=True)
    if not task.criteria:
        raise ValueError("criteria cannot be empty")
    workspace = _path(task.workspace, "workspace")
    instructions_dir = _path(task.instructions_dir, "instructions_dir")
    target = _path(run_dir, "run_dir")
    if not workspace.is_dir() or not instructions_dir.is_dir() or not _inside(instructions_dir, workspace):
        raise ValueError("workspace/instructions_dir must be existing workspace directories")
    if os.path.lexists(run_dir) or target.exists():
        raise FileExistsError(str(target))
    if not _inside(target, workspace) or not target.parent.is_dir():
        raise ValueError("run_dir requires existing parent inside workspace")
    protected = [workspace / name for name in (".git", ".codex", ".agents", ".aws")]
    protected = [p.resolve() for p in protected] + [instructions_dir]
    if any(_overlap(target, p) for p in protected):
        raise ValueError("run_dir intersects protected paths")
    scopes = []
    for name in ("developer_paths", "qa_paths"):
        values = getattr(task, name)
        _strings(values, name, nonempty=True, unique=True)
        for value in values:
            if "\\" in value or ":" in value or any(p in ("", ".", "..") for p in value.split("/")):
                raise ValueError(f"invalid scope: {value}")
            resolved = (workspace / value).resolve()
            if not _inside(resolved, workspace):
                raise ValueError("scope escapes workspace")
            if any(_overlap(resolved, p) for p in [*protected, target, *scopes]):
                raise ValueError("overlapping or protected scope")
            scopes.append(resolved)
    if not isinstance(task.checks, tuple):
        raise TypeError("checks must be tuple")
    for check in task.checks:
        _validate_check_spec(check)
    if len({c.check_id for c in task.checks}) != len(task.checks):
        raise ValueError("duplicate check_id")
    instructions = {}
    for role in ROLES:
        try:
            text = (instructions_dir / f"{role}.md").read_bytes().decode("utf-8")
        except (OSError, UnicodeError) as error:
            raise ValueError(f"cannot read instructions for {role}: {error}") from error
        if not text.strip():
            raise ValueError(f"empty instructions for {role}")
        instructions[role] = text
    return workspace, target, instructions


def _write_json(path, value):
    path.write_text(json.dumps(_jsonable(value), ensure_ascii=False, allow_nan=False,
                               indent=2), encoding="utf-8")


class _Run:
    """Main-thread-only journal writer and accumulated execution facts."""

    def __init__(self, task_id, directory):
        self.task_id, self.directory = task_id, directory
        self.state, self.cycle, self.seq = "created", 0, 0
        self.reports, self.checks, self.issues = [], [], []

    def event(self, event, data):
        self.seq += 1
        record = dict(seq=self.seq, timestamp=datetime.now(timezone.utc).isoformat(),
                      state=self.state, cycle=self.cycle, event=event, data=_jsonable(data))
        with (self.directory / "journal.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
        snapshot = dict(task_id=self.task_id, state=self.state, cycle=self.cycle,
                        last_seq=self.seq, reports=[asdict(r) for r in self.reports],
                        checks=[asdict(c) for c in self.checks], issues=self.issues)
        temporary = self.directory / "state.json.tmp"
        _write_json(temporary, snapshot)
        os.replace(temporary, self.directory / "state.json")

    def transition(self, state):
        self.state = state
        self.event("transition", {"state": state})

    def error(self, reason):
        # Exceptions are untrusted diagnostic text, unlike accepted report data.
        # Escape lone surrogates rather than corrupting or rejecting the journal.
        reason = reason.encode("utf-8", errors="backslashreplace").decode("utf-8")
        self.issues.append(reason)
        self.event("error", {"reason": reason})

    def finish(self, status):
        self.transition(status)
        return WorkflowResult(self.task_id, status, self.cycle, self.directory,
                              tuple(self.reports), tuple(self.checks), tuple(self.issues))


class Orchestrator:
    def __init__(self, agent_runner, check_runner):
        if not callable(agent_runner) or not callable(check_runner):
            raise TypeError("runners must be callable")
        self.agent_runner, self.check_runner = agent_runner, check_runner

    def run(self, task: TaskSpec, *, run_dir: Path) -> WorkflowResult:
        workspace, target, instructions = _preflight(task, run_dir)
        target.mkdir(exist_ok=False)
        for name in ("instructions", "requests", "reports", "agents", "checks"):
            (target / name).mkdir()
        for role, text in instructions.items():
            (target / "instructions" / f"{role}.md").write_text(text, encoding="utf-8", newline="")
        run = _Run(task.task_id, target)
        run.transition("created")
        if not task.checks:
            run.error("no mandatory checks configured")
            return run.finish("blocked")

        def request(role, context):
            scopes = task.developer_paths if role == "developer" else task.qa_paths if role == "qa_engineer" else ()
            req = AgentRequest(task.task_id, role, run.cycle, task.description,
                               instructions[role], workspace, scopes,
                               target / "agents" / f"{role}-{run.cycle}", _jsonable(context))
            _write_json(target / "requests" / f"{role}-{run.cycle}.json", asdict(req))
            run.event("agent_started", {"role": role, "artifact_dir": str(req.artifact_dir)})
            return req

        def accept_report(role, report=None, error=None):
            if error is not None:
                run.error(f"{role} runner exception: {error}")
                return None
            try:
                _validate_report(report)
                if report.task_id != task.task_id or report.role != role:
                    raise ValueError("report task_id/role mismatch")
                if report.status == "completed" and role == "architect":
                    for key in ("developer_paths", "qa_paths", "criteria"):
                        if set(report.payload[key]) != set(getattr(task, key)):
                            raise ValueError(f"architect changed {key}")
                if report.status == "completed" and role == "reviewer":
                    if not set(report.payload["accepted_criteria"]).issubset(task.criteria):
                        raise ValueError("reviewer returned unknown criteria")
                # Snapshot caller-owned payload containers before keeping history.
                # Frozen dataclasses alone do not detach their nested dictionaries.
                detached = _jsonable(asdict(report))
                for name in ("artifacts", "checks", "issues"):
                    detached[name] = tuple(detached[name])
                report = AgentReport(**detached)
            except (TypeError, ValueError, RecursionError, OverflowError) as failure:
                run.error(f"{role} invalid report: {failure}")
                return None
            run.reports.append(report)
            _write_json(target / "reports" / f"{role}-{run.cycle}.json", asdict(report))
            run.event("agent_result", {"role": role, "report": asdict(report)})
            if report.status == "blocked":
                run.error(f"{role} blocked: {'; '.join(report.issues)}")
                return None
            return report

        def call(role, context):
            req = request(role, context)
            try:
                report = self.agent_runner(req)
            except Exception as error:
                return accept_report(role, error=error)
            return accept_report(role, report)

        run.transition("architect")
        architecture = call("architect", dict(criteria=task.criteria,
            developer_paths=task.developer_paths, qa_paths=task.qa_paths,
            checks=[asdict(c) for c in task.checks]))
        if architecture is None:
            return run.finish("blocked")
        architecture_data = _jsonable(asdict(architecture))
        run.transition("implementation")
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = []
            for role in ("developer", "qa_engineer"):
                req = request(role, {"architecture": architecture_data})
                futures.append((role, pool.submit(self.agent_runner, req)))
            pair = []
            for role, future in futures:
                try:
                    report = future.result()
                except Exception as error:
                    pair.append(accept_report(role, error=error))
                else:
                    pair.append(accept_report(role, report))
        developer, qa = pair
        if developer is None or qa is None:
            return run.finish("blocked")

        while True:
            run.transition("checks")
            current_checks, unreliable = [], False
            for index, spec in enumerate(task.checks):
                req = CheckRequest(spec, workspace, target / "checks" / f"cycle-{run.cycle}-{index}")
                run.event("check_started", {"check_id": spec.check_id, "request": asdict(req)})
                try:
                    result = self.check_runner(req)
                except Exception as error:
                    run.error(f"check {spec.check_id} runner exception: {error}")
                    unreliable = True
                    continue
                try:
                    if not isinstance(result, CheckResult):
                        raise TypeError("runner must return CheckResult")
                    _string(result.check_id, "check_id")
                    _string(result.status, "status")
                    if not isinstance(result.stdout, str) or not isinstance(result.stderr, str):
                        raise TypeError("stdout/stderr must be str")
                    _strings(result.errors, "errors")
                    if result.check_id != spec.check_id or result.status not in ("completed", "blocked", "timed_out"):
                        raise ValueError("invalid check id/status")
                    if result.returncode is not None and type(result.returncode) is not int:
                        raise TypeError("invalid returncode")
                    _jsonable(asdict(result))
                except (TypeError, ValueError, RecursionError, OverflowError) as error:
                    run.error(f"check {spec.check_id} exception/protocol error: {error}")
                    unreliable = True
                    continue
                run.checks.append(result)
                current_checks.append(result)
                run.event("check_result", {"result": asdict(result)})
                if result.status != "completed" or result.returncode is None or result.errors:
                    run.error(f"unreliable check {spec.check_id}: {result.status}, {result.errors}")
                    unreliable = True
            if unreliable:
                return run.finish("blocked")
            run.transition("review")
            reviewer = call("reviewer", dict(architecture=architecture_data,
                developer=asdict(developer), qa_engineer=asdict(qa),
                checks=[asdict(c) for c in current_checks]))
            if reviewer is None:
                return run.finish("blocked")
            failures = [c.check_id for c in current_checks if c.returncode != 0]
            missing = [c for c in task.criteria if c not in reviewer.payload["accepted_criteria"]]
            verdict = reviewer.payload["verdict"]
            if not failures and not missing and verdict == "approved" and not reviewer.issues:
                return run.finish("accepted")
            feedback = dict(check_failures=failures, review_issues=list(reviewer.issues),
                            verdict=verdict, missing_criteria=missing)
            if run.cycle == 3:
                run.error(f"fix limit exhausted: {feedback}")
                return run.finish("incomplete")
            run.cycle += 1
            run.transition("fix")
            developer = call("developer", dict(architecture=architecture_data,
                feedback=feedback, checks=[asdict(c) for c in current_checks]))
            if developer is None:
                return run.finish("blocked")

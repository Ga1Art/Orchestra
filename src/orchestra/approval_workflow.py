"""Persistent human checkpoint over accepted workflows and candidate review.

One trusted operator, stopped producers/editors, no authentication or crash
recovery. Marked applications are never retried or inferred from source bytes.
"""

from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import tempfile

from . import candidates as _v7
from .candidates import ApplyApproval, CheckEvidence, apply_candidate, prepare_review
from .orchestrator import (
    AgentReport, CheckResult, CheckSpec, TaskSpec, WorkflowResult,
    _strings, _validate_check_spec, _validate_report, parse_agent_report,
)


@dataclass(frozen=True)
class ApprovalDecision:
    action: str
    digest: str
    reference: str


@dataclass(frozen=True)
class ApprovalState:
    status: str
    approval_dir: Path
    approval_digest: str | None
    plan: Path | None
    errors: tuple[str, ...]


_BINDING = {"schema_version", "task_id", "workspace", "source_repo", "candidate_dir",
            "task_sha256", "workflow_sha256", "plan_digest", "candidate_digest", "approval_digest"}
_TERMINAL = {"rejected", "applied", "conflict", "rolled_back", "rollback_failed", "needs_manual"}
_MAPPING = {"applied": "applied", "blocked": "conflict", "rolled_back": "rolled_back",
            "rollback_failed": "rollback_failed"}


def _diagnostic(error):
    return str(error).encode("utf-8", errors="backslashreplace").decode("utf-8")


def _version(value, fields):
    _v7._keys(value, fields)
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("unsupported schema_version")


def _digest(value):
    if not isinstance(value, str) or not _v7._HEX.fullmatch(value):
        raise ValueError("invalid lowercase SHA256 digest")


def _errors(value):
    if not isinstance(value, list) or len(value) > 1000:
        raise ValueError("errors must be a bounded array")
    for item in value:
        _v7._text(item, "error")


def _write(path, value, *, durable=False):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    if len(data) > _v7._LIMIT:
        raise ValueError("JSON snapshot exceeds 8 MiB")
    _v7._ancestors(path.absolute())
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        if durable:
            os.fsync(stream.fileno())


def _snapshot(directory, status, digest, errors=()):
    value = dict(schema_version=1, status=status, approval_digest=digest, errors=list(errors))
    _v7._ancestors(directory / "state.json")
    fd, name = tempfile.mkstemp(prefix=".state-", suffix=".json", dir=directory)
    with os.fdopen(fd, "wb") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(name, directory / "state.json")


def _as_json(value):
    def default(item):
        if isinstance(item, Path):
            return str(item)
        raise TypeError("unsupported snapshot value")
    data = json.dumps(asdict(value), default=default, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(data) > _v7._LIMIT:
        raise ValueError("workflow/task snapshot exceeds 8 MiB")
    return json.loads(data)


def _path_in(value, workspace, name):
    path = _v7._path(value, name)
    _v7._within(path, workspace)
    return path


def _check(result):
    if not isinstance(result, CheckResult):
        raise TypeError("workflow checks must contain CheckResult")
    _v7._text(result.check_id, "check_id", nonempty=True)
    if result.status not in ("completed", "blocked", "timed_out") or not isinstance(result.status, str):
        raise ValueError("invalid check status")
    if result.returncode is not None and type(result.returncode) is not int:
        raise ValueError("invalid check returncode")
    for output in (result.stdout, result.stderr):
        if not isinstance(output, str):
            raise TypeError("check output must be str")
        output.encode("utf-8")
    _strings(result.errors, "check errors")


def _workflow(task, result, workspace):
    """Validate the trusted caller's structured facts, never role narrative."""
    _v7._text(task.task_id, "task_id", nonempty=True)
    _v7._text(task.description, "description", nonempty=True)
    _strings(task.criteria, "criteria", nonempty=True, unique=True)
    if not task.criteria:
        raise ValueError("criteria cannot be empty")
    producer = _path_in(task.workspace, workspace, "producer workspace")
    instructions = _path_in(task.instructions_dir, workspace, "instructions directory")
    if not _v7._inside(instructions, producer):
        raise ValueError("instructions must be inside producer workspace")
    scopes = []
    for paths in (task.developer_paths, task.qa_paths):
        _strings(paths, "role write paths", nonempty=True, unique=True)
        scopes.extend(paths)
    _v7._paths(scopes)
    if not isinstance(task.checks, tuple) or not task.checks or len(task.checks) > 1000:
        raise ValueError("task checks must be nonempty bounded tuple")
    for spec in task.checks:
        _validate_check_spec(spec)
    if len({s.check_id for s in task.checks}) != len(task.checks):
        raise ValueError("duplicate check_id")
    if (result.task_id != task.task_id or result.status != "accepted"
            or type(result.cycle) is not int or not 0 <= result.cycle <= 3):
        raise ValueError("workflow must be accepted with matching id and cycle 0..3")
    _strings(result.issues, "workflow issues")
    if result.issues:
        raise ValueError("accepted workflow has unresolved issues")
    run_dir = _path_in(result.run_dir, workspace, "workflow run directory")
    if not isinstance(result.reports, tuple) or len(result.reports) > 1000:
        raise ValueError("invalid report collection")
    reviewers = []
    for report in result.reports:
        _validate_report(report)
        if report.task_id != task.task_id:
            raise ValueError("report task_id mismatch")
        if report.role == "reviewer":
            reviewers.append(report)
    if not reviewers:
        raise ValueError("accepted workflow needs a reviewer")
    reviewer = reviewers[-1]
    if (reviewer.status != "completed" or reviewer.issues or reviewer.payload["verdict"] != "approved"
            or set(reviewer.payload["accepted_criteria"]) != set(task.criteria)):
        raise ValueError("last reviewer has not accepted all criteria")
    if not isinstance(result.checks, tuple) or len(result.checks) > 4000:
        raise ValueError("invalid check history")
    for check in result.checks:
        _check(check)
    latest = result.checks[-len(task.checks):]
    if len(latest) != len(task.checks):
        raise ValueError("missing final check group")
    evidence = []
    for spec, check in zip(task.checks, latest):
        if (check.check_id != spec.check_id or check.status != "completed"
                or type(check.returncode) is not int or check.returncode != 0 or check.errors):
            raise ValueError("final check group is not successful/matching")
        text = json.dumps(dict(check_id=check.check_id, status=check.status,
            stdout=check.stdout, stderr=check.stderr, errors=list(check.errors)),
            ensure_ascii=False, allow_nan=False)
        evidence.append(CheckEvidence(spec.argv, check.returncode, text))
    _v7._evidence(tuple(evidence))
    return replace(task, workspace=producer, instructions_dir=instructions), replace(result, run_dir=run_dir), tuple(evidence)


def _decode_task(value):
    _v7._keys(value, set(TaskSpec.__dataclass_fields__))
    for name in ("workspace", "instructions_dir"):
        _v7._text(value[name], name, nonempty=True)
    for name in ("developer_paths", "qa_paths", "criteria", "checks"):
        if not isinstance(value[name], list):
            raise ValueError("invalid task array")
    specs = []
    for check in value["checks"]:
        _v7._keys(check, set(CheckSpec.__dataclass_fields__))
        if not isinstance(check["argv"], list):
            raise ValueError("check argv must be array")
        specs.append(CheckSpec(check["check_id"], tuple(check["argv"]), check["timeout_seconds"]))
    return TaskSpec(value["task_id"], value["description"], Path(value["workspace"]),
        Path(value["instructions_dir"]), tuple(value["developer_paths"]), tuple(value["qa_paths"]),
        tuple(value["criteria"]), tuple(specs))


def _decode_workflow(value):
    _v7._keys(value, set(WorkflowResult.__dataclass_fields__))
    _v7._text(value["run_dir"], "run_dir", nonempty=True)
    for name in ("reports", "checks", "issues"):
        if not isinstance(value[name], list):
            raise ValueError("invalid workflow array")
    reports = tuple(parse_agent_report(json.dumps(r, ensure_ascii=False, allow_nan=False)) for r in value["reports"])
    checks = []
    for check in value["checks"]:
        _v7._keys(check, set(CheckResult.__dataclass_fields__))
        if not isinstance(check["errors"], list):
            raise ValueError("check errors must be array")
        checks.append(CheckResult(check["check_id"], check["status"], check["returncode"],
                                  check["stdout"], check["stderr"], tuple(check["errors"])))
    return WorkflowResult(value["task_id"], value["status"], value["cycle"], Path(value["run_dir"]),
                          reports, tuple(checks), tuple(value["issues"]))


def prepare_approval(task: TaskSpec, result: WorkflowResult, candidate_dir: Path, *,
                     source_repo: Path, workspace: Path, approval_dir: Path,
                     git_executable: str = "git", timeout_seconds: float = 30.0) -> ApprovalState:
    if not isinstance(task, TaskSpec) or not isinstance(result, WorkflowResult):
        raise TypeError("prepare requires TaskSpec and WorkflowResult")
    workspace, directory = _v7._arguments(workspace, approval_dir, git_executable, timeout_seconds)
    source = _path_in(source_repo, workspace, "source repo")
    candidate = _path_in(candidate_dir, workspace, "candidate directory")
    if not source.is_dir() or not candidate.is_dir():
        raise ValueError("source/candidate directories must exist")
    producer = _path_in(task.workspace, workspace, "producer workspace")
    workflow_dir = _path_in(result.run_dir, workspace, "workflow directory")
    if (any(_v7._overlap(directory, p) for p in (candidate, producer, workflow_dir))
            or _v7._inside(source, directory)):
        raise ValueError("ticket intersects candidate/producer/workflow/source")
    try:
        task, result, evidence = _workflow(task, result, workspace)
        manifest, _content, candidate_digest = _v7._bundle(candidate, source, workspace)
        if _v7._path(Path(manifest["workspace"]), "manifest producer") != producer:
            raise ValueError("candidate producer does not match task workspace")
        task_data, workflow_data = _as_json(task), _as_json(result)
    except Exception as error:
        return ApprovalState("blocked", directory, None, None, (_diagnostic(error),))
    if any(_v7._overlap(directory, source / change["path"]) for change in manifest["changes"]):
        raise ValueError("whole ticket intersects source target")
    directory.mkdir(exist_ok=False)
    _write(directory / "task.json", task_data)
    _write(directory / "workflow.json", workflow_data)
    review = prepare_review(candidate, source_repo=source, workspace=workspace,
                            review_dir=directory / "review", check_evidence=evidence,
                            git_executable=git_executable, timeout_seconds=timeout_seconds)
    if review.status != "reviewed":
        return ApprovalState("blocked", directory, None, None, tuple(review.errors))
    plan, _source, _candidate, _snapshots, _raw = _v7._plan(review.plan, workspace)
    body = dict(schema_version=1, task_id=task.task_id, workspace=str(workspace),
        source_repo=str(source), candidate_dir=str(candidate),
        task_sha256=_v7._hash(_v7._bounded(directory / "task.json")),
        workflow_sha256=_v7._hash(_v7._bounded(directory / "workflow.json")),
        plan_digest=review.plan_digest, candidate_digest=candidate_digest)
    if plan["candidate_digest"] != candidate_digest:
        return ApprovalState("blocked", directory, None, None, ("candidate changed during staging",))
    digest = _v7._hash(_v7._canonical(body))
    _write(directory / "binding.json", dict(body, approval_digest=digest))
    _snapshot(directory, "pending_approval", digest)
    return ApprovalState("pending_approval", directory, digest, review.plan, ())


def _ticket_path(approval_dir, workspace):
    workspace = _v7._path(workspace, "workspace")
    directory = _v7._path(approval_dir, "approval_dir")
    if not workspace.is_dir() or not directory.is_dir():
        raise ValueError("workspace/ticket directory must exist")
    cache = _v7._path(workspace / ".cache", "cache")
    if directory == cache or not _v7._inside(directory, cache):
        raise ValueError("ticket must be strictly within workspace/.cache")
    return workspace, directory


def _decision(value, digest):
    _version(value, {"schema_version", "action", "digest", "reference"})
    if value["action"] not in ("approve", "reject"):
        raise ValueError("invalid decision action")
    _digest(value["digest"])
    if value["digest"] != digest:
        raise ValueError("decision digest mismatch")
    _v7._text(value["reference"], "reference", nonempty=True)


def _load(directory, workspace):
    """Read immutable binding and receipts, without checking source applicability."""
    binding, _ = _v7._json(directory / "binding.json")
    _version(binding, _BINDING)
    for name in ("task_sha256", "workflow_sha256", "plan_digest", "candidate_digest", "approval_digest"):
        _digest(binding[name])
    body = {k:v for k,v in binding.items() if k != "approval_digest"}
    digest = _v7._hash(_v7._canonical(body))
    if digest != binding["approval_digest"]:
        raise ValueError("binding digest mismatch")
    for name in ("workspace", "source_repo", "candidate_dir", "task_id"):
        _v7._text(binding[name], name, nonempty=True)
    if _v7._path(Path(binding["workspace"]), "binding workspace") != workspace:
        raise ValueError("binding workspace mismatch")
    source = _path_in(Path(binding["source_repo"]), workspace, "source")
    candidate = _path_in(Path(binding["candidate_dir"]), workspace, "candidate")
    task_json, task_raw = _v7._json(directory / "task.json")
    workflow_json, workflow_raw = _v7._json(directory / "workflow.json")
    if _v7._hash(task_raw) != binding["task_sha256"] or _v7._hash(workflow_raw) != binding["workflow_sha256"]:
        raise ValueError("task/workflow snapshot changed")
    task, result, evidence = _workflow(_decode_task(task_json), _decode_workflow(workflow_json), workspace)
    if task.task_id != binding["task_id"]:
        raise ValueError("binding task mismatch")
    if (any(_v7._overlap(directory, p) for p in (candidate, task.workspace, result.run_dir))
            or _v7._inside(source, directory)):
        raise ValueError("ticket intersects immutable workflow paths")
    plan_path = directory / "review/plan.json"
    plan, plan_source, plan_candidate, _snapshots, _raw = _v7._plan(plan_path, workspace)
    if (plan_source != source or plan_candidate != candidate or plan["plan_digest"] != binding["plan_digest"]
            or plan["candidate_digest"] != binding["candidate_digest"]):
        raise ValueError("plan/binding mismatch")
    if plan["check_evidence"] != _v7._evidence(evidence):
        raise ValueError("plan evidence is not derived from final workflow checks")
    if any(_v7._overlap(directory, source / c["path"]) for c in plan["changes"]):
        raise ValueError("ticket intersects source target")
    state, _ = _v7._json(directory / "state.json")
    _version(state, {"schema_version", "status", "approval_digest", "errors"})
    _errors(state["errors"])
    if state["approval_digest"] != digest or state["status"] not in _TERMINAL | {"pending_approval", "apply_started", "blocked"}:
        raise ValueError("invalid state snapshot")
    decision_path, marker_path, outcome_path = (directory / n for n in ("decision.json", "apply-started.json", "outcome.json"))
    decision = None
    if os.path.lexists(decision_path):
        decision, _ = _v7._json(decision_path)
        _decision(decision, digest)
    marker = None
    if os.path.lexists(marker_path):
        marker, _ = _v7._json(marker_path)
        _version(marker, {"schema_version", "approval_digest", "plan_digest"})
        if marker["approval_digest"] != digest or marker["plan_digest"] != binding["plan_digest"] or decision is None or decision["action"] != "approve":
            raise ValueError("invalid apply marker")
    if os.path.lexists(outcome_path):
        outcome, _ = _v7._json(outcome_path)
        _version(outcome, {"schema_version", "status", "approval_digest", "apply_status", "journal", "errors"})
        _errors(outcome["errors"])
        if decision is None or outcome["approval_digest"] != digest or outcome["journal"] not in (None, "apply/journal.jsonl"):
            raise ValueError("invalid terminal receipt")
        if outcome["status"] == "rejected":
            if decision["action"] != "reject" or marker is not None or outcome["apply_status"] is not None or outcome["journal"] is not None or outcome["errors"]:
                raise ValueError("invalid rejection receipt")
        elif outcome["status"] == "needs_manual":
            if decision["action"] != "approve" or marker is None or outcome["apply_status"] is not None or not outcome["errors"]:
                raise ValueError("invalid manual receipt")
        elif (decision["action"] != "approve" or marker is None or outcome["apply_status"] not in _MAPPING
              or _MAPPING[outcome["apply_status"]] != outcome["status"]
              or outcome["apply_status"] != "blocked" and outcome["journal"] != "apply/journal.jsonl"
              or (outcome["status"] != "applied" and not outcome["errors"])
              or (outcome["status"] == "applied" and outcome["errors"])):
            raise ValueError("invalid application receipt")
        return ApprovalState(outcome["status"], directory, digest, plan_path, tuple(outcome["errors"])), binding, decision
    if decision is not None:
        if decision["action"] == "reject":
            return ApprovalState("rejected", directory, digest, plan_path, ()), binding, decision
        return ApprovalState("needs_manual", directory, digest, plan_path, ("approve decision has no terminal receipt; no automatic retry",)), binding, decision
    if marker is not None or state["status"] != "pending_approval":
        raise ValueError("non-pending state lacks a decision/receipt")
    return ApprovalState("pending_approval", directory, digest, plan_path, ()), binding, None


def _load_safe(directory, workspace):
    try:
        return _load(directory, workspace)
    except Exception as error:
        begun = os.path.lexists(directory / "apply-started.json")
        if os.path.lexists(directory / "decision.json"):
            # A damaged decision cannot safely be assumed to have been a reject.
            begun = True
        status = "needs_manual" if begun else "blocked"
        return ApprovalState(status, directory, None, None, (_diagnostic(error),)), None, None


def load_approval(approval_dir: Path, *, workspace: Path) -> ApprovalState:
    workspace, directory = _ticket_path(approval_dir, workspace)
    return _load_safe(directory, workspace)[0]


def decide_approval(approval_dir: Path, decision: ApprovalDecision | None = None, *,
                    workspace: Path, git_executable: str = "git", timeout_seconds: float = 30.0) -> ApprovalState:
    workspace, directory = _ticket_path(approval_dir, workspace)
    if decision is None:
        return _load_safe(directory, workspace)[0]
    if not isinstance(decision, ApprovalDecision):
        raise TypeError("decision must be ApprovalDecision/None")
    _v7._text(decision.action, "action", nonempty=True)
    _digest(decision.digest)
    _v7._text(decision.reference, "reference", nonempty=True)
    if decision.action not in ("approve", "reject"):
        raise ValueError("action must be approve/reject")
    # Validate execution arguments without creating a directory or invoking Git.
    _v7._arguments(workspace, directory / "apply", git_executable, timeout_seconds) if not os.path.lexists(directory / "apply") else None
    state, binding, existing = _load_safe(directory, workspace)
    if binding is None:
        return state
    if decision.digest != state.approval_digest:
        return ApprovalState("blocked", directory, state.approval_digest, state.plan, ("approval digest mismatch",))
    if existing is not None:
        if (decision.action, decision.digest, decision.reference) != (existing["action"], existing["digest"], existing["reference"]):
            return ApprovalState("blocked", directory, state.approval_digest, state.plan, ("conflicting replay decision",))
        return state
    if state.status != "pending_approval":
        return state
    _write(directory / "decision.json", dict(schema_version=1, **asdict(decision)), durable=True)
    digest = state.approval_digest
    if decision.action == "reject":
        _write(directory / "outcome.json", dict(schema_version=1, status="rejected", approval_digest=digest,
            apply_status=None, journal=None, errors=[]), durable=True)
        _snapshot(directory, "rejected", digest)
        return ApprovalState("rejected", directory, digest, state.plan, ())
    _write(directory / "apply-started.json", dict(schema_version=1, approval_digest=digest,
                                               plan_digest=binding["plan_digest"]), durable=True)
    _snapshot(directory, "apply_started", digest)
    try:
        result = apply_candidate(state.plan, workspace=workspace, apply_dir=directory / "apply",
            approval=ApplyApproval(binding["plan_digest"], decision.reference),
            git_executable=git_executable, timeout_seconds=timeout_seconds)
    except Exception as error:
        status, apply_status, journal, errors = "needs_manual", None, None, (_diagnostic(error),)
    else:
        try:
            if result.status not in _MAPPING or not isinstance(result.errors, tuple):
                raise ValueError("invalid apply status/errors")
            for error in result.errors:
                _v7._text(error, "apply error")
            expected_journal = directory / "apply/journal.jsonl"
            if result.journal not in (None, expected_journal):
                raise ValueError("invalid apply journal path")
            if result.status != "blocked" and result.journal != expected_journal:
                raise ValueError("completed application requires its journal")
            if result.status == "applied" and result.errors:
                raise ValueError("applied result has errors")
        except (TypeError, ValueError, AttributeError) as error:
            status, apply_status, journal, errors = "needs_manual", None, None, ("invalid apply result",)
        else:
            status, apply_status, errors = _MAPPING[result.status], result.status, result.errors
            journal = "apply/journal.jsonl" if result.journal == directory / "apply/journal.jsonl" else None
            if status != "applied" and not errors:
                errors = ("application refused without diagnostic",)
    _write(directory / "outcome.json", dict(schema_version=1, status=status, approval_digest=digest,
        apply_status=apply_status, journal=journal, errors=list(errors)), durable=True)
    _snapshot(directory, status, digest, errors)
    return ApprovalState(status, directory, digest, state.plan, tuple(errors))

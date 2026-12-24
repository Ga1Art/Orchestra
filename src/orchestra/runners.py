"""Concrete executors; the workflow core only decides when to invoke them."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess

from .orchestrator import (
    AgentReport, AgentRequest, CheckRequest, CheckResult, parse_agent_report,
    _validate_check_spec, _jsonable,
)
from .providers.codex import CodexAdapter, _stop_process


_LIMIT = 8 * 1024 * 1024


class SubprocessCheckRunner:
    """Run trusted commands; bound memory and timeout, not disk growth."""

    def __call__(self, request: CheckRequest) -> CheckResult:
        _validate_check_spec(request.spec)
        spec = request.spec
        resolved = shutil.which(spec.argv[0])
        if resolved is not None and Path(resolved).suffix.lower() in (".cmd", ".bat"):
            return CheckResult(spec.check_id, "blocked", None, "", "",
                               ("resolved batch checks are forbidden",))
        errors, output = [], ["", ""]
        process, timed_out = None, False
        paths = [request.artifact_dir / "stdout.log", request.artifact_dir / "stderr.log"]
        try:
            request.artifact_dir.mkdir(exist_ok=False)
        except OSError as error:
            return CheckResult(spec.check_id, "blocked", None, "", "", (str(error),))
        try:
            with paths[0].open("xb") as stdout, paths[1].open("xb") as stderr:
                process = subprocess.Popen(
                    list(spec.argv), shell=False, cwd=request.workspace,
                    stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                    start_new_session=(os.name != "nt"),
                )
                try:
                    process.wait(timeout=spec.timeout_seconds)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    errors.append("check subprocess timed out")
                    _stop_process(process, errors)
        except OSError as error:
            errors.append(f"check launch/artifact error: {error}")
        for index, path in enumerate(paths):
            try:
                with path.open("rb") as stream:
                    data = stream.read(_LIMIT + 1)
                if len(data) > _LIMIT:
                    errors.append(f"{path.name} exceeds 8 MiB")
                output[index] = data[:_LIMIT].decode("utf-8", errors="replace")
            except OSError as error:
                errors.append(f"cannot read {path.name}: {error}")
        return CheckResult(
            spec.check_id, "timed_out" if timed_out else "blocked" if errors else "completed",
            process.returncode if process is not None else None,
            output[0], output[1], tuple(errors),
        )


def _blocked(request, reason):
    return AgentReport(request.task_id, request.role, "blocked", "Runner blocked",
                       (), (), (reason,), "Resolve the reported limitation", {})


class CodexAgentRunner:
    def __init__(self, adapter: CodexAdapter, timeout_seconds: float = 120.0):
        self.adapter, self.timeout_seconds = adapter, timeout_seconds

    def __call__(self, request: AgentRequest) -> AgentReport:
        if request.write_paths:
            return _blocked(request, "Codex adapter is read-only; nonempty write_paths are unsupported")
        schema = {
            "type": "object", "additionalProperties": False,
            "required": list(AgentReport.__dataclass_fields__),
            "properties": {
                "task_id": {"type": "string", "const": request.task_id},
                "role": {"type": "string", "const": request.role},
                "status": {"enum": ["completed", "blocked"]},
                "summary": {"type": "string"},
                "artifacts": {"type": "array", "items": {"type": "string"}},
                "checks": {"type": "array", "items": {"type": "string"}},
                "issues": {"type": "array", "items": {"type": "string"}},
                "next_step": {"type": "string"},
                "payload": {"type": "object"},
            },
        }
        protocol = (
            "Return only one strict JSON object, no Markdown, NaN, Infinity or duplicate keys. "
            "For completed architect payload use exactly plan (nonempty string), developer_paths, "
            "qa_paths, criteria (arrays matching agreed context). Developer and QA payload is {}. "
            "Completed reviewer payload has exactly verdict (approved or changes_requested) and "
            "accepted_criteria (unique array of agreed criteria). Blocked may use {} but requires "
            "issues explaining the reason. Do not claim real checks from narrative assertions."
        )
        prompt = request.instructions + "\n\n" + protocol + "\nREQUEST:\n" + json.dumps(
            _jsonable({key: value for key, value in asdict(request).items() if key != "instructions"}), ensure_ascii=False, allow_nan=False,
        ) + "\nREPORT JSON SCHEMA:\n" + json.dumps(schema, ensure_ascii=False)
        try:
            result = self.adapter.run(prompt, cwd=request.workspace,
                                      artifact_dir=request.artifact_dir,
                                      timeout_seconds=self.timeout_seconds)
            if result.status != "success":
                return _blocked(request, f"CLI {result.status}, exit={result.returncode}: {result.errors}; {result.stderr}")
            report = parse_agent_report(result.final_message)
            if report.task_id != request.task_id or report.role != request.role:
                return _blocked(request, "CLI report task_id/role mismatch")
            return report
        except Exception as error:
            return _blocked(request, f"Codex runner error: {error}")

"""Persistent approval CLI. Demo callbacks are scripted, not AI agents."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import subprocess
import sys

from orchestra.approval_workflow import (
    ApprovalDecision, decide_approval, load_approval, prepare_approval,
)
from orchestra.orchestrator import AgentReport, CheckSpec, Orchestrator, TaskSpec
from orchestra.runners import SubprocessCheckRunner
from orchestra.workspaces import GitWorkspaceManager


class ScriptedAgentRunner:
    """Fixed synthetic fixture operations, without model or network access."""

    def __call__(self, request):
        if request.role == "architect":
            payload = dict(plan="Scripted fixture and real subprocess checkpoint",
                developer_paths=request.context["developer_paths"], qa_paths=request.context["qa_paths"],
                criteria=request.context["criteria"])
        elif request.role == "developer":
            (request.workspace / "a.txt").write_bytes(b"new\n")
            (request.workspace / "gone.txt").unlink()
            (request.workspace / "new.txt").write_bytes(b"hello\n")
            payload = {}
        elif request.role == "reviewer":
            payload = dict(verdict="approved", accepted_criteria=request.context["architecture"]["payload"]["criteria"])
        else:
            payload = {}
        return AgentReport(request.task_id, request.role, "completed", "Scripted demo, not an AI invocation",
                           (), (), (), "Continue synthetic demonstration", payload)


def _demo(workspace, run_dir):
    # Filled by the same strict public workflow/review APIs used by applications.
    from orchestra import candidates as validators
    workspace, directory = validators._arguments(workspace, run_dir, "git", 30.0)
    directory.mkdir(exist_ok=False)
    source, managed = directory / "source", directory / "managed"
    source.mkdir()
    managed.mkdir()
    hooks = directory / "empty-hooks"
    hooks.mkdir()
    def git(*args):
        return subprocess.run(["git", "-c", f"core.hooksPath={hooks}", "-c", "core.autocrlf=false", "-c", "core.eol=lf", *args],
            cwd=source, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
            timeout=30, check=True).stdout
    git("init")
    (source / "a.txt").write_bytes(b"old\n")
    (source / "gone.txt").write_bytes(b"bye\n")
    (source / ".gitignore").write_bytes(b".cache/\n")
    (source / "agents").mkdir()
    for role in ("architect", "developer", "qa_engineer", "reviewer"):
        shutil.copyfile(workspace / "agents" / f"{role}.md", source / "agents" / f"{role}.md")
    git("add", "--", "a.txt", "gone.txt", ".gitignore", "agents")
    git("-c", "user.name=Orchestra Demo", "-c", "user.email=demo@example.invalid",
        "commit", "-m", "Disposable approval demonstration baseline")
    source_head = git("rev-parse", "HEAD")
    source_index = (source / ".git/index").read_bytes()
    manager = GitWorkspaceManager(source, managed)
    prepared = manager.prepare(managed / "producer")
    if prepared.status != "prepared":
        raise RuntimeError(str(prepared.errors))
    producer = prepared.workspace.path
    (producer / ".cache").mkdir()
    task = TaskSpec("fixture-v08", "Scripted approval checkpoint demonstration", producer, producer / "agents",
        ("a.txt", "gone.txt", "new.txt"), ("tests",), ("fixture-command-completed",),
        (CheckSpec("verify", (sys.executable, "-c", "print('CHECK_V08_OK')")),))
    result = Orchestrator(ScriptedAgentRunner(), SubprocessCheckRunner()).run(task, run_dir=producer / ".cache/workflow")
    if result.status != "accepted":
        raise RuntimeError(f"scripted workflow refused: {result.status}: {result.issues}")
    # The core stores its own run inside the producer. Archive exactly that
    # owned directory before export so its logs do not become candidate files.
    # WorkflowResult is unchanged: run_dir remains the historical original path.
    original = validators._path(result.run_dir, "original workflow run")
    archive = validators._path(directory / "workflow-evidence", "archive")
    if (original != producer / ".cache/workflow" or not original.is_dir()
            or not validators._inside(original, directory) or not validators._inside(archive, directory)
            or archive.exists()):
        raise ValueError("unsafe demonstration archive layout")
    original.rename(archive)
    exported = manager.export(prepared.workspace, task.developer_paths,
                              export_dir=managed / "candidate")
    if exported.status != "exported":
        raise RuntimeError(str(exported.errors))
    state = prepare_approval(task, result, managed / "candidate", source_repo=source,
                             workspace=workspace, approval_dir=directory / "ticket")
    if (git("rev-parse", "HEAD") != source_head or (source / ".git/index").read_bytes() != source_index
            or (source / "a.txt").read_bytes() != b"old\n"
            or (source / "gone.txt").read_bytes() != b"bye\n" or (source / "new.txt").exists()):
        raise RuntimeError("source changed before operator decision")
    validators._write_json(directory / "demo.json", dict(mode="ScriptedAgentRunner; no AI/model invocation",
        source=str(source), producer=str(producer), original_run_dir=str(result.run_dir),
        archived_run_evidence=str(archive), approval_dir=str(state.approval_dir),
        approval_digest=state.approval_digest, status=state.status))
    return state


def _show(workspace, approval_dir):
    """Project a validated saved review, without revalidating source state."""
    from orchestra import approval_workflow as approvals
    from orchestra import candidates as validators
    summary = dict(schema_version=1, status="blocked", approval_digest=None,
                   plan_digest=None, applicability="not_revalidated", changes=[],
                   final_checks=[], errors=[])
    try:
        state = load_approval(approval_dir, workspace=workspace)
        summary.update(status=state.status, approval_digest=state.approval_digest,
                       errors=list(state.errors))
        if state.plan is None:
            return summary
        root, directory = approvals._ticket_path(approval_dir, workspace)
        plan_path = validators._path(state.plan, "review plan")
        if plan_path != directory / "review/plan.json":
            raise ValueError("unexpected saved review plan path")
        # A second read must remain bound to the digest checked by the loader.
        # Neither an internally rehashed plan nor a replaced binding may change
        # the displayed diff under the earlier approval digest.
        binding, _ = validators._json(directory / "binding.json")
        approvals._version(binding, approvals._BINDING)
        body = {key: value for key, value in binding.items() if key != "approval_digest"}
        digest = validators._hash(validators._canonical(body))
        if digest != state.approval_digest or binding["approval_digest"] != digest:
            raise ValueError("saved approval binding changed during show")
        plan, _source, _candidate, _snapshots, _raw = validators._plan(plan_path, root)
        if plan["plan_digest"] != binding["plan_digest"]:
            raise ValueError("saved review plan changed during show")
        change_fields = ("path", "action", "before_size", "before_sha256", "after_size",
                         "after_sha256", "diff_kind", "diff", "diff_truncated")
        changes = [{key: change[key] for key in change_fields} for change in plan["changes"]]
        checks = []
        for evidence in plan["check_evidence"]:
            result = json.loads(evidence["result"], object_pairs_hook=validators._object,
                                parse_constant=validators._constant)
            validators._keys(result, {"check_id", "status", "stdout", "stderr", "errors"})
            for key in ("check_id", "status", "stdout", "stderr"):
                if not isinstance(result[key], str):
                    raise ValueError("invalid saved check string")
                result[key].encode("utf-8")
            if not isinstance(result["errors"], list) or not all(isinstance(e, str) for e in result["errors"]):
                raise ValueError("invalid saved check errors")
            checks.append(dict(check_id=result["check_id"], command=evidence["command"],
                status=result["status"], returncode=evidence["returncode"], stdout=result["stdout"],
                stderr=result["stderr"], errors=result["errors"], provenance=evidence["provenance"]))
        summary.update(plan_digest=plan["plan_digest"], changes=changes, final_checks=checks)
    except (TypeError, ValueError, OSError, RecursionError) as error:
        summary.update(status="needs_manual" if summary["status"] == "needs_manual" else "blocked",
                       approval_digest=None, plan_digest=None, changes=[], final_checks=[],
                       errors=[str(error).encode("utf-8", errors="backslashreplace").decode("utf-8")])
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "show", "approve", "reject"):
        command = commands.add_parser(name)
        command.add_argument("--workspace", type=Path, required=True)
        command.add_argument("--approval-dir", type=Path, required=True)
        if name not in ("status", "show"):
            command.add_argument("--digest", required=True)
            command.add_argument("--reference", required=True)
    demo = commands.add_parser("demo", help="scripted actual core/Git demonstration; stops before approval")
    demo.add_argument("--workspace", type=Path, required=True)
    demo.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "show":
        summary = _show(args.workspace, args.approval_dir)
        print(json.dumps(summary, ensure_ascii=True, allow_nan=False, indent=2))
        return 0 if summary["status"] in ("pending_approval", "rejected", "applied") else 1 if summary["status"] in ("rolled_back", "rollback_failed") else 2
    if args.command == "status":
        state = load_approval(args.approval_dir, workspace=args.workspace)
    elif args.command in ("approve", "reject"):
        state = decide_approval(args.approval_dir,
            ApprovalDecision(args.command, args.digest, args.reference), workspace=args.workspace)
    else:
        state = _demo(args.workspace, args.run_dir)
    print(json.dumps(asdict(state), default=str, ensure_ascii=True, allow_nan=False, indent=2))
    return 0 if state.status in ("pending_approval", "rejected", "applied") else 1 if state.status in ("rolled_back", "rollback_failed") else 2


if __name__ == "__main__":
    raise SystemExit(main())

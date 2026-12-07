"""Scripted orchestration demonstration, without AI or network calls."""

import argparse
from pathlib import Path
import sys

from orchestra.orchestrator import AgentReport, CheckSpec, Orchestrator, TaskSpec
from orchestra.runners import SubprocessCheckRunner


class ScriptedAgentRunner:
    """Deterministic demonstration callbacks, not actual AI agents."""

    def __call__(self, request):
        if request.role == "architect":
            payload = {"plan": "Demonstrate state transitions and a real subprocess check",
                       "developer_paths": request.context["developer_paths"],
                       "qa_paths": request.context["qa_paths"],
                       "criteria": request.context["criteria"]}
        elif request.role == "reviewer":
            payload = {"verdict": "approved", "accepted_criteria":
                       request.context["architecture"]["payload"]["criteria"]}
        else:
            payload = {}
        return AgentReport(request.task_id, request.role, "completed",
                           "Scripted demo callback, no AI invocation", (), (), (),
                           "Continue deterministic demonstration", payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    task = TaskSpec("workflow-demo", "Scripted demonstration, not AI code generation",
                    args.workspace, args.workspace / "agents", (), (),
                    ("real-command-completed",),
                    (CheckSpec("python-demo", (sys.executable, "-c", "print('ORCHESTRA_CHECK_OK')")),))
    result = Orchestrator(ScriptedAgentRunner(), SubprocessCheckRunner()).run(task, run_dir=args.run_dir)
    print(f"status={result.status} cycle={result.cycle} run_dir={result.run_dir}")
    return 0 if result.status == "accepted" else 1


if __name__ == "__main__":
    raise SystemExit(main())

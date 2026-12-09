"""Synthetic sandbox diagnostics; approval flags require real operator consent."""

import argparse
from pathlib import Path

from orchestra.sandbox_probe import RuntimeApproval, probe_native_sandbox


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--python-executable", type=Path, required=True)
    parser.add_argument("--runtime-read-root", type=Path, action="append", required=True)
    parser.add_argument("--timeout-seconds", type=float, default=30.0)
    parser.add_argument("--approval-reference")
    parser.add_argument("--approved-local-app-data", type=Path)
    args = parser.parse_args()
    if bool(args.approval_reference) != bool(args.approved_local_app_data):
        parser.error("both approval fields are required together, only after actual operator approval")
    approval = None if args.approval_reference is None else RuntimeApproval(
        args.approval_reference, args.approved_local_app_data)
    report = probe_native_sandbox((str(args.executable),), workspace=args.workspace,
        run_dir=args.run_dir, python_executable=args.python_executable,
        runtime_read_roots=tuple(args.runtime_read_root), approval=approval,
        timeout_seconds=args.timeout_seconds)
    print(f"status={report.status} report={report.run_dir / 'report.json'}")
    return {"completed": 0, "failed": 1, "blocked": 2}[report.status]


if __name__ == "__main__":
    raise SystemExit(main())

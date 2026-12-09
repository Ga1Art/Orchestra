"""Review raw candidates; apply only with an operator-provided approval record."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path

from orchestra.candidates import ApplyApproval, apply_candidate, prepare_review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review")
    review.add_argument("--workspace", type=Path, required=True)
    review.add_argument("--source-repo", type=Path, required=True)
    review.add_argument("--candidate-dir", type=Path, required=True)
    review.add_argument("--review-dir", type=Path, required=True)
    apply = commands.add_parser("apply")
    apply.add_argument("--workspace", type=Path, required=True)
    apply.add_argument("--plan", type=Path, required=True)
    apply.add_argument("--apply-dir", type=Path, required=True)
    apply.add_argument("--approve-digest")
    apply.add_argument("--approval-reference")
    args = parser.parse_args()
    if args.command == "review":
        result = prepare_review(args.candidate_dir, workspace=args.workspace,
                                source_repo=args.source_repo, review_dir=args.review_dir)
        if result.status == "reviewed":
            # ASCII escaping keeps candidate control sequences inert in terminals.
            print(json.dumps(json.loads(result.plan.read_text(encoding="utf-8")), ensure_ascii=True,
                             allow_nan=False, indent=2))
        else:
            print(json.dumps(asdict(result), default=str, ensure_ascii=True, allow_nan=False))
        return 0 if result.status == "reviewed" else 2
    approval = None
    if args.approve_digest and args.approval_reference:
        approval = ApplyApproval(args.approve_digest, args.approval_reference)
    result = apply_candidate(args.plan, workspace=args.workspace, apply_dir=args.apply_dir, approval=approval)
    print(json.dumps(asdict(result), default=str, ensure_ascii=True, allow_nan=False))
    return 0 if result.status == "applied" else 2 if result.status == "blocked" else 1


if __name__ == "__main__":
    raise SystemExit(main())

# Pilot 001 — подтверждённый кандидат

Текущий статус: **applied**, пилот **accepted**. До применения этот же кандидат
имел pending_approval; пользователь подтвердил конкретный digest ответом «Давай».
Представление Markdown восстановлено в читаемой кодировке. Immutable plan,
decision и outcome не менялись; первоначальная Markdown-копия сохранена в control.

Approval digest:
`ff34c4f4164f5c2539609fd6bdccb64c12b18c67b5a139686c4d3ffec42616f5`

## Состав

| Файл | Действие | Bytes до → после | SHA256 после |
|---|---|---:|---|
| examples/run_approval_workflow.py | modified | 7011 → 10948 | `3cb73f6fa8907f1fd5f4953c8e87350ba937c8ef47987b3781c10f32c2146943` |
| tests/test_approval_show.py | added | 0 → 21735 | `8cc293307dc0f916c08705a0b749f2bd77f2c7ed496c825b07d4d0e56fb4c800` |

Show отображает сохранённые diff/size/hash/final checks. Он не принимает решение,
не изменяет source и не проверяет текущую применимость (`not_revalidated`).

## Проверки

До применения core gate: exit 0, **26 passed, 1 skipped in 77.40s**.
После применения из обычного root checkout: exit 0,
**24 passed, 1 skipped in 107.80s** (все 25 новых случаев).
SKIP — symlink WinError 1314; hardlink проверен. Reviewer approved.

Роли реально работали через collaboration tools. Core перечитал их реальные
отчёты и выполнил реальные checks; это RecordedRunner, не live AI внутри core.
Только QA setup менялся для CRLF framing и переносимости, show assertions сохранены.

[Исходный JSON предпросмотра](pilot-001-preview.json) ·
[Применение](pilot-001-application.json) ·
[Текущий show](pilot-001-applied-preview.json) ·
[Аудит согласия](pilot-001-consent.json) ·
[Отчёт](pilot-001-report.md) ·
[Тесты](../tests/test_approval_show.py) ·
[Полный неизменяемый план](../.cache/pilot-001-4a0b717c03ee4b4fb9e5b5d4bfbdeb5f/ticket-current/review/plan.json)

Старый ticket 222628... superseded и не применялся. Source HEAD/index сохранены;
после применения новых commit/push не выполнялось.

## Diff CLI

```diff
--- a/examples/run_approval_workflow.py
+++ b/examples/run_approval_workflow.py
@@ -102,20 +102,78 @@
     return state
 
 
+def _show(workspace, approval_dir):
+    """Project a validated saved review, without revalidating source state."""
+    from orchestra import approval_workflow as approvals
+    from orchestra import candidates as validators
+    summary = dict(schema_version=1, status="blocked", approval_digest=None,
+                   plan_digest=None, applicability="not_revalidated", changes=[],
+                   final_checks=[], errors=[])
+    try:
+        state = load_approval(approval_dir, workspace=workspace)
+        summary.update(status=state.status, approval_digest=state.approval_digest,
+                       errors=list(state.errors))
+        if state.plan is None:
+            return summary
+        root, directory = approvals._ticket_path(approval_dir, workspace)
+        plan_path = validators._path(state.plan, "review plan")
+        if plan_path != directory / "review/plan.json":
+            raise ValueError("unexpected saved review plan path")
+        # A second read must remain bound to the digest checked by the loader.
+        # Neither an internally rehashed plan nor a replaced binding may change
+        # the displayed diff under the earlier approval digest.
+        binding, _ = validators._json(directory / "binding.json")
+        approvals._version(binding, approvals._BINDING)
+        body = {key: value for key, value in binding.items() if key != "approval_digest"}
+        digest = validators._hash(validators._canonical(body))
+        if digest != state.approval_digest or binding["approval_digest"] != digest:
+            raise ValueError("saved approval binding changed during show")
+        plan, _source, _candidate, _snapshots, _raw = validators._plan(plan_path, root)
+        if plan["plan_digest"] != binding["plan_digest"]:
+            raise ValueError("saved review plan changed during show")
+        change_fields = ("path", "action", "before_size", "before_sha256", "after_size",
+                         "after_sha256", "diff_kind", "diff", "diff_truncated")
+        changes = [{key: change[key] for key in change_fields} for change in plan["changes"]]
+        checks = []
+        for evidence in plan["check_evidence"]:
+            result = json.loads(evidence["result"], object_pairs_hook=validators._object,
+                                parse_constant=validators._constant)
+            validators._keys(result, {"check_id", "status", "stdout", "stderr", "errors"})
+            for key in ("check_id", "status", "stdout", "stderr"):
+                if not isinstance(result[key], str):
+                    raise ValueError("invalid saved check string")
+                result[key].encode("utf-8")
+            if not isinstance(result["errors"], list) or not all(isinstance(e, str) for e in result["errors"]):
+                raise ValueError("invalid saved check errors")
+            checks.append(dict(check_id=result["check_id"], command=evidence["command"],
+                status=result["status"], returncode=evidence["returncode"], stdout=result["stdout"],
+                stderr=result["stderr"], errors=result["errors"], provenance=evidence["provenance"]))
+        summary.update(plan_digest=plan["plan_digest"], changes=changes, final_checks=checks)
+    except (TypeError, ValueError, OSError, RecursionError) as error:
+        summary.update(status="needs_manual" if summary["status"] == "needs_manual" else "blocked",
+                       approval_digest=None, plan_digest=None, changes=[], final_checks=[],
+                       errors=[str(error).encode("utf-8", errors="backslashreplace").decode("utf-8")])
+    return summary
+
+
 def main():
     parser = argparse.ArgumentParser(description=__doc__)
     commands = parser.add_subparsers(dest="command", required=True)
-    for name in ("status", "approve", "reject"):
+    for name in ("status", "show", "approve", "reject"):
         command = commands.add_parser(name)
         command.add_argument("--workspace", type=Path, required=True)
         command.add_argument("--approval-dir", type=Path, required=True)
-        if name != "status":
+        if name not in ("status", "show"):
             command.add_argument("--digest", required=True)
             command.add_argument("--reference", required=True)
     demo = commands.add_parser("demo", help="scripted actual core/Git demonstration; stops before approval")
     demo.add_argument("--workspace", type=Path, required=True)
     demo.add_argument("--run-dir", type=Path, required=True)
     args = parser.parse_args()
+    if args.command == "show":
+        summary = _show(args.workspace, args.approval_dir)
+        print(json.dumps(summary, ensure_ascii=True, allow_nan=False, indent=2))
+        return 0 if summary["status"] in ("pending_approval", "rejected", "applied") else 1 if summary["status"] in ("rolled_back", "rollback_failed") else 2
     if args.command == "status":
         state = load_approval(args.approval_dir, workspace=args.workspace)
     elif args.command in ("approve", "reject"):
```

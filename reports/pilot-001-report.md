# Pilot 001 — CLI show через реальные роли и v0.8

task_id: taskorchestra-pilot-001. Итоговый статус: **accepted**, применение **applied**.
Пользователь подтвердил конкретный digest ответом «Давай». Кандидат применён;
проверки обычного root checkout прошли, заключительное ревью approved.

## Локальный checkpoint

Пользователь одобрил сохранение принятых v0.6b–v0.8 без push. Проверены ровно
19 явных файлов: непустой UTF-8/JSON, regular files без hardlinks/reparse,
staged diff --check перед каждым commit. Индекс до checkpoint был пуст.
Глобальный hooksPath не задан, root hooks — только samples, конфигурация не менялась.

Локальные commits:

- 7461cfe — gated MXC diagnostic harness (5 файлов, не приёмка native backend).
- 0a19aa3 — review/apply Git candidates (6 файлов).
- df195bd77edb359223df42d8d7ec537e3401908c — persisted approval coordinator и
  общие README/PROJECT_CONTEXT принятых этапов (8 файлов).

После commit проверены SHA256 рабочих файлов по pre-commit manifest и содержимое
19 Git blobs с учётом text EOL normalization: CHECKPOINT_VERIFIED, exit 0.
Новый контракт пилота в checkpoint не включён. Существующий полный набор
709 PASS/9 SKIP — свидетельство прошлого этапа, не новый запуск здесь.

## Пилотная задача и команда

Добавить read-only `show` в CLI сохранённого ticket: escaped JSON diff/size/hash,
последние checks и provenance; без решения, subprocess/Git или source write.
Текущая применимость source не проверяется, literal applicability=not_revalidated.
Контракт: [pilot-001-contract.md](../docs/pilot-001-contract.md).

Реальные collaboration agents:

- /root/architect — точный контракт и критерии до кода.
- /root/developer — только examples/run_approval_workflow.py в producer.
- /root/qa — независимые tests/test_approval_show.py в producer.
- /root/reviewer_v06b — независимое ревью и строгий реальный AgentReport, без правки кода.

Producer: `.cache/pilot-001-4a0b717c03ee4b4fb9e5b5d4bfbdeb5f/producer`,
detached worktree от checkpoint df195bd. Runtime artifacts и собственные отчёты
ролей размещаются снаружи producer в том же owned base. Максимум два субагента
одновременно, write scopes согласованы, первичная реализация cycle 0.

После QA и Reviewer настоящий Orchestrator прочитает сохранённые реальные
AgentReport через RecordedAgentRunner и выполнит реальный SubprocessCheckRunner.
Этот replay не является live AI вызовом из core: реальные роли запускались
collaboration tools. Источники и canonical agent names записаны отдельно.
Экспортируются только CLI и тесты; v0.8 создаёт pending ticket для root source.

Root кандидат не применяется до отдельного явного решения пользователя на
конкретный approval_digest. Native writer/MXC остаются blocked, установки,
глобальные настройки, платные API и push/deployment не используются.

## Проверки и ревью

Developer smoke: exit 0, AST, настоящий новый CLI show на сохранённом ticket,
неизменность файлов ticket; missing ticket и запрещённый --digest дали exit 2.

Первый QA: **exit 1, 18 failed, 6 passed, 1 skipped in 66.53s**. Все 18 failure
были ровно ошибкой тестового framing helper: он запрещал любой CR, включая
обычный Windows CRLF между строками pretty JSON. Контракт запрещает raw controls
внутри JSON string, а не стандартный structural whitespace. QA сохранил strict
parse исходных bytes, ensure_ascii/ANSI и content/schema assertions, разрешив
LF/CRLF framing. Reviewer независимо согласовал это исправление теста.
Продуктовый код не менялся, цикл 0.

Повтор QA: **exit 0, 24 passed, 1 skipped in 68.02s**. Единственный SKIP —
попытка symlink WinError 1314; hardlink/readonly/no-execute/digest-reread прошли.
Root отдельно запустил два прежних реальных end-to-end core/check/export/
fresh-process approve/replay сценария: **exit 0, 2 passed in 10.62s**.
Все runtime fixtures/cache находились в owned base/artifacts, не producer.

Reviewer verdict: approved; обязательных замечаний нет, все четыре criteria
приняты. Строгие реальные отчёты четырёх ролей проверены parse_agent_report
перед передачей core. Core validation gate выполняется отдельно, после ревью;
его результат не подменяется приведёнными выше числами.

## Переносимость перед одобрением

Первый core gate действительно завершился успешно (26 PASS/1 SKIP) и создал
ticket с digest 222628553a29585e7f825888350ef456f650cf576a0710046dcf771a9774e653.
Однако root заметил дефект самого test setup: parent/artifacts привязка
сломала бы запуск теста в обычном checkout с workspace/.cache после применения.
Reviewer и QA независимо подтвердили пропущенный дефект. **Этот ticket
superseded, не предлагался пользователю, не одобрен и не применялся.**
Его manifest/plan/binding не изменялись, автоматическое решение за пользователя
не записывалось. Новый кандидат готовится отдельным export/review/ticket.

Root воспроизвёл старую ошибку в обычном local clone внутри owned base:
1 error in 0.35s (expected failure). QA исправил только setup/docstring,
не CLI и не assertions. Тот же case с ordinary-checkout/.cache на исправлении:
exit 0, 1 passed in 2.74s. Три важные текущие QA cases: exit 0,
3 passed/22 deselected in 7.16s. История сохранена в реальном QA report.

Для нового manager-issued validation worktree root материализует только два
проверенных файла точными bytes из исходного role workspace. Origin и SHA256
записываются явно. Это trusted copy/revalidation, а не новый live AI вызов.
Новый core gate заново выполнит все 25 show cases и два прежних E2E.

## Согласованный неизменяемый кандидат

Новый core gate завершён: **exit 0, 26 passed, 1 skipped in 77.40s**.
Последний actual WorkflowResult accepted, Reviewer approved. Проверены все 25 show
cases и два прежних end-to-end. SKIP — symlink WinError 1314; не считать PASS.

Новый ticket: `.cache/pilot-001-4a0b717c03ee4b4fb9e5b5d4bfbdeb5f/ticket-current`.
Подтверждённый approval_digest:
`ff34c4f4164f5c2539609fd6bdccb64c12b18c67b5a139686c4d3ffec42616f5`.

Ровно два source changes:

- examples/run_approval_workflow.py: modified, 7011 → 10948 bytes;
  SHA256 after 3cb73f6fa8907f1fd5f4953c8e87350ba937c8ef47987b3781c10f32c2146943.
- tests/test_approval_show.py: added, 21735 bytes;
  SHA256 after 8cc293307dc0f916c08705a0b749f2bd77f2c7ed496c825b07d4d0e56fb4c800.

Root действительно вызвал новый show на этом ticket: exit 0, pending_approval,
точные два changes и final real check exit 0. Root source before-hashes и raw
index hash совпали с plan без Git refresh. Человеческий preview:
[pilot-001-review.md](pilot-001-review.md), полный escaped summary
[pilot-001-preview.json](pilot-001-preview.json), origin/materialization/checks
[pilot-001-evidence.json](pilot-001-evidence.json).

Исправлений Developer: 0 циклов; исправлены две ошибки QA setup (framing и
переносимость), без ослабления show assertions. Две ревизии immutable ticket,
первая явно superseded/no apply. Реальные роли и их отчёты сохранены в control.
На этом этапе кандидат ожидал явного решения. Дальнейшее подтверждённое
применение описано ниже; прежний предпросмотр сохранён как история предложения.

## Подтверждённое применение к рабочему репозиторию

Пользователь ответил «Давай» на запрос применения именно digest
ff34c4f4164f5c2539609fd6bdccb64c12b18c67b5a139686c4d3ffec42616f5.
Root выполнил штатный v0.8 CLI approve; exit 0, ApprovalState applied,
outcome applied без errors. Это не scripted approval и не применение старого ticket.

SHA256 обоих рабочих файлов совпали с after-state плана; HEAD OID и raw index
сохранены. Backup существующего CLI, approved plan, approval record и journal
проверены в ticket-current/apply. Новый root CLI show на applied ticket завершился
exit 0 с точными двумя changes и сохранённым final check exit 0. Ни повторного
apply, ни Git commit/push после применения не выполнялось.

Независимый QA запустил все 25 show cases из **реального root checkout**, с
basetemp/cache внутри ROOT/.cache: **exit 0, 24 passed, 1 skipped in 107.80s**.
SKIP — symlink WinError 1314; hardlink/readonly/digest tamper/escaping и остальные
проверки прошли. Report: control/qa-application.json в owned base.
Новый полный набор всех прежних тестов здесь не заявляется: core gate до применения
составил 26 PASS/1 SKIP, после применения повторены все 25 новых случаев.

Аудит: PowerShell stdin transport заменил кириллицу исходного служебного reference
и первого evidence.user_reply знаками `?`; digest/action/receipt сохранены корректно.
QA заметил это при post-apply проверке. Immutable decision/outcome не переписывались.
Точный actual user reply добавлен отдельным [consent clarification](pilot-001-consent.json),
с hashes исходных decision/outcome и сохранённым original reference. Первоначальный
control evidence сохранён как application-evidence-original.json; summary указывает
на пояснение. Это исправление записи аудита, не новое решение/повторное применение.
Кириллица текстового Markdown-предпросмотра, созданного тем же transport, также
восстановлена в читаемой копии; исходная копия сохранена в control, JSON plan,
digest, данные изменений и человеческий запрос в чате не менялись.

Итог применения: [pilot-001-application.json](pilot-001-application.json).
Сохранённый вывод нового show: [pilot-001-applied-preview.json](pilot-001-applied-preview.json).
Заключительный независимый Reviewer approved, issues пусты: проверены оба source
hash, HEAD/branch/index, backup/journal, QA evidence и supplement аудита. Создан
только control/reviewer-application.json, исходники/тесты ревьюер не редактировал.

README и PROJECT_CONTEXT обновлены root как документация; это не дополнительные
source changes внутри candidate. Native writer/MXC остаются blocked, внешние
установки/global settings/push/deployment не выполнялись. Product fix cycles: 0;
полный практический пилот accepted после действительного user approval и apply.

Финальная проверка root: exit 0, FINAL_APPLICATION_AUDIT_VALID — 7 непустых
UTF-8 файлов, 38 существующих local links, точный Unicode reply в supplement,
неизменные hashes decision/outcome и совпадающие source after-hashes.
`git diff --check`: exit 0; только предупреждения LF/CRLF, без whitespace errors.

# Pilot 001 — read-only CLI show

Поставляемые тесты должны запускаться и в обычном checkout с workspace/.cache.
Вынесение runtime fixtures из конкретного producer обеспечивается argv пилотного
контроллера, а не захардкоженным parent/artifacts в самом testfile.

Уточнение framing: внешний JSON whitespace и завершающий перевод строки могут
использовать системный LF или CRLF. Запрет raw CR/LF относится к содержимому
JSON string (diff/check/error), а не структурному форматированию JSON.
Проверки могут нормализовать CRLF framing, не меняя значения полей; ANSI
и неэкранированные управляющие символы внутри строк по-прежнему запрещены.

task_id: `taskorchestra-pilot-001`, cycle 0. Маленькая настоящая задача реальных ролей: добавить просмотр сохранённого approval ticket. Архитектурный контракт до кода; этот новый документ не входит в исходный checkpoint принятых v0.6b–v0.8 файлов.

## Scope и API

Добавить только subcommand:

```text
python examples/run_approval_workflow.py show --workspace W --approval-dir T
```

Developer пишет только `examples/run_approval_workflow.py` в выделенном detached producer. QA независимо пишет только `tests/test_approval_show.py` в том же producer. Никаких изменений core/candidates/approval_workflow API и форматов ticket. Существующие status/approve/reject/demo сохраняют прежнее поведение. Публичный Python API не добавляется; небольшой private CLI helper допустим.

show — только чтение: существующий `load_approval` проверяет ticket и определяет status, затем CLI формирует summary из проверенного review plan. Никаких решений, создания файлов/директорий, обновления snapshot/journal, Git/subprocess/checks/providers/модели/apply. Не читать source contents или актуальный producer/candidate bundle для повторной проверки применимости; ticket является сохранённым review. Изменённый source после подготовки не превращает show в проверку конфликта.

## Точный stdout JSON

Ровно один JSON object с полями:

```json
{
  "schema_version": 1,
  "status": "pending_approval",
  "approval_digest": "<ticket SHA256 or null>",
  "plan_digest": "<review plan SHA256 or null>",
  "applicability": "not_revalidated",
  "changes": [],
  "final_checks": [],
  "errors": []
}
```

`status` — результат load_approval; approval_digest — его digest. plan_digest — внутренний digest проверенного review/plan.json, **не** digest для команды approve. applicability всегда literal `not_revalidated`. errors — строки из ApprovalState либо диагностика ошибки формирования summary.

changes — массив в исходном отсортированном порядке plan.changes. Каждый entry ровно:

```json
{
  "path": "a.txt",
  "action": "modified",
  "before_size": 4,
  "before_sha256": "<hash or null>",
  "after_size": 4,
  "after_sha256": "<hash or null>",
  "diff_kind": "text",
  "diff": "<stored bounded unified diff>",
  "diff_truncated": false
}
```

Это projection существующих полей, не новый diff и не read raw snapshots для отображения. Отсутствующая сторона сохраняет size=0/hash=null; binary/omitted сохраняют пустой diff и исходные flags. Не выводить snapshot contents или absolute source paths как дополнительные поля.

final_checks берутся **из проверенного plan.check_evidence** (оно уже связано loader с последними WorkflowResult checks), а не из role narrative или первых исторических проверок. Каждый entry ровно `check_id`, `command`, `status`, `returncode`, `stdout`, `stderr`, `errors`, `provenance`. command — array исходных argv, provenance — literal `caller_supplied_not_verified`; остальные поля — из strict JSON object check_evidence.result и returncode записи. Более ранние failed cycles не подмешиваются. Никаких verified=true/PASS-переименований и выполнения command.

Печатать escaped JSON (`ensure_ascii=True`, `allow_nan=False`; indent допустим), ровно один завершающий newline. Управляющие ANSI/CR/LF и Unicode из diff/check output остаются JSON escapes, не сырыми управляющими символами терминала. Для валидных arguments stdout не содержит banners/debug/logs. Размеры остаются ограничены существующим форматом (8 MiB JSON, bounded diff и ≤64 KiB/check evidence); новый bypass лимитов не добавлять.

## Exit codes и fail-closed чтение

Сохранить mapping существующего CLI: 0 — pending_approval/rejected/applied; 1 — rolled_back/rollback_failed; 2 — blocked/conflict/needs_manual. Аргументы show --digest/--reference не поддерживаются и отклоняются argparse (exit 2). Show сам никогда не создаёт approval.

Если loader вернул plan=None, summary не пытается извлечь непроверенные данные: plan_digest=null, changes=[], final_checks=[], errors/status из loader. Так corrupted ticket не показывает недостоверный diff под старым digest. Валидный needs_manual с проверенным plan можно показать с его status/errors и exit 2.

При TypeError/ValueError/OSError/strict parse ошибке чтения show вернуть escaped envelope status=blocked, оба digest=null, arrays пустые, непустые errors и exit 2; никаких traceback/source mutation. Если уже установлен needs_manual из load_approval, сохранять этот более осторожный status. Ошибки parser usage по-прежнему обычный argparse stderr/exit 2.

Повторное чтение plan выполняется bounded strict UTF-8/JSON средствами существующих read-only validators: без NaN/duplicate keys, traversal, links/reparse/hardlinks и unsafe paths. Допустим private reuse validators v0.7/v0.8, но не изменение библиотечного API. Если после load нужно перечитать plan/binding, перепроверить их digest-связь; нельзя показать изменённый plan под прежним approval_digest. Trusted single operator/stopped editor остаётся precondition; hostile-process race-free snapshot не обещается. Ошибка не должна перезаписывать state/receipt или лечить ticket.

## Независимая fixture и критерии QA

В disposable repo внутри .cache использовать v0.8 fixture: source `a.txt=b"old\n"`, `gone.txt=b"bye\n"`; producer a.txt=`b"new\n"`, gone.txt deleted, new.txt=`b"hello\n"`. Получить pending через настоящий prepare_approval с accepted WorkflowResult. Явно constructed unit result допустим как fixture; отдельная пилотная интеграция ниже использует настоящие проверки. Ожидания SHA256 вычислять из bytes самостоятельно; не вызывать private helper реализации show для расчёта ожидаемого projection.

Минимальные независимые проверки:

1. Новый CLI process show выводит ровно schema выше, три changes в порядке a.txt/gone.txt/new.txt, точные sizes/hashes/diff metadata и final check command/stdout/provenance.
2. Unit import CLI main с monkeypatch: решающие/Git/check/provider/apply функции запрещены; show проходит без их вызовов. Snapshots ticket/source bytes, список файлов и Git metadata до/после неизменны. subprocess, запускающий сам CLI, не считается forbidden subprocess внутри show.
3. Изменить source после pending: show сохраняет persisted diff/digests, applicability=not_revalidated и не пытается определить conflict. Applied/rejected receipt также просматривается без повторного apply.
4. Скрытый earlier failed cycle не появляется в final_checks. Unicode/ANSI и многострочные diff/check output корректно escaped; binary/omitted summary без утечки contents.
5. Повреждение binding/plan/snapshot, отсутствующий ticket, невалидные JSON/UTF-8/oversize и доступные link cases — безопасный envelope, exit 2, без изменения файлов/лечения. Corruption после marker сохраняет needs_manual, не вызывает retry. Ошибка между load и повторным чтением не показывает tampered diff под старым digest.
6. Старые CLI status/approve/reject/demo не меняются; новый help перечисляет show. Никакой новый approval в show и аргументов авто-подтверждения.

Root выполняет targeted tests и подходящую регрессию, сохраняет реальные commands/counts/exits; прежние 709 PASS/9 SKIP — история, не текущий результат.

## Как настоящий пилот связан с core

Architect, Developer, QA и Reviewer реально запускаются collaboration tools с отдельными задачами/scopes; не заменять их ScriptedAgentRunner. Главный агент сохраняет настоящие отчёты и преобразует их в строгие AgentReport. Узкий RecordedAgentRunner читает эти реальные сохранённые результаты для core; он **не запускает live AI** и не считается новым вызовом тех же ролей. Источник отчёта, имя/ID агента и реальный runtime evidence должны быть явно различимы.

Orchestrator с recorded reports выполняет настоящий SubprocessCheckRunner в остановленном producer, затем Git export и prepare_approval создают persistent pending. Это честная replay-интеграция выполненной команды с реальными проверками, не заявление об автономном запуске codewriting через native CodexAgentRunner. Пилотная документация и QA-контракт передаются ролям полностью, а не угадываются из checkpoint.

До **явного согласия пользователя на конкретный approval_digest** root candidate не применять. Одобрение задачи/этапа и создание checkpoint не являются этим согласием. После pending показать пользователю diff/size/hash/check evidence и exact digest, затем отдельное approve/reject. Ограничения native MXC и write Codex bridge сохраняются; push не выполняется.

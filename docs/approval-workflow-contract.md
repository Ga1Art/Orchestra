# Workflow → pending approval → apply — v0.8

Термин derivation_from_workflow_result ниже означает структурную связь:
binding содержит hashes task/workflow, а load сравнивает plan.check_evidence
с derived final checks. Это не дополнительное поле wire и не новый файл;
фиксированные схемы binding/state/plan/evidence остаются без изменений.

Уточнение integration fixture до первого запуска: core пишет собственные логи
внутри producer, а v0.6 exporter включает ignored/untracked. После завершения core
demo/test может архивировать только свой закрытый run directory в новый sibling
workflow-evidence внутри того же disposable base. Перед directory rename проверить
оба resolved пути на принадлежность base, destination не переиспользовать.
WorkflowResult передаётся **неизменённым**: original run_dir — исторический путь,
его существование при staging не требуется, containment требуется. Архив указать
явно в demo evidence. Затем экспортировать три fixture-файла. Исходные файлы
кандидата и фактические результаты checks не изменяются; export scopes/сканирование
и старые core/workspaces не ослабляются. Это перенос своих demo artifacts,
не механизм восстановления workflow и не переписывание результата core.

task_id: `taskorchestra-v0.8`, cycle 0. Контракт до реализации. Это узкий coordinator над существующими `WorkflowResult` и v0.7 review/apply, не новый workflow engine. Старые роли, TaskSpec/WorkflowResult и статусы core v0.5 не меняются. Никаких моделей, пишущих агентов, native MXC, установок, global config, commits/push или записей вне workspace. Dirty v0.6b/v0.7 файлы сохраняются.

## Tradeoffs

Принимается accepted результат настоящего core с доверенными исполнителями и готовый export v1. Последние фактические checks преобразуются в v0.7 CheckEvidence; role narrative не является источником. Человек отдельно видит review и digest, затем явно approve/reject. Ticket и решение переживают новый процесс. Доверенный оператор один; конкурентные writers, аутентификация, очереди/daemon и hostile-process isolation не поддерживаются.

Атомарность нескольких source файлов остаётся границей v0.7. Перед вызовом apply сохраняется невозобновляемое намерение; если процесс оборвался без терминального receipt, следующий процесс сообщает needs_manual, **не повторяет apply**. Это at-most-once вызов в lifecycle сохранённого ticket, а не exactly-once транзакция или crash recovery.

## Точный API и области записи

Developer пишет только `src/orchestra/approval_workflow.py` и `examples/run_approval_workflow.py`; QA — только `tests/test_approval_workflow.py`. Root ведёт документы/отчёт. Старые orchestrator/candidates/workspaces/providers не редактировать. Допускается небольшой явно внутренний reuse validators v0.7, без дублирования apply/rollback.

Frozen dataclass:

```python
ApprovalDecision(action: str, digest: str, reference: str)
ApprovalState(status: str, approval_dir: Path, approval_digest: str | None,
              plan: Path | None, errors: tuple[str, ...])

def prepare_approval(task: TaskSpec, result: WorkflowResult, candidate_dir: Path, *,
                     source_repo: Path, workspace: Path, approval_dir: Path,
                     git_executable: str = "git", timeout_seconds: float = 30.0
                     ) -> ApprovalState: ...

def load_approval(approval_dir: Path, *, workspace: Path) -> ApprovalState: ...

def decide_approval(approval_dir: Path, decision: ApprovalDecision | None = None, *,
                       workspace: Path, git_executable: str = "git",
                       timeout_seconds: float = 30.0) -> ApprovalState: ...
```

Decision.action — `approve`/`reject`; digest — lowercase SHA256 **approval_digest ticket**, не только внутренний plan_digest. reference — непустой текст уже полученного фактического согласия/отказа оператора. Это аудит trusted caller, не доказательство личности. decision=None эквивалентен load, не одобряет. `ApprovalState.plan` — ticket/review/plan.json, если он проверен; при непригодном/неполном ticket может быть None.

Статусы coordinator: `pending_approval`, `rejected`, `applied`, `conflict`, `rolled_back`, `rollback_failed`, `needs_manual`, `blocked`. apply_started — сохранённая промежуточная стадия, не обещание завершения. needs_manual означает, что повтор небезопасен/фактический результат не подтверждён. Terminal replay возвращает прежний outcome без повторного apply. При конфликтующем повторном решении вернуть blocked, не менять прежние файлы/решение. Rejected никогда не вызывает apply.

## Вход и actual checks binding

- Входы — именно TaskSpec и WorkflowResult. task_id совпадает, result.status=`accepted`, cycle — int 0..3, result.issues пуст. TaskSpec/checks валидны и непусты. Последний Reviewer completed/approved, без issues и принимает все criteria. Completed Developer/QA не заменяет accepted.
- WorkflowResult.checks хранит **все циклы**. Выбрать последние `len(task.checks)` записей; их порядок/check_id должны точно совпасть с TaskSpec.checks, каждый status completed, returncode строго int 0, errors=(). Более ранние nonzero результаты исправленных циклов не мешают staging. Всю историю сохранить, не переписывать как успешную.
- task.workspace после безопасного resolve должен совпасть с manifest.workspace — это producer tree проверенного workflow, не source checkout. Manifest.repo совпадает с явно переданным source_repo. Result.run_dir должен быть внутри разрешённого workspace; не читать файлы вне него.
- Аргументы command/timeout берутся из доверенного TaskSpec, stdout/stderr/exit — из выбранных CheckResult. CheckEvidence.command=spec.argv, returncode=result.returncode, result — strict JSON string с ровно `check_id,status,stdout,stderr,errors` текущей проверки. Если evidence превышает лимит v0.7 64 KiB, staging blocked, не усекать под видом полного свидетельства.
- Coordinator не проверяет криптографическое происхождение Python dataclass и не доказывает связь checks с bytes. Trusted caller обязан передать настоящий результат core, остановить producer после checks и сохранить дерево неизменным до export/review. Это явная граница; не вводить bool verified. Доказательство реальной интеграции — независимый end-to-end test/demo с настоящим Orchestrator и SubprocessCheckRunner.
- Внутри prepare вызывается существующий `prepare_review(..., review_dir=ticket/review, check_evidence=derived_evidence)`. Evidence остаётся v0.7 provenance caller_supplied_not_verified; ticket дополнительно указывает derivation_from_workflow_result, не переименовывает его в OS-attested evidence.

## Пути, строгий parse и preallocation

Workspace/source/candidate/task/result paths проверяются как в v0.7: lstat lexical ancestors до resolve, запрет link/reparse/hardlink/special, traversal/Windows aliases/protected/secrets для candidate paths. Candidate/plan/snapshots не исполняются. Все пути внутри явно переданного workspace. Approval dir — **новый** путь строго внутри существующего workspace/.cache с существующим parent. Он не пересекается с candidate, result.run_dir, producer tree или source targets. Unrelated source root может содержать .cache/ticket, но ticket не может совпасть с самим source или быть его предком.

До mkdir ticket проверить bundle и **весь** ticket path против touched source targets, а не только будущий review/plan. Это сохраняет исправление v0.7 preallocation overlap. Существующий ticket, даже пустой, не переиспользуется: FileExistsError. load/decide ничего не создают вне существующего ticket; фиксированные имена apply/review, без пользовательских action в имени пути.

Неверные Python типы → TypeError, некорректные API значения/пути → ValueError. Семантически непригодный workflow, повреждённый bundle/ticket/digest/receipt или v0.7 review refusal → blocked (при маркере начатого apply без достоверного outcome — needs_manual). Операционные ошибки до мутаций не считаются applied. Persistence failure при решении/применении может выбрасывать OSError; успех не возвращать до обязательных записей. Все JSON strict UTF-8, без duplicate keys/NaN/Infinity, с точными полями и строгими числовыми типами. Лимит каждого JSON 8 MiB, collection/byte limits v0.7 сохраняются; не читать/сохранять environment/auth secrets.

## Layout и wire fixture

```text
ticket/
  task.json              # полный asdict(TaskSpec), Path -> absolute str
  workflow.json          # полный asdict(WorkflowResult), Path -> absolute str
  binding.json           # immutable binding + approval_digest
  state.json             # атомарно заменяемый диагностический snapshot
  review/                # точный output prepare_review v0.7
  decision.json          # exclusive once, только после explicit decision
  apply-started.json     # exclusive once, только approve; ДО apply_candidate
  outcome.json           # exclusive terminal receipt
  apply/                 # backup/journal существующего v0.7, только approve
```

Canonical C/H — как v0.7: sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False, UTF-8; H=SHA256. task/workflow snapshots сохраняются один раз; hashes ниже относятся к их **raw bytes**. binding body ровно:

```json
{
  "schema_version": 1,
  "task_id": "fixture-v08",
  "workspace": "<absolute allowed root>",
  "source_repo": "<absolute source>",
  "candidate_dir": "<absolute candidate>",
  "task_sha256": "<H(task.json bytes)>",
  "workflow_sha256": "<H(workflow.json bytes)>",
  "plan_digest": "<v0.7 plan_digest>",
  "candidate_digest": "<v0.7 candidate_digest>"
}
```

binding.json = body + `approval_digest: H(C(body))`. При загрузке повторно проверяются hashes snapshots, schema/semantic binding task/result, digest самого binding и внутренний plan_digest/snapshots. Pending не обязан сохранять применимость source: изменения source после подготовки проверяются v0.7 apply, status pending означает ожидание решения, не гарантированное отсутствие конфликта. Подмена исходного bundle/plan/snapshots обнаруживается перед применением посредством v0.7, без перегенерации review или digest.

state.json ровно `schema_version:1`, `status`, `approval_digest`, `errors` array. Он создаётся pending_approval **последним** при успешном staging. Partial ticket без него/валидного binding не принимается. Snapshot update — собственный temp file + os.replace в ticket, без overwrite пользовательских файлов.

decision.json ровно `schema_version:1`, `action`, `digest`, `reference`; digest==approval_digest. apply-started.json ровно `schema_version:1`, `approval_digest`, `plan_digest`. outcome.json ровно `schema_version:1`, `status`, `approval_digest`, `apply_status` (v0.7 status либо None при reject), `journal` ("apply/journal.jsonl" либо None), `errors` array. None journal допустим для pre-mutation v0.7 refusal. Пути из receipt не принимаются как arbitrary filesystem paths.

Независимая fixture: v0.7 source `a.txt=b"old\n"`, `gone.txt=b"bye\n"`; producer a.txt=`b"new\n"`, gone.txt удалён, new.txt=`b"hello\n"`. TaskSpec.workspace=producer, один CheckSpec id `verify`; core через реальный SubprocessCheckRunner выполняет `[sys.executable,"-c","print('CHECK_V08_OK')"]`. После accepted сделать настоящий export v1 из этого producer и prepare_approval. task.json/workflow.json hashes и binding digest QA вычисляет самостоятельно. Source остаётся unchanged до explicit decision; result другого workspace/check_id не подходит. Unit fixtures могут строить данные явно, но не заменяют end-to-end тест.

## Решение, persistence и at-most-once

1. load validates ticket и receipts, не вызывает providers/checks/review/apply и не меняет source. В fresh process возвращается pending_approval без получения старых Python объектов. Не запускать workflow заново после restart.
2. decide без решения = load. Wrong digest/пустая reference/action не даёт разрешения; существующее решение не перезаписывается. Конкурентный оператор не поддерживается, но exclusive create не позволяет тихо переписать файл решения/marker.
3. Новое решение сохранить decision.json через `xb`, flush+fsync файла. Для reject записать outcome rejected, затем snapshot rejected, вернуть rejected; source/review/apply не трогать. Если crash после reject decision до outcome, loader может вернуть rejected на основании валидного durable reject; никакое approve потом не разрешается.
4. Для approve после decision создать apply-started.json через `xb`, flush+fsync. Обновить state=apply_started атомарно. **Все эти операции должны успешно завершиться до единственного вызова apply_candidate**. При ошибке persistence вызов не выполняется; имеющийся approve decision без outcome консервативно требует needs_manual, даже если source ещё не менялся.
5. Вызвать ровно один раз v0.7 `apply_candidate(ticket/review/plan.json, workspace=W, apply_dir=ticket/apply, approval=ApplyApproval(binding.plan_digest, decision.reference), ...)`. Внутренний план/digest/source/bundle перепроверяет v0.7, rollback остаётся его ответственностью. Не парсить narrative errors, не переделывать plan, не запускать повторные попытки.
6. Map applied→applied; rolled_back→rolled_back; rollback_failed→rollback_failed; blocked→conflict. Последнее — общий отказ v0.7 применить: причины могут включать changed source/candidate/IO/Git, это **не утверждение о конкретном merge conflict**. Ошибки сохраняются без потери фактов. Escaped exception после вызова → needs_manual, т.к. нельзя уверенно определить состояние source; повтор запрещён.
7. Результат сохранить outcome.json exclusive flush+fsync, затем state snapshot с terminal status; вернуть terminal outcome только после обязательных успешных записей. Если outcome сохранён, но snapshot update упал, текущий вызов не возвращает ложный успех: OSError. Следующий load может вернуть достоверный terminal outcome по валидному receipt, даже если snapshot отстал. Receipt — подтверждённый результат вызова, не домысел по совпадающим source bytes.
8. Если approve decision/apply-started marker есть, а валидного outcome нет — needs_manual, никаких autoretry/undo/source guessing. Повреждение outcome/marker также не разрешает retry. Журнал v0.7/backup остаются для ручного разбора. Изменять/удалять marker API не предлагает.
9. При валидном terminal receipt load/повтор того же решения возвращает тот же outcome без apply, даже если source теперь изменён. Проверяется собственная сохранённая binding/plan информация, а не повторная применимость уже применённого изменения. Конфликтующий replay решения → blocked без изменения terminal receipt. Rejected необратим для этого ticket; нужен новый review/ticket/согласие.

fsync/atomic file replacement дают полезные факты для обычного process restart, но не обещают power-loss durability всей директории, транзакции journal+filesystem или восстановления после crash. Удаление ticket/markers доверенным оператором находится вне at-most-once гарантии. Никакого доказательства authentic user identity по произвольной reference строке.

## CLI и критерии приёмки

`examples/run_approval_workflow.py` предоставляет `status --workspace W --approval-dir T`, `approve ... --digest D --reference TEXT`, `reject ... --digest D --reference TEXT`. Status не принимает решение. Approval args обязательны для approve/reject; никаких default yes. Exit 0 для pending_approval/rejected/applied, 2 для blocked/conflict/needs_manual, 1 для rolled_back/rollback_failed. Печатать escaped strict JSON ApprovalState. Нет произвольного JSON TaskSpec loader или загрузки исполняемых callbacks.

Допустим отдельный subcommand `demo --workspace W --run-dir NEW` внутри .cache: создаёт disposable Git source, два role scopes/producer, настоящий core со **ScriptedAgentRunner** и реальной Python-командой checks, экспортирует и готовит pending ticket; **останавливается без approval**. Затем новый CLI process status/approve/reject использует сохранённый ticket. Demo не называется AI-командой и не запускает модель. Root apply только disposable source; настоящие root файлы не применять.

QA независимо проверяет:

1. Accepted core + фактические checks + export → pending через настоящий v0.7 prepare_review; source не изменён. Исправленные старые failing cycles допустимы, последние checks обязательны. Неверные ids/workspace/status/reviewer/empty checks блокируются; agent narrative не подменяет evidence.
2. Exact wire/digests/evidence и before/after snapshots; fresh process status возвращает pending без прежних объектов; новый процесс reject сохраняет отказ и не вызывает apply.
3. Новый процесс explicit approve применяет fixture once; replay не вызывает apply/создаёт новый backup и возвращает прежний receipt. Wrong digest/action/reference, противоположный replay и default None не применяют.
4. Source HEAD/branch/index/touched change или candidate/blob/plan tamper после pending → conflict/blocked, без затирания source; unrelated dirty сохраняется. Snapshots/task/workflow/binding tamper не скрываются и не перерисовываются новым digest.
5. Реальная mid-apply ошибка → v0.7 rolled_back; foreign change при rollback → rollback_failed; оба outcome сохраняются после fresh load без retries.
6. Durable apply-started/approve decision без outcome после simulate crash → needs_manual; apply callback не вызывается повторно. Исключение после вызова и malformed receipt — fail-closed. Persistence failure до marker исключает apply, после mutation не выдаёт ложный applied. Terminal receipt + stale snapshot не вызывает повтор.
7. Strict bounded parse, traversal/links/reparse/hardlinks/protected/aliases, existing ticket preservation и preallocation overlap source-target/candidate/producer/workflow_dir проверяются до mkdir. No real secrets, no arbitrary check/model execution, no native MXC. Честные SKIP при недоступном link creation.
8. Воспроизводимый end-to-end demo с реальным core/SubprocessCheckRunner/Git/export/v0.7 и fresh-process decision; прежняя регрессия и независимый Reviewer approved. Исторические 648 PASS/8 SKIP предыдущего этапа не считаются запуском текущего.

Успех v0.8 — связанный и проверенный approval coordinator с persistent human checkpoint. Он не снимает блокировку технической изоляции и не включает автономных пишущих агентов.

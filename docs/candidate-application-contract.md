# Просмотр и применение Git-кандидатов — v0.7

Уточнение цикла 2: пересечения service dir с candidate и source targets
проверяются по strict bundle/plan до mkdir и любых логов. Неверный явный
destination вызывает ValueError; невалидный bundle/plan может вернуть blocked
без выделения каталога (apply journal=None). Даже при source_repo==workspace
review не создаёт directory на пути добавляемого source файла.

Уточнения ревью цикла 1, без изменения API/wire: до первого Git subprocess
lexically проверить `source/.git` и требовать обычный directory (не redirect file,
symlink или reparse). Неверный public container check_evidence — TypeError,
превышение 1000 entries — ValueError. Для added rollback совпадение bytes само
по себе не доказывает владение: нужны успешное exclusive open и идентичность
созданного файла. Если exclusive open не состоялся, существующий чужой target
не удалять, даже если его bytes совпали с after-state; записать rollback conflict.

task_id: `taskorchestra-v0.7`, первичная реализация cycle 0, 2026-12-09. Контракт до кода. Только stdlib, один модуль; существующий export manifest v1 не меняется. Native MXC пользователем запрещён; ни sandbox probes, ни расширение прав провайдеров здесь не выполняются. Dirty v0.6b файлы сохраняются.

## Решения и граница доверия

Отдельный review plan связывает экспорт, baseline, исходные bytes и переданные свидетельства. Apply разрешён только с явным подтверждением digest **этого** плана. Это аудит согласия доверенного оператора, не криптографическое доказательство личности. Применение не является Git commit, подтверждением качества кода, workflow accepted или разрешением запускать код кандидата.

Поддерживаются только добавление/изменение/удаление regular files. Rename уже представлен export как added+deleted. Source checkout изменяется только по согласованному списку файлов; index/HEAD/branch/refs не пишутся. Нет add/commit/merge/reset/clean/push, запуска candidate commands, автоматического объединения, crash recovery или общей транзакции нескольких файлов.

Все producers/editors должны быть остановлены во время review/apply. Проверки links и повторная проверка перед записью уменьшают ошибки, но не дают hostile-process/TOCTOU isolation. При ошибке обязателен guarded rollback текущего процесса, а не обещание восстановления после обрыва питания.

## Точный API и области записи

Developer: только `src/orchestra/candidates.py`, `examples/review_candidate.py`. QA: только `tests/test_candidates.py`. Архитектор: этот документ; документация прогресса и отчёт — Orchestrator. Старые workspaces/core/providers не меняются.

Frozen dataclass, поля обязательны:

```python
CheckEvidence(command: tuple[str, ...], returncode: int | None, result: str)
ApplyApproval(plan_digest: str, reference: str)
ReviewResult(status: str, plan: Path | None, plan_digest: str | None,
             errors: tuple[str, ...])
ApplyResult(status: str, journal: Path | None, errors: tuple[str, ...])

def prepare_review(candidate_dir: Path, *, source_repo: Path, workspace: Path,
                   review_dir: Path, check_evidence: tuple[CheckEvidence, ...] = (),
                   git_executable: str = "git", timeout_seconds: float = 30.0
                   ) -> ReviewResult: ...

def apply_candidate(plan: Path, *, workspace: Path, apply_dir: Path,
                    approval: ApplyApproval | None = None,
                    git_executable: str = "git", timeout_seconds: float = 30.0
                    ) -> ApplyResult: ...
```

ReviewResult.status: `reviewed` либо `blocked`. reviewed означает подготовленный просмотр, не согласие на применение. При blocked plan/digest=None. ApplyResult.status: `applied`, `blocked`, `rolled_back`, `rollback_failed`. blocked — до первой source-мутации; rolled_back — ошибка после начала мутаций, затронутые bytes восстановлены; rollback_failed — полное безопасное восстановление не подтверждено. errors непусты для всех кроме reviewed/applied. journal=None допустим только до выделения apply_dir. Без approval возвращать blocked, source не писать; можно сохранить отказ в новом apply_dir.

Неверные Python типы → TypeError; некорректные значения/пути аргументов → ValueError; существующий review_dir/apply_dir → FileExistsError. Повреждение candidate/plan, отсутствие Git, conflict, Git/IO/timeout в операции — blocked/rollback status с диагностикой. Persistence error никогда не даёт applied; если нельзя сохранить даже результат отказа, допустим OSError наружу. `reference` — непустой текст реального явного разрешения, не автоматически придуманная строка. CLI не создаёт approval при просмотре.

CheckEvidence — переданная trusted-caller запись command/exit/result, **не проверенная модулем** история subprocess. Отображать provenance `caller_supplied_not_verified`; никогда не исполнять command. Пустой evidence tuple допустим и явно показан; ненулевой/None exit не скрывать. Apply не переименовывает эти записи в «tests passed» и не подменяет независимую приёмку задачи.

## Пути, формат и ограничения

workspace — явно разрешённый существующий root. Source repo, candidate, plan и служебные destinations должны оставаться внутри него. Review/apply dirs — новые пути строго внутри workspace/.cache с существующим parent, вне candidate dir и без пересечения с source targets/друг с другом. Не overwrite/cleanup. Необходимые parent dirs добавляемого source файла можно создать, фиксируя их в журнале; после rollback пустые созданные dirs могут остаться, пользовательские directories не удалять.

**До resolve/чтения/записи** проверять lexical существующие ancestor components через lstat: запрет symlink, junction/reparse, special types; regular files с nlink>1 запрещены. Это относится к source targets, candidate blobs, plan snapshots и служебным dirs. Новый source path должен проходить все проверки ancestors. Не использовать followlinks при обходе; не читать секреты.

Candidate relative paths/scopes: POSIX relative, без empty/./../absolute/UNC/drive/backslash/colon/NUL/control chars и Windows `<>|"*?`. Запрет trailing dot/space у любого компонента, device aliases CON/PRN/AUX/NUL/COM1–9/LPT1–9, включая extension. Запрет casefold collisions и file-prefix конфликтов (`a` и `a/b`) независимо от текущей ОС. Компоненты `.git/.codex/.agents/.aws`, `.env`/`.env.*` кроме `.env.example`, `*.pem/*.key` запрещены до content read. Scopes сравниваются компонентами, не строковым prefix. Не исполнять текст/filenames как команды.

Manifest v1 строго UTF-8 JSON object, без NaN/Infinity, duplicate keys, неизвестных/недостающих полей; schema_version ровно int 1, не bool. Поля `repo, workspace, baseline, scopes, changes`. Каждый change ровно `path, action, sha256, size, content_file`; types строгие (size int ≥0, не bool). action только added/modified/deleted. Не доверять manifest.repo: resolved должен совпасть с явно переданным source_repo. manifest.workspace — informational path внутри разрешённого workspace; producer tree может уже отсутствовать, его не читать.

Changes упорядочены по path, уникальны; каждый path покрыт scope. Added/modified имеют lowercase SHA256, size и уникальный `content_file` строго `files/[0-9]{6}.bin`; deleted имеет sha256/content_file=None и size=0. Каждый blob regular, размер/фактический hash совпадают; лишние/неучтённые blobs в files/ запрещены. Не копировать directory tree вслепую. Пустой changes допустим для review; apply пустого плана blocked как no-op.

Лимиты: manifest/plan/каждый blob/snapshot/Git stdout/stderr ≤8 MiB; сумма after bytes ≤64 MiB и сумма before snapshots ≤64 MiB; ≤1000 changes и evidence entries. Evidence result ≤64 KiB UTF-8. Git argv native, без shell и .cmd/.bat, stdin DEVNULL; timeout конечный положительный, не bool; bounded raw logs в собственном .cache directory и cleanup helper как в существующих модулях. Не читать полный environment/config или secrets. Репозиторий/config доверены; module Git-команды только read-only identity/tree/blob. Source обычный repo, не bare/linked; Git metadata не изменяется. Служебные temporary files не помещать в .git.

## Подготовка review и source preconditions

1. Проверить bundle, paths/hashes/types/limits. Получить source HEAD commit и удостовериться `HEAD == manifest.baseline`. OID — полный hex из Git, поддержать SHA-1/SHA-256. Сохранить имя symbolic branch (либо None для detached) и SHA256 raw `.git/index` (либо None, если index отсутствует), не менять index.
2. Для modified/deleted baseline должен содержать regular blob по этому path; фактические source bytes должны **побайтно совпасть с baseline blob**, иначе blocked как dirty-source conflict. Сохранить их в review_dir/before/NNNNNN.bin с hash/size. Raw CRLF не нормализовать: несовпадение raw bytes — конфликт, не повод перезаписать локальные изменения. Для added path отсутствует lexical и baseline entry отсутствует; нельзя overwrite уже существующего untracked файла. Unrelated dirty/untracked source файлы не сканировать/не читать/не менять.
3. Скопировать validated after bytes в review_dir/after/NNNNNN.bin. Числовые snapshots — собственные артефакты, не paths из модели. Existing file permissions сохранить при замене/rollback; executable Git mode не менять. Неподдерживаемые mode/type изменения блокируются.
4. Сохранить plan.json последним. До этого source bytes не изменяются. В plan включить diff/size/SHA256/evidence и точные source preconditions. Для UTF-8 текста ≤64 KiB до/после — bounded unified diff с путями `a/<path>`, `b/<path>`, не terminal escape rendering. Для binary/больших файлов — size/hash summary, diff_kind=binary/omitted, diff=""; ничего не выдавать за полный diff. Diff ≤64 KiB символов/файл, суммарно ≤256 KiB; обрезку пометить diff_truncated=true. Не выводить control sequences из текста в терминал: CLI печатает JSON с escaping.

## Канонический wire plan и digest

Canonical JSON `C(x)`: `json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")`. `H(bytes)` — lowercase SHA256.

Candidate digest = `H(C({"manifest_sha256": H(raw_manifest_bytes), "files": [{"content_file": ..., "sha256": actual_hash, "size": actual_size}, ...]}))`, files отсортированы по content_file. Значимы точные manifest bytes: даже whitespace tamper после review требует нового approval.

plan.json ровно следующие поля; `plan_digest=H(C(body))`, где body — все поля **кроме plan_digest**:

```json
{
  "schema_version": 1,
  "source_repo": "<absolute source>",
  "candidate_dir": "<absolute bundle>",
  "baseline": "<Git OID>",
  "branch": "refs/heads/main",
  "index_sha256": "<hash or null>",
  "candidate_digest": "<digest>",
  "check_evidence": [],
  "changes": [],
  "plan_digest": "<H(C(body))>"
}
```

Каждый changes entry ровно: `path, action, before_sha256, before_size, before_file, after_sha256, after_size, after_file, mode, diff_kind, diff, diff_truncated`. before/after_file — `before/NNNNNN.bin`/`after/NNNNNN.bin` либо None для отсутствующего состояния; absent hash=None,size=0. mode — исходный Git mode `100644`/`100755` для modified/deleted, `100644` для added. diff_kind только text/binary/omitted, diff string, diff_truncated bool. Check evidence JSON ровно `command` array, `returncode` int/null, `result` string, `provenance: "caller_supplied_not_verified"`. Все wire fields и snapshot hashes повторно валидируются при apply, не считать persisted JSON доверенным.

### Минимальная fixture для независимого QA

В disposable repo commit содержит `a.txt = b"old\n"`, `gone.txt = b"bye\n"`; producer меняет a.txt на `b"new\n"`, удаляет gone.txt, добавляет `new.txt = b"hello\n"`. Экспорт scopes `["a.txt","gone.txt","new.txt"]`, changes по порядку a.txt modified/blob000000, gone.txt deleted, new.txt added/blob000001; SHA/size вычислять из этих **точных bytes**, не копировать implementation helper. В review changes идут тем же порядком; snapshots `before/000000.bin` для a.txt, `before/000001.bin` для gone.txt; after `after/000000.bin` для a.txt, `after/000001.bin` для new.txt. Нумерация отдельно для present before и present after, с нуля без пропусков. Baseline/branch/index динамические от реального test repo. Кандидат — v1 wire существующего export, не новый формат.

## Apply, backup и guarded rollback

Выделить новый apply_dir. До source-мутаций: strict parse plan, recompute plan_digest, требовать exact match approval.plan_digest; reference непуст; перепроверить original candidate digest, все before/after snapshot hashes, source identity/HEAD/branch/index и актуальные touched bytes/absence. Любое несовпадение → blocked. Unrelated файлы остаются нетронутыми; изменение только unrelated unstaged файла само по себе не является конфликтом, но HEAD/branch/index и все touched пути должны остаться как при review.

Создать полный backup всех существующих touched source files в apply_dir/backup/NNNNNN.bin, проверить их hashes и записать durable-enough журнал **до первой мутации**. Backup не брать из непроверенного старого файла; source и plan before bytes должны совпасть. Approved plan и approval reference/digest сохраняются рядом. After bytes применяются из проверенных review snapshots, не заново из mutable producer tree.

Применять sorted changes. Existing modifications — собственный temp file в том же parent + os.replace, с сохранением permissions; added — exclusive create (`xb`), не overwrite; deleted — unlink только проверенного конкретного regular source файла. Перед каждой операцией повторно проверить expected current state и ancestors. Проверить результат чтением bytes/absence. Не удалять родительские директории.

Journal apply_dir/journal.jsonl, append UTF-8 JSON: `seq` int с1, `event`, `path` str/null, `data` object. События: `prepared`, `operation_started`, `operation_done`, `error`, `rollback_started`, `rollback_done`, `rollback_conflict`, `finished`. operation_started сохранять/flush до операции; после успеха operation_done. prepared data содержит plan_digest/reference и backup map; finished data содержит итоговый status. Не обещать транзакцию journal+filesystem/fsync/crash recovery.

При любой ошибке после начала мутаций undo в обратном порядке **только те пути, которые эта операция могла изменить**, включая текущую started операцию: если current совпадает со своим after-state — восстановить backup/delete своё added; если current уже совпадает с before-state — ничего не делать; иное состояние → rollback_conflict, **не перезаписывать его**. Проверить конечные bytes всех затронутых путей. Полное восстановление → rolled_back, иначе rollback_failed с конкретными путями и оставленным backup. Ошибки journal/persistence после мутаций также инициируют попытку rollback; невозможность записать журнал не оправдывает applied. Перед rollback не переписывать index/HEAD/branch и не откатывать unrelated редакторские изменения.

## CLI и реальные критерии приёмки

`examples/review_candidate.py review --workspace W --source-repo R --candidate-dir C --review-dir NEW` печатает readable strict JSON plan + digest, не применяет. `... apply --workspace W --plan PLAN --apply-dir NEW [--approve-digest DIGEST --approval-reference TEXT]` без обоих approval args возвращает blocked; никаких default yes/авто-подтверждений и запуска заданий из evidence. Exit 0 — reviewed/applied, 2 — blocked, 1 — rolled_back/rollback_failed. CLI references — запись уже полученного фактического согласия. Library не может самостоятельно доказать наличие human approval.

Root выполняет apply **только в disposable repo внутри .cache**. Тестовые commits — per-command local identity, без root add/commit/config/push. Существующие root/v0.6b файлы не являются кандидатами для автоматического применения.

QA обязательно проверяет: fixture review/diff/hash/evidence; default no approval и неверный digest; added/modified/deleted успешно с backup/journal; dirty touched before review blocked; source HEAD/branch/index/touched change после review blocked; unrelated dirty сохраняется; tamper manifest/blob/plan/before/after snapshot blocked; scope/aliases/prefix/secret/link/reparse/hardlink/path escapes rejected до content read/write; file/aggregate/protocol limits; no index/refs/commits mutation; existing service destinations preserved; injected failure после хотя бы одной настоящей мутации → точное восстановление и rolled_back; concurrent foreign byte replacement при undo → rollback_failed без затирания чужих bytes; journal IO failure не applied; created empty dirs допустимо остаются. Проверки с недоступным link creation честно SKIP, не PASS.

Реальные Git/FS tests, независимое Reviewer approved и предыдущая регрессия обязательны; команды/counts/exit/status сохраняются. No fake PASS и no native MXC launch. Успех v0.7 означает проверяемый review/apply trusted-caller механизм с явным согласием, а не завершение заблокированной технической изоляции.

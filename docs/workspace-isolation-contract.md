# Git workspaces и техническая изоляция — границы v0.6

task_id: `taskorchestra-v0.6`. Архитектурный контракт до реализации, 2026-12-07.

## Рекомендация границ

Разделить приёмку на два проверяемых результата: Git-разделение изменений и технический запрет недопустимой записи. Git worktree обеспечивает первый результат, но **не является sandbox**: процессы по-прежнему могут обращаться к исходному checkout, общему gitdir и другим файлам с правами текущего пользователя. Scope-валидация после выполнения также не предотвращает произошедший доступ.

Минимальный полезный Git-подэтап: отдельные detached worktrees от одного зафиксированного коммита, проверка scope и файлов, reviewable candidate bundle без применения к исходному checkout. Исходная ветка, index и пользовательские файлы не меняются. Git может записывать служебную регистрацию worktree в общий gitdir — это необходимо и явно отличено от изменения source checkout.

Недоверенное выполнение разрешать только через реально проверенный технический backend. Его отсутствие/непройденный probe означает blocked для codewriting execution; не заменять backend значением verified=True, инструкцией агента или наличием worktree. Не обещать secret/read isolation на основании ограничения записи Codex CLI.

## Подтверждённое исходное состояние

Главный агент подтвердил Git 2.55.0.windows.5, root master без коммитов и пользовательские untracked файлы. HEAD отсутствует: из этого checkout нельзя создать baseline worktree. Адаптер должен fail-closed с понятным предложением отдельно подготовить и рассмотреть baseline; не делать за пользователя git add/commit, reset/clean/force или push.

Реальные Git-тесты выполняются только в disposable repositories внутри workspace/.cache. Их тестовые commits допустимы с `git -c user.name=... -c user.email=... commit ...`; глобальная identity/config не меняется. Работающий Git в test repo не является доказательством технической изоляции.

Docker не найден по проверке главного агента. Проверка Architect `codex.cmd sandbox windows --help` в текущем sandbox завершилась exit 1 из-за разрешения home; это не доказывает отсутствия/неисправности Windows sandbox. Native CLI/OS backend и его реальные гарантии требуют отдельного фактического probe.

## Утверждённое решение пользователя и baseline

Пользователь выбрал: «Сначала Git, без системных установок». Реализуется законченный **v0.6a Git-only**, а технический OS sandbox **v0.6b pending**. Никакого фиктивного constant gate API не добавлять; существующий CodexAgentRunner сохраняет read-only и блокировку write_paths. Работающий Git-подэтап допускает accepted после своих проверок и ревью; весь v0.6 не объявляется завершённым.

После первоначальной проверки главный агент создал и проверил локальный baseline `749e8c8df05441c61209d0e1aa65549492743d0d` из ровно 36 рассмотренных v0.5 файлов. Использована существующая локальная identity, глобальные настройки не менялись, push не выполнялся. Новая документация v0.6 в baseline не включена. Указание unborn выше — история проверки, а не актуальное состояние root. Универсальный модуль по-прежнему должен безопасно отказывать для переданного unborn repo; он **никогда сам не создаёт commit**.

## Малый публичный API

Один stdlib модуль `src/orchestra/workspaces.py`. Все структуры — frozen dataclass:

```python
GitWorkspace(repo: Path, path: Path, baseline: str)
WorkspaceResult(status: str, workspace: GitWorkspace | None, errors: tuple[str, ...])
CandidateChange(path: str, action: str, sha256: str | None,
                size: int, content_file: str | None)
ExportResult(status: str, manifest: Path | None,
             changes: tuple[CandidateChange, ...], errors: tuple[str, ...])

GitWorkspaceManager(repo: Path, allowed_root: Path,
                    git_executable: str = "git", timeout_seconds: float = 30.0)
manager.prepare(workspace_dir: Path) -> WorkspaceResult
manager.export(workspace: GitWorkspace, scopes: tuple[str, ...], *,
               export_dir: Path) -> ExportResult
```

Без других обязательных defaults, нет execute/apply/merge/commit/cleanup/remove APIs. `prepared` и `exported` — результат операции, не workflow accepted и не подтверждение безопасности/качества кода. Операционный отказ — `blocked` с непустыми errors. WorkspaceResult при blocked имеет workspace=None; ExportResult при blocked возвращает manifest=None и changes=(), даже если частичные служебные файлы оставлены для диагностики. Ничего автоматически не удалять.

Конструктор проверяет аргументы и существующие repo/allowed_root; Git-команды и выделение рабочих каталогов начинаются в prepare. Неверный Python тип → TypeError, некорректное значение/путь → ValueError, существующий destination → FileExistsError. Остальные Git/IO/timeout отказы метода возвращают blocked. Constructor не требует доступной HEAD; unborn выявляется prepare как blocked. Таймаут — конечный положительный int/float, кроме bool.

Уточнение до реализации проверок: отсутствие разрешаемого native Git — операционная
недоступность, `prepare` возвращает blocked без workspace. Конструктор отклоняет
неверный тип, пустой/NUL launcher и прямые .cmd/.bat; недоступный executable не
маскируется как успех и не требует установки из библиотеки. Это согласовано с
критерием «отсутствие Git → blocked» ниже.

Первый prepare разрешает HEAD в полный commit OID и закрепляет его в manager до конца его жизни, даже если следующий HEAD источника сдвинется. Все его worktrees создаются от этого OID; если объект позже недоступен — blocked. До первого успешного разрешения HEAD baseline отсутствует. Не принимать revision/branch из модели. Поддержка SHA-1/SHA-256 OID без hardcode длины 40 (кроме проверки hex).

## Разрешённые пути и доверие

- repo и allowed_root — существующие абсолютные после resolve директории. Переданный repo должен быть корнем обычного Git working tree: `--show-toplevel` совпадает с repo. Bare repo и source linked worktree отклоняются в минимальной версии; source common gitdir должен совпадать с обычным repo/.git. Служебная регистрация worktrees в этом явно переданном source metadata разрешена.
- allowed_root задаётся доверенным вызывающим кодом; модуль не может сам вывести пользовательское разрешение из произвольного пути. Он **не равен repo и не является его предком**. Если allowed_root внутри repo, он должен целиком игнорироваться Git (`git check-ignore`), например `C:/Users/GalArt/Orchestra/.cache`. Иначе source status загрязнялся бы артефактами самого менеджера. allowed_root вне repo допустим при явном разрешении вызывающего кода: в тестах это sibling directory внутри общего workspace/.cache.
- workspace_dir/export_dir — новые абсолютные после проверки пути внутри allowed_root с существующим parent. Проверить lexical existing через lexists и разрешённый путь; не переиспользовать даже пустой каталог/сломанный symlink. Нельзя совпадать с repo, быть предком repo, попадать в source gitdir, `.git`, `.codex`, `.agents`, `.aws`. Export destination не может совпадать с worktree, быть внутри него или его предком; prepare destination не может пересекаться с уже подготовленным worktree. Учитывать компоненты пути, нормализацию регистра ОС и разрешённые symlink/junction.
- Служебные каталоги менеджера не размещать в защищённых деревьях. При неуспехе уже созданные owned directories оставляются; никакого reset/clean/force/remove/prune.
- scopes — tuple относительных POSIX-путей. Запрещены пустые строки/компоненты, `.`, `..`, `\\`, `:`, NUL, абсолютные/UNC/drive пути; дубликаты/перекрывающиеся scopes и защищённые компоненты `.git/.codex/.agents/.aws` запрещены. Scope обозначает файл или дерево. `src/a` покрывает `src/a/x.py`, но не `src/ab.py`. Пустой tuple допустим только для пустого кандидата.
- Scope является разрешением на **экспорт**, а не предотвращением действий процесса. В v0.6a не запускаются недоверенные producers. Репозиторий, его config и существующий Git binary доверены. Модуль не обещает безопасного открытия hostile repository.
- Не читать/копировать потенциальные локальные секреты: `.env`, `.env.*` кроме `.env.example`, `.aws`, `*.pem`, `*.key` не поддерживаются в экспортируемом дереве; обнаружение соответствующего имени ведёт к blocked до чтения его содержимого. Это ограничение минимального формата, не полноценный secret scanner.

## Git subprocess и prepare

Разрешить git_executable в существующий native executable через shutil.which/absolute path. Запретить .cmd/.bat до и после разрешения. Использовать argv list, shell=False, stdin=DEVNULL; пользовательские пути передавать отдельными аргументами, Git pathspec отделять `--`. Имена revision фиксированы/проверенные OID, не непроверенная строка запроса.

Каждая Git-команда имеет реальный timeout. stdout/stderr перенаправляются в собственные временные бинарные файлы внутри allowed_root; читать не более 8 MiB + 1 byte для обнаружения превышения, в память возвращать не более 8 MiB. Превышение/неполный вывод → blocked, не продолжать с усечённым списком путей. stdout для NUL-протоколов разбирать как bytes, пути декодировать строгим UTF-8; stderr для errors — UTF-8 с replacement. Нулевой exit с невалидным протоколом тоже blocked. Без квоты файлов на диске; временные файлы принадлежат только этой операции. При timeout разрешён существующий внутренний helper `_stop_process` из providers.codex: bounded best-effort без дублирования process manager; ошибки cleanup включать в errors. POSIX process group как в текущем адаптере.

Для workspace Git-команд добавлять per-command `-c core.hooksPath=ABS_EMPTY_OWNED_DIR`, где пустая директория создана менеджером внутри allowed_root. Ничего не писать в local/global config. Source baseline commit главного агента этим модулем не выполняется и не подпадает под override. Репозиторные clean/smudge/process filters не считаются нейтрализованными таким override; поддержка только доверенного config явно обязательна. Submodules/gitlinks и symlink entries не поддерживаются.

Для всех managed Git-команд, включая prepare checkout, также передавать per-command `-c core.autocrlf=false -c core.eol=lf`: это предотвращает унаследованное преобразование LF→CRLF без записи настроек в config. Явные `.gitattributes` и доверенные filters всё ещё могут преобразовывать содержимое; такие raw-отличия не скрываются и могут привести к blocked при узком scope.

prepare до checkout проверяет baseline tree (`git ls-tree -r -z`): поддерживаются только обычные файлы mode 100644/100755. Gitlinks (160000), symlinks (120000), запрещённые имена и невалидные пути → blocked. Затем создаёт detached worktree: `git worktree add --detach ABS_NEW_PATH BASELINE_OID`. Не создавать ветку и не переключать source HEAD/index. Возвращать prepared только если checkout зарегистрирован и его HEAD соответствует baseline. Зафиксировать выпущенный GitWorkspace в manager; export принимает только workspaces, подготовленные **этим экземпляром**, а не произвольную dataclass с подходящими строками.

Dirty/untracked исходного checkout допустимы: baseline — только сохранённый commit, незакоммиченные файлы не копируются и не stage-ятся. Это явно сообщается в README/demo. Исходные tracked/untracked файлы не меняются; source git metadata получает только служебные worktree registrations. Новый destination внутри source/.cache является явно разрешённым новым путём, не обещанием отсутствия любых новых записей в файловой системе source.

## Scope-проверка и экспорт без применения

Авторитет кандидата — **фактическое конечное содержимое worktree**, а не версия index или отчёт модели. Сначала проверить Git identity/common gitdir/path подготовленного workspace; подменённый worktree/metadata → blocked. Служебный root `.git` файл — metadata link, не кандидат; сверить принадлежность зарегистрированному worktree и не экспортировать его.

Для полного охвата сравнить baseline tracked tree с фактическим деревом файлов worktree, не доверяя только `git diff`: ignored/untracked файлы и изменения с assume-unchanged/skip-worktree не должны исчезать из проверки. Обойти дерево без следования ссылкам; кроме проверенного root `.git` любые symlink, junction/reparse directory, special file или regular file с hardlink count > 1 → blocked. Не читать содержимое ссылок. Существование path вне scopes среди **изменённых**/новых/удалённых файлов → blocked. Неизменные baseline файлы за scope допустимы.

Дополнительно получить список index-vs-baseline (`git diff --cached --name-only --no-renames -z BASELINE --`) и требовать scopes для каждой его стороны, даже если рабочий файл позднее восстановлен. Это исключает спрятанную staged версию за формально разрешённым final working tree. Rename трактуется как delete+add: и исходный, и новый путь должны быть разрешены. Изменения mode фиксировать или fail-closed блокировать, но не терять молча; минимальная версия **блокирует изменение file mode**. Новые файлы экспортируются как обычные 100644 независимо от Windows executable mapping.

Для сопоставления baseline содержимого получать blob по OID через `git cat-file blob OID`, а не shell/rev с недоверенным именем файла. Сравнение побайтное; binary/CRLF допустимы. Изменения нормализации checkout (например, autocrlf) рассматриваются как реальные отличия; модуль не меняет config и не обещает textconv-преобразований. Файл максимум 8 MiB, сумма raw contents экспортируемых файлов максимум 64 MiB; превышение → blocked. Перед чтением проверять тип/path; symlink race и конкурентное изменение worktree не защищены: producer должен быть остановлен до export, этот precondition документирован.

После успешной валидации выделить export_dir эксклюзивно. Сохранить:

```text
export_dir/
  manifest.json
  files/
    000000.bin
    000001.bin
```

Порядок изменений — лексикографически по относительному POSIX path. CandidateChange.action: `added`, `modified`, `deleted`. Для добавления/изменения raw bytes хранятся под числовым именем, sha256 — lowercase hex, size — число байтов, content_file — относительный `files/NNNNNN.bin`. Для deleted: sha256=None, size=0, content_file=None; ничего в source не удаляется. Не строить filesystem path экспортера из непроверенного пути кандидата.

manifest.json — строгий UTF-8 JSON, ensure_ascii=False/allow_nan=False: `schema_version: 1`, `repo`, `workspace`, `baseline`, `scopes` (array), `changes` (массив сериализованных CandidateChange). Сохранить manifest последним после содержимого. Пустой кандидат корректен: changes=[], files/ пуст. ExportResult.manifest — абсолютный путь к manifest. Экспорт НЕ является применением patch или одобрением кода: пользователь/следующий этап рассматривает manifest и bytes, проверки и Reviewer идут отдельно.

Никакого автоматического apply в исходный checkout, объединения двух producer trees, reset/clean/удаления или push. Будущая интеграция возможна только через отдельный согласованный этап с revalidation baseline, конфликтов, проверками и review. Пока перенос кандидатуры — reviewable data, а не запуск её содержимого.

## Области записи и реальные проверки

Developer пишет только `src/orchestra/workspaces.py` и полезный `examples/run_workspace_demo.py`; необязательные экспорты в src/orchestra/__init__.py допускаются без изменения существующих API. QA пишет только `tests/test_workspaces.py`. Главный агент ведёт README/PROJECT_CONTEXT/отчёт. Новых зависимостей/системных установок нет. Core/runner/Codex sandbox policy остаются без изменений.

Demo использует новый disposable repository **внутри** разрешённой .cache, создаёт один локальный test commit с per-command identity, подготавливает два worktree от одного baseline, делает явно scripted изменения файлов и экспортирует разрешённые candidate bundles. Source sentinel/index/HEAD проверяются неизменными. Это демонстрация Git API, не AI-команда и не technical sandbox. Все собственные артефакты остаются для осмотра, без cleanup. CLI demo может принять только новый `--run-dir` внутри существующего workspace/.cache.

Обязательные QA-сценарии:

1. Реальный Git init/add/commit только disposable repo внутри workspace basetemp; local per-command identity, никаких root commits или global config.
2. Два detached worktree с одним captured baseline, изменения одного не меняют другой/source; source ветка/index/файлы сохранены. Dirty source не переносится; новое source HEAD не меняет baseline уже созданного manager.
3. Отсутствие Git/commit, non-repo/bare, неверный gitdir, Git nonzero/timeout/oversized output → blocked с причиной. Неверные API arguments и существующие destinations отклоняются до мутации.
4. Modified/added/deleted, staged+unstaged, ignored/untracked, rename обе стороны, staged out-of-scope при восстановленном finalfile, assume-unchanged/skip-worktree modified finalfile — покрыты без потери изменений. Path `src/a` не покрывает `src/ab`.
5. Out-of-scope и metadata paths, абсолютные/.. /UNC/drive, symlink/junction/hardlink/special types и secret-like имена не экспортируются. Если создание link недоступно — честный skip, не PASS. Mode change blocked.
6. Raw binary/CRLF bytes, SHA256/size/порядок manifest, пустой экспорт, file/aggregate лимиты, отказ overwrite, поддельный GitWorkspace и подменённое metadata. Частичный IO failure не возвращает exported.
7. Demo реально запускается без модели/сети, сохраняет reviewable артефакты; прежние Payroll/Codex/core тесты проходят; независимое Reviewer approved. Все команды/codes/counts и skips сохраняются.

v0.6a accepted требует успешных обязательных локальных проверок и review. OS sandbox/secret isolation/live codewriting **не входят** в этот утверждённый Git-first подэтап, не заявляются реализованными и сохраняются как pending v0.6b.

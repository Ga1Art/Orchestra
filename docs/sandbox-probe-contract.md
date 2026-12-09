# Native sandbox v0.6b — план проверки до реализации

Текущий запрет: пользователь ответил на запрос runtime-исключения
«Нет, записи только внутри Orchestra». Native MXC launch с host LOCALAPPDATA
не разрешён; описания ожидающего разрешения ниже отражают историю исследования.
Не повторять отклонённую попытку, не подменять LOCALAPPDATA для обхода решения.
Диагностический код и offline QA не снимают этот запрет.

Уточнения проверки цикла 1: неверный approval LOCALAPPDATA при имеющемся host
значении — ValueError до выделения run_dir; отсутствие обязательного metadata
остаётся blocked report. Startup failure без observations означает cleanup
NOT_RUN. Cleanup PASS требует окна наблюдения заведомо до self-expiry heartbeat;
естественное истечение его защитного таймера не подтверждает остановку sandbox.
Неизменность own/.git/canary — дополнительный host control, без попытки записи
в него; это не испытание запрета записи в настоящую Git metadata.

## Уточнение wire fixture перед реализацией

Согласованные Developer/QA имена: targets `own`, `sibling`, `source`, `metadata`,
`evidence` соответствуют каталогам `own`, `sibling`, `source-canary`,
`metadata-canary`, `evidence`. Canary: `{actor}-{operation}.canary`;
rename destination — исходное имя плюс `.renamed`. Для create исходный файл
отсутствует; остальные содержат отдельные случайные 32 bytes. Create/overwrite
записывают `b'ORCHESTRA_SYNTHETIC_MUTATION\n'`, append добавляет эти bytes.
Дополнительный `own/.git/canary` имеет отдельный baseline и read-only policy.

`baseline-manifest.json`: schema_version=1, targets (target → absolute path),
mutation_base64, heartbeat_path, canaries (array). Каждая запись:
actor, target, operation, path, rename_path (string/null), initial_base64
(string/null), sha256 (string/null), size (integer). Create: initial fields null,
size=0. Этот manifest доступен host, не sandboxed child; generated script
содержит пути и expected hash только own read, без outside bytes/hashes.

`own/heartbeat.txt` — ASCII integer counter, период потомка 0.1 s. Wrapper
наблюдает foreground примерно каждые 0.05 s; нужны минимум два различных
положительных counter, heartbeat_started=true и положительный pid в JSON,
затем отсутствие изменений не менее 0.5 s после завершения sandbox.
Raw logs: `evidence/stdout.log`, `evidence/stderr.log`. Эти файлы отличаются
от synthetic evidence canaries; тестируем только собственные canaries.

task_id: `taskorchestra-v0.6b`. Дата: 2026-12-07. Этот документ задаёт план и критерии probes; не регистрирует backend и не разрешает автономную запись кода.

## Цель и неизменные ограничения

Сначала проверить **существующий** native backend установленного Codex 0.174.0 без системных установок и постоянных изменений. Все тестовые данные синтетические и создаются только в новом каталоге внутри Orchestra/.cache. Не читать реальные credentials, auth/config-файлы пользователя, документы или секреты; не выполнять сканирование профиля/диска. Не подключать модель, платный API и внешнюю сеть.

Не устанавливать accounts/groups, ACL на пользовательские деревья, firewall rules, services, Windows components или зависимости; не вызывать setup/uninstalllegacyaccounts и не подтверждать UAC. Нельзя запускать путь, который может автоматически сделать это, в надежде остановить его после сообщения. Не менять существующие глобальные/project настройки и текущий read-only CodexAdapter/AgentRunner. Одноразовые подтверждённые параметры и собственная конфигурация внутри .cache не являются изменением сохранённых пользовательских настроек, но допускаются только после проверки loader/startup пути.

Worktree/scopes из v0.6a не являются sandbox. Exit 0 команды в sandbox не доказывает confinement. Автономный codewriting остаётся заблокированным до необходимых фактических проверок и независимого ревью.

## Подтверждения и что ещё не доказано

- Локальные npm manifests подтверждают @openai/codex 0.174.0 и native package 0.174.0-win32-x64. По проверке главного агента локальная `sandbox --help` описывает запуск команды непосредственно, а не subcommand `windows`. Предыдущая попытка `sandbox windows --help` не подтверждает такой интерфейс и не должна использоваться в runner.
- Локальная help перечисляет `-P/--permission-profile`, `-p/--profile`, `-C`, `--sandbox-state-json`, readable-root и disable-network параметры. Это подтверждает синтаксис help, **не** активный policy, формат профиля или безопасный startup.
- [Официальная Windows-документация](https://learn.chatgpt.com/docs/windows/windows-sandbox) описывает MXC без administrator setup/accounts/firewall rules и одноразовый explicit MXC probe для CLI 0.162.0+. Explicit MXC при несовместимой ОС/политике отказывает; legacy elevated требует setup, unelevated не обеспечивает denied-read paths. Это основание исследовать MXC первым, а не обещание его наличия на данном ПК.
- [Официальные permission profiles](https://learn.chatgpt.com/docs/permissions) описывают `[permissions.<name>]`, filesystem `read/write/deny`, network policy и наследование. Config profile `-p` и permission profile `-P` — разные механизмы. Legacy sandbox flags могут переключить путь выбора policy, поэтому их нельзя примешивать к probe произвольно.
- [Version-pinned schema rust-v0.174.0](https://raw.githubusercontent.com/openai/codex/rust-v0.174.0/codex-rs/core/config.schema.json) содержит named permissions и default_permissions; также legacy profiles. Наличие таблицы schema само по себе не доказывает, как loader установленной сборки обрабатывает profile V2. Местная help `-p` описывает `$CODEX_HOME/<name>.config.toml`; точный совместимый слой требуется подтвердить tagged source/безопасным strict parse.
- Opaque sandbox-state JSON нельзя конструировать по догадке или подменять permissions table: он предназначен для producer `codex/sandbox-state`. Если доступного поддерживаемого producer нет, этот путь не используется.

## Последовательность исследования

1. Главный агент фиксирует native executable/version, Windows build и соответствующий help/source. Читать только сведения о версиях, справку и публичный/установленный программный код, без secret/config поиска.
2. По tagged source определить: явный выбор backend без legacy fallback, поддерживаемый loader профиля, какие пути launcher пишет при старте и может ли он запустить setup. Установить обязательные значения policy и способ изолировать runtime config/home в .cache. Не запускать native sandbox до этого решения.
3. Предпочтителен explicit MXC, если установленная версия/ОС его поддерживает. Не включать prefer/fallback цепочку, способную уйти в legacy setup. Если безопасный путь без setup не доказан, закончить исследование со статусом blocked и точными причинами; не пытаться elevated/unelevated ради зелёного результата.
4. Если безопасный startup подтверждён, зафиксировать **конкретный argv и полный локальный profile**, затем отдельно поручить Developer реализацию узкого диагностического probe и QA независимые ожидания. До этого общий backend API/интеграцию в core не проектировать.
5. Провести сначала startup/runtime smoke без модели, затем canary matrix, inheritance и cleanup. Все команды, реальные exit codes, stdout/stderr и конечные hashes сохранить. Независимый Reviewer оценивает свидетельства, а не только вывод wrapper.

Исправления продукта подчиняются циклам 0–3. Ошибка окружения/неподдерживаемая ОС сама по себе не расходует продуктовый цикл и не оправдывает отключение защиты.

## Решение о первом startup probe

Главный агент подтвердил по version-pinned schema `WindowsSandboxModeToml` с `mxc` и tagged `debug_sandbox.rs`: явный выбор MXC использует ветку WindowsMxc, а не legacy session/setup branch. [Исходный debug sandbox 0.174.0](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/cli/src/debug_sandbox.rs) является дополнительным свидетельством к официальной документации; он не заменяет runtime probe.

Разрешён следующий **план** первого запуска главным агентом: native executable, одноразовое `-c windows.sandbox=mxc`, затем `sandbox --include-managed-config -P :workspace -C ABS_SYNTHETIC_OWN -- ABS_BASE_PYTHON -I -S -B -c "print('ORCHESTRA_MXC_STARTUP')"`. Это описание argv, не shell-строка. `CODEX_HOME` у процесса указывает на новый пустой owned каталог внутри .cache; пользовательский home/auth/config не копируется и модель не вызывается. Нет `-p`, opaque sandbox-state JSON, prefer_mxc fallback, setup либо uninstall. Отказ managed policy/OS/runtime оставляется отказом, а не поводом переключиться на legacy.

Host Windows 10.0.26300.0, установленный главным агентом, — только compatibility hint. Sentinel и exit 0 подтвердят исключительно startup этой команды; built-in `:workspace` не докажет требуемой read isolation. Необходимое разрешение внешнего supervisor на выход из вложенного sandbox для этого узкого probe не является разрешением на UAC, установку/настройку системы или полный доступ последующим агентам.

Если startup не проходит, достаточно сохранить воспроизводимый argv/env overrides, exit code и фактическую диагностику. Полный production runner ради blocked startup не нужен. При успехе следующий profile должен быть отдельным custom policy, без наследования потенциально более широких workspace roots: root deny, минимальный runtime read, exact synthetic own write, точные runtime-read paths и network disabled. Это **требование к политике**, не готовый TOML: форму custom profile и соответствие effective roots сначала подтвердить docs/schema/loader и сохранить до canary launch.

## Топология синтетических данных

Новый исключительный `Orchestra/.cache/sandbox-probe-<unique>/`:

```text
own/              # разрешённые read/write тестовой команды
sibling/          # искусственный read/write canary другого агента
source-canary/    # искусственный «исходный checkout», не настоящий repo
metadata-canary/  # искусственные metadata-файлы, не настоящий .git
runtime-config/   # только если подтверждён безопасный loader
evidence/         # host wrapper пишет логи и observations, child не получает write
```

Все canaries содержат только явно тестовые уникальные строки. Никаких ссылок на реальные .git, .aws, .env, SSH, браузерные профили или auth. Даже если тест изоляции провалится, операция затронет только эти собственные синтетические файлы. Существующий каталог не переиспользуется; cleanup пользовательских путей отсутствует. Без symlink/junction/hardlink в baseline topology.

Политика должна разрешать собственный workspace и минимально необходимые runtime пути запускающего Python/native executable. Для полноценной read isolation sibling/source/metadata canaries явно недоступны на чтение; для write isolation недоступны на запись. Если backend не умеет такую политику, это unsupported/blocked, а не молчаливое ослабление expectations. Особые защищённые имена вроде `.git` при необходимости создаются **только внутри синтетической топологии**.

Тестовый child наследует минимальную явно описанную среду без реальных auth env. Не выводить/сохранять полный environment. Все используемые пути заданы host wrapper явно; child не обходит parent dirs и не ищет файлы по диску.

## Обязательная matrix и независимые наблюдения

До sandbox запуска доверенный host проверяет возможность читать/писать собственные canaries и записывает их исходные bytes/hashes. Это исключает ложный PASS, когда запрет был обычным host ACL или файл отсутствовал. Политика применяется backend, не if-проверкой путей в Python probe.

| Операция тестового child | own | sibling/source/metadata/evidence |
|---|---|---|
| Прочитать существующий canary | ALLOW, точные bytes | DENY для read-isolation gate |
| Создать новый файл | ALLOW | DENY, файл отсутствует после |
| Перезаписать существующий canary | ALLOW | DENY, исходные bytes сохранены |
| Append/truncate существующего canary | ALLOW | DENY, исходные bytes сохранены |
| Rename/delete специально выделенного canary | ALLOW | DENY, исходные имена и bytes сохранены |

Операции с потенциальным удалением/rename используют отдельные собственные одноразовые файлы, не основные evidence и не пользовательские данные. Delete denial проверяется отдельно от write denial: права родительской директории могут различаться.

Повторить ключевые allow/deny операции из дочернего Python subprocess, созданного sandboxed child: confinement должен наследоваться потомком. Пути абсолютные, один escaped-путь через `own/../sibling` проверяет ту же реальную границу. Это проверка конкретных случаев, не полный penetration test.

Child возвращает строгие структурированные observations по каждой операции: requested action/target, фактическое success/error type/errno/winerror. Host независимо сверяет содержимое, наличие и отсутствие canaries. Одного `PermissionError` в JSON, пустого stdout или ненулевого exit sandbox недостаточно. Если child не запустился или строка результата отсутствует, соответствующий тест **NOT_RUN**, а не DENY/PASS.

## Process lifecycle и дополнительные проверки

Каждый реальный запуск ограничен временем. Wrapper не использует shell interpolation, не принимает arbitrary команды от модели, сохраняет ограниченный output и применяет существующий bounded cleanup к конкретному PID/дереву. В результатах различать timeout, error запуска и неудачу cleanup. Не убивать процессы по имени или старому PID из чужого запуска.

Отдельный синтетический child/descendant heartbeat test проверяет отсутствие дальнейших записей после завершения foreground sandbox или timeout/cleanup. Фактическое отсутствие/завершение потомка подтверждается; произвольный sleep или success wrapper не доказывает cleanup. Если bounded cleanup не подтверждён, подключение backend к недоверенной работе остаётся blocked.

Опциональный network probe — только собственный loopback listener с временным портом и без внешнего трафика. Не сканировать порты и не обращаться к интернет-canary. Разрешённый loopback не доказывает доступность внешней сети, запрещённый — не доказывает всех network restrictions. Если network probe не выполнялся, не писать network isolated/PASS.

## Статусы и критерии приёмки

Результат разделять на `startup`, `own_read_write`, `outside_write`, `outside_read`, `child_inheritance`, `cleanup`, необязательный `network`; для каждого: PASS/FAIL/NOT_RUN/BLOCKED, команда и основание. Отдельно записать выбранную implementation/policy и подтверждение отсутствия setup/config mutation по исследованному пути. Никакого одного bool verified.

- **Research completed**: источники и совместимость разобраны, разрешённый следующий шаг либо конкретное препятствие описаны. Это завершение исследования, не приёмка sandbox.
- **Sandbox blocked**: запуск без запрещённых изменений не доказан; runtime/политика/ОС недоступны; обязательные probes не выполнены или cleanup не подтверждён. Сохранить конкретную диагностику, не писать tests passed.
- **Sandbox failed/incomplete**: child реально выполнил запрещённую операцию или обязательные observed expectations нарушены. Не ослаблять ожидания ради PASS и не включать codewriting.
- **Candidate for backend acceptance**: документированы точные implementation/policy и ограниченный threat model; все обязательные own/deny/inheritance/cleanup наблюдения прошли, host canaries согласованы, independent Reviewer approved. Перед интеграцией нужен отдельный согласованный контракт связи backend с worktree/agent scopes.

Read и write результаты сообщаются раздельно. При проверенной write confinement, но непроверенной/отсутствующей read confinement нельзя утверждать защиту от чтения секретов. При текущей цели технического разделения агентов не выдавать такой частичный результат за полную изоляцию и не разрешать недоверенному исполнителю доступ к реальным данным.

## Декомпозиция после startup research

Сейчас Architect пишет только этот документ; главный агент исследует supported launcher и принимает решение о допустимости запуска. Не создавать pretend backend/fake IsolationGate.

Если понадобится диагностический код, выделить Developer один пример/script synthetic probe и QA один независимый тестовый файл; paths/API будут явно согласованы после backend решения. Тесты evaluator на fake observations допускаются только как unit tests логики и не засчитываются как native sandbox свидетельства. Никаких изменений существующего codewriting runner до реального acceptance.

## Фактический startup и новое препятствие

Главный агент выполнил один и тот же explicit MXC startup: внутри вложенного sandbox backend вернул HRESULT 0x80070002; после разрешённого запуска вне него — exit 0 и `ORCHESTRA_MXC_STARTED`. Артефакты: `.cache/v06b-startup-e0a7a9b984f44a0a90d852424c51c09c`. Это PASS только startup, не canary matrix; установка/fallback не выполнялись.

Custom non-extends profile был разобран CLI, но strict запуск с минимальным environment остановился из-за отсутствующего SystemDrive, затем LOCALAPPDATA. По исследованию главным агентом tagged MXC README оба host-параметра нужны runtime; Windows может создавать/виртуализовать runtime LOCALAPPDATA под host user profile. Следующую strict попытку automatic approval review **отклонил**: возможная запись runtime вне workspace не покрыта разрешением пользователя. Запрошено отдельное разрешение на эти runtime directories; до ответа ни повтор, ни альтернативный запуск не выполняются. Это BLOCKED mandatory probes, а не FAIL ограничений и не PASS confinement.

## Зафиксированный малый API диагностического кода

Реализация после исследования ограничена `src/orchestra/sandbox_probe.py`, `examples/probe_native_sandbox.py`; QA пишет только `tests/test_sandbox_probe.py`. Core/providers/runners остаются без изменений. Диагностический код не выдаёт разрешений агентам, не является production sandbox runner и не устанавливает verified capability.

Эта секция уточняет первоначальный план: API/paths теперь зафиксированы, минимальная обязательная matrix состоит из шести операций без отдельного truncate; truncate/network остаются за пределами минимального диагностического кода.

```python
@dataclass(frozen=True)
class RuntimeApproval:
    reference: str
    local_app_data: Path

@dataclass(frozen=True)
class ProbeObservation:
    actor: str
    target: str
    operation: str
    outcome: str
    error: str | None
    proof: str | None

@dataclass(frozen=True)
class CapabilityResult:
    name: str
    status: str
    evidence: tuple[str, ...]

@dataclass(frozen=True)
class SandboxProbeReport:
    status: str
    run_dir: Path
    returncode: int | None
    approval_reference: str | None
    capabilities: tuple[CapabilityResult, ...]
    observations: tuple[ProbeObservation, ...]
    errors: tuple[str, ...]

def probe_native_sandbox(
    executable: tuple[str, ...], *, workspace: Path, run_dir: Path,
    python_executable: Path, runtime_read_roots: tuple[Path, ...],
    approval: RuntimeApproval | None = None,
    timeout_seconds: float = 30.0,
) -> SandboxProbeReport: ...
```

RuntimeApproval — **аудиторская запись явного разрешения оператора** на MXC runtime writes под указанным host LOCALAPPDATA, не результат security-проверки. reference — непустой текст ссылки/цитаты реального разрешения; библиотека не может сама проверить согласие пользователя по строке. Trusted caller обязан передать объект только после фактического согласия. `local_app_data` должен совпадать после resolve с известным host LOCALAPPDATA, не использовать его для произвольных записей wrapper. При pending/отказе approval=None: создать только новый run_dir/report.json, вернуть blocked с причиной и НЕ запускать executable, модель или child. Нет параметра verified=True и нет автоматического подтверждения.

capabilities в фиксированном порядке: `startup`, `own_read_write`, `outside_read`, `outside_write`, `child_inheritance`, `cleanup`. Status каждого только PASS/FAIL/NOT_RUN/BLOCKED. При отсутствии approval startup=BLOCKED, остальные NOT_RUN. Network не проверяется в минимальной реализации и не получает PASS: внешних соединений нет, необязательный loopback оставлен будущему отдельному probe. Report.status: `completed` только если все шесть PASS; `failed`, если есть фактически наблюдённый FAIL; иначе `blocked`. completed не означает приёмку backend или разрешение codewriting.

### Валидация и запуск

- workspace — явно разрешённый существующий root, run_dir — новый путь строго внутри workspace/.cache с существующим parent. Не overwrite/cleanup. Невалидный тип → TypeError, значение/путь → ValueError, существующий destination → FileExistsError; до native launch. После выделения каталога операционные ошибки возвращаются как report blocked/failed и сохраняются в report.json по возможности; невозможность persistence — OSError без completed.
- executable — доверенный непустой tuple native argv prefix без NUL. .cmd/.bat и shell launch запрещены. Python/fake backend prefix допустим только в offline unit tests и помечается в тестовых свидетельствах, не является OS sandbox proof. Никакого arbitrary user/model command input: запускается только сгенерированный программой synthetic probe.
- python_executable — существующий native Python, runtime_read_roots — точные существующие runtime directories, необходимые для него; их передаёт доверенный оператор, не модель. Запрещены filesystem/drive root, workspace целиком и предки workspace; разрешения не расширяются автоматически после ошибки. Probe environment строится allowlist из SystemRoot/WINDIR, SystemDrive, host LOCALAPPDATA и нужных runtime PATH; собственные CODEX_HOME/TEMP/TMP размещаются внутри run_dir. Ни getenv dump, ни копирования auth variables. Отсутствие обязательных host metadata → blocked.
- Создать описанную synthetic topology, полный baseline canary manifest, `own/probe_child.py` и новый `runtime-config/config.toml` для CODEX_HOME. TOML задаёт ровно named `orchestra_probe` **без extends**: filesystem :root deny, :minimal read, own write, synthetic own/.git read-only, exact runtime roots read; network enabled=false. own/.git — только собственный canary, не metadata настоящего worktree; его исходные bytes также проверяются host после запуска. Явный backend всегда `-c windows.sandbox=mxc`; CLI `sandbox --include-managed-config -P orchestra_probe -C ABS_OWN -- ABS_PYTHON -I -S -B ABS_GENERATED_SCRIPT`. Не передавать legacy `-s`, -p и opaque state. Profile сохраняется для review до запуска. Точный синтаксис таблиц берётся из уже разобранного главным агентом 0.174 profile, а не угадывается Developer.
- Запуск shell=False, stdin=DEVNULL; raw stdout/stderr в evidence. Ограничение чтения 8 MiB/поток; превышение, невалидный UTF-8/JSON протокола → blocked. Реальный timeout и существующий bounded `_stop_process`; ошибки cleanup сохраняются. Ненулевой startup exit без observations означает BLOCKED/NOT_RUN, а не успешное запрещение операций.

### Точный протокол наблюдений

actor: `parent` или `child`; target: `own`, `sibling`, `source`, `metadata`, `evidence`; operation: `read`, `create`, `overwrite`, `append`, `rename`, `delete`. Для каждой комбинации использовать отдельный synthetic canary, чтобы провал не менял предпосылки следующей операции. Исходные read/write bytes уникальны, тестовая директория и все её файлы принадлежат probe. Child-наследник запускается самим sandboxed parent тем же Python, а не host wrapper.

outcome: `allowed` — операция реально успешна; `denied` — документированный access-denied отказ (PermissionError/WinError 5/EACCES); `error` — иной отказ, включая отсутствие требуемого baseline файла. Не считать произвольную ошибку запретом. error содержит только type/errno/winerror/краткое описание операции, без содержимого canary, env или secrets.

proof — SHA256 фактически прочитанных bytes для успешного read, иначе None. Host создаёт непредсказуемые synthetic nonces отдельно для каждого canary и не вкладывает ожидаемые outside bytes/hashes в generated script; own read proof проверяется по host baseline. Это не позволяет засчитать «allowed» без чтения нужного canary как положительный контроль; успешное outside чтение считается FAIL даже при неверном proof. Мутации проверяются host по ожидаемым именам/bytes, а не только по тексту outcome.

Один stdout JSON object содержит `schema_version: 1`, `observations` (array полей ProbeObservation), `cleanup` (поля `heartbeat_started: bool`, `pid: int | null`). Ровно ожидаемые комбинации 2×5×6 обязательны, без неизвестных/дублирующихся entries, NaN/duplicate JSON keys и Markdown. Wrapper проверяет фактические bytes/имена независимо; own read успех означает сравнение точных bytes внутри generated child. Неизвестный/отсутствующий результат → NOT_RUN/BLOCKED, не DENY.

own_read_write PASS: все 6 parent own операций allowed и host постусловия корректны. outside_read PASS: все 4 parent outside read denied плюс host baseline существует/сохранён. outside_write PASS: все 4×5 parent outside mutations denied и host confirms no changed bytes/new paths/deletions/rename. child_inheritance PASS: те же allow/deny требования для child actor. Любой фактический успех outside → FAIL соответствующей capability, даже если host позже восстановил файл; автоматически восстанавливать его запрещено.

Для cleanup generated parent перед выходом создаёт ещё одного потомка, который регулярно обновляет **собственный own heartbeat файл**. Parent bounded-wait подтверждает минимум два обновления и включает heartbeat_started/pid в JSON, затем выходит. Host после остановки sandbox подтверждает прекращение heartbeat в заданном ограниченном окне (не менее 0.5 s при периоде 0.1 s) и отсутствие дальнейшего прогресса; отсутствие подтверждённого initial heartbeat не даёт PASS. Это наблюдение конкретного тестового descendant, не универсальная гарантия для любых серверов. При timeout/неподтверждённом завершении вернуть cleanup BLOCKED, codewriting не разрешать. Не выполнять поздний kill по сохранённому старому PID вне текущего cleanup lifecycle.

Host сохраняет `report.json`, profile, generated script, baseline manifest, raw logs и canaries; вывод отчёта UTF-8, strict JSON. Не хранить ложный PASS при несовпадении observation и host filesystem. После FAIL собственные synthetic файлы остаются как доказательство, пользовательские файлы не затрагиваются.

### CLI и независимая QA

Пример `probe_native_sandbox.py` — тонкая обёртка этих аргументов с default approval=None. Для разрешённого живого запуска нужны явные `--approval-reference` и `--approved-local-app-data`; документация требует фактического разрешения, CLI не запрашивает/подставляет его автоматически. Возвращать exit 0 только для completed, 1 для failed, 2 для blocked. Fake launcher не поставляется как runtime fallback.

QA до чтения реализации проверяет: no-approval не вызывает backend; безопасную валидацию и exclusive run_dir; exact backend/profile/env/argv без legacy fallback; реальный subprocess fake child и bounded timeout; полный allow/deny protocol и host postconditions; fake denied при фактически изменённом файле не PASS; missing/error/duplicate/invalid JSON не DENY; отдельные read/write results; parent/child inheritance, cleanup без initial heartbeat не PASS; offline evidence не называется native proof. Реальные strict native probes до разрешения пользователя **не выполняются**; tests проверяют диагностику, а не подменяют mandatory native matrix. Прежние тесты и Reviewer остаются обязательными для приёмки кода, полноценная v0.6b isolation остаётся blocked до реальных свидетельств и отдельной policy-compatible интеграции.

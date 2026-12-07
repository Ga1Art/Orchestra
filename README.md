# Orchestra

Orchestra — проект универсальной мультиагентной системы, начиная с команды разработки ПО. Подготовлены инструкции команды (v0.2), учебный Payroll Demo (v0.3), адаптер Codex CLI (v0.4), ядро workflow (v0.5) и Git-менеджер рабочих копий (v0.6a). Настоящие run/resume адаптера проверены на CLI 0.174.0. Автономная запись кода через текущий read-only мост и техническая изоляция процессов пока не поддерживаются.

## Файлы команды

```text
Orchestra/
├── AGENTS.md
├── PROJECT_CONTEXT.md
├── README.md
├── config.yaml
├── .gitignore
├── agents/
│   ├── architect.md
│   ├── developer.md
│   ├── qa_engineer.md
│   └── reviewer.md
├── workflows/
│   └── software_development.md
├── src/orchestra/
│   ├── orchestrator.py
│   ├── runners.py
│   ├── workspaces.py
│   └── providers/codex.py
├── examples/
│   ├── run_workflow_demo.py
│   └── run_workspace_demo.py
├── tests/
│   ├── test_payroll.py
│   ├── test_codex_adapter.py
│   ├── test_orchestrator.py
│   └── test_workspaces.py
├── reports/
└── docs/
    ├── codex-capabilities.md
    ├── orchestrator-contract.md
    └── workspace-isolation-contract.md
```

[AGENTS.md](AGENTS.md) задаёт постоянные правила, [workflow](workflows/software_development.md) — порядок работы, [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) — решения и прогресс. Папки workspace/, reports/ и logs/ используются по мере появления соответствующих артефактов. Все текстовые файлы сохраняются в UTF-8.

## Запуск команды

Нужны Codex с рабочей авторизацией пользователя, доступ к проекту и инструмент реального запуска субагентов. Используется существующая подписка; дополнительные платные API и ключи для v0.2 не подключаются. Проверенные возможности и ограничения записаны в [docs/codex-capabilities.md](docs/codex-capabilities.md).

В PowerShell из каталога проекта можно открыть обычную сессию:

```powershell
codex.cmd
```

Передай главному агенту задание, например:

```text
Прочитай AGENTS.md и workflows/software_development.md.
Задача demo-001: <требования и ожидаемый результат>.
Сначала прочитай agents/architect.md и передай его полный текст
реальному субагенту Architect вместе с заданием и контекстом.
После его плана следуй workflow; максимум два работающих субагента.
Перед каждым запуском прочитай и передай соответствующий файл роли.
Сообщай фактические запуски, проверки и ограничения.
```

Главный агент передаёт содержимое инструкции, требования, task_id, область записи и необходимые результаты предыдущих этапов через доступный инструмент запуска. Назначение названия «Architect» само по себе не доказывает применение инструкции: её текст должен быть передан исполнителю. Если субагенты недоступны, работа останавливается с явным сообщением, без имитации отдельных исполнителей.

В [agents/](agents/) находятся переносимые инструкции. Эти Markdown-файлы не регистрируют нативных агентов Codex. Проверка нативного механизма ведётся отдельно; неподтверждённые настройки не применяются, глобальная конфигурация не меняется.

## Как устроен процесс

Architect определяет интерфейсы и критерии приёмки. Затем Developer и QA могут работать параллельно с разными файлами; QA формирует проверки независимо по требованиям. После реальных проверок Reviewer оценивает результат без редактирования. Orchestrator принимает задачу только при выполнении критериев, успешных обязательных проверках и одобренном ревью.

Первичная реализация — цикл 0; допускается максимум три цикла исправлений (1–3). После неуспеха третьего результат incomplete. Завершение отдельного агента не означает приёмку всей задачи. Для препятствия окружения используется blocked с явным указанием непроведённых проверок.

[config.yaml](config.yaml) — предварительная декларация, а не настройки Codex. Движок v0.5 получает типизированный `TaskSpec` через Python API и пока не загружает YAML. Инструкция задаёт поведение, механизм запуска создаёт отдельного агента, а оркестратор управляет порядком работ. Ограничения в тексте не заменяют техническую изоляцию.

## Payroll Demo — v0.3

Учебный калькулятор находится в `workspace/payroll_demo/`, независимые тесты —
в `tests/test_payroll.py`. Точные типы, диапазоны, шаги входов и порядок округления
описаны в [контракте](docs/payroll-contract.md). Это условная арифметика, не модель
трудового или налогового законодательства.

Проверено на Python 3.14.7 и Pytest 9.2.0. Для нового окружения с установленным uv:

```powershell
uv venv .venv --python 3.14 --cache-dir .cache/uv
uv pip install --python .venv/Scripts/python.exe --cache-dir .cache/uv pytest==9.2.0
$pytestTemp = Join-Path '.cache' ('pytest-' + [guid]::NewGuid().ToString('N'))
.venv/Scripts/python.exe -m pytest -q -ra --basetemp $pytestTemp
```

Если подходящий Python отсутствует, uv может потребоваться скачать его.
Активация окружения и изменение политики PowerShell не требуются.
У самого калькулятора нет внешних зависимостей времени выполнения.

Пример из Python, запущенного из корня репозитория:

```python
from workspace.payroll_demo import PayrollInput, calculate_payroll

result = calculate_payroll(PayrollInput(160, 500, bonuses=5000, penalties=2000))
print(result.net_salary)  # 71950.00
```

`float` и `bool` на входе запрещены. Дробные значения передавай строкой либо
`Decimal`, например `hours="7.5"`. Все компоненты результата — `Decimal` с копейками.
Неподходящий тип вызывает `TypeError`, недопустимое значение — `ValueError`.

Результаты проверок сохраняются в [QA-отчёте](reports/v0.3-qa.md) и
[итоговом отчёте](reports/v0.3-report.md).

## Следующий этап

v0.6b — выбор и проверка технического backend изоляции. По решению пользователя
сначала выполняется v0.6a Git-only, без системных установок. Scopes и worktree
не являются техническим разграничением доступа.

## Адаптер Codex CLI — v0.4

Код: `src/orchestra/providers/codex.py`. Подробный
[контракт](docs/codex-adapter-contract.md) задаёт API, ограничения и критерии.
Адаптер запускает один процесс с фиксированными `read-only` и `approval=never`,
передаёт prompt через UTF-8 stdin и сохраняет stdout/stderr/последнее сообщение
в новый каталог. Это управление процессом; оно не является workflow-движком
и не подтверждает качество выполнения задачи моделью.

Для запуска из интерактивного Python в корне проекта:

```python
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path("src").resolve()))  # пакет пока не устанавливается через pip
from orchestra.providers import CodexAdapter

# Укажи полный путь к нативному codex.exe своей установки.
adapter = CodexAdapter((r"C:\path\to\codex.exe",))
root = Path.cwd()
artifacts = root / ".cache" / ("codex-live-" + uuid4().hex)
artifacts.mkdir(parents=True)
first = adapter.run(
    "Ответь только ORCHESTRA_OK. Не используй инструменты и не читай файлы.",
    cwd=root,
    artifact_dir=artifacts / "run",
    timeout_seconds=120,
)
print(first.status, first.returncode, first.final_message, first.errors)
if first.status == "success" and first.session_id:
    second = adapter.resume(
        first.session_id,
        "Ответь только RESUME_OK. Не используй инструменты и не читай файлы.",
        cwd=root,
        artifact_dir=artifacts / "resume",
        timeout_seconds=120,
    )
    print(second.status, second.returncode, second.final_message, second.errors)
```

Путь в примере — заполнитель. Путь обнаруженного локального `codex.exe` и
результат исследования CLI приведены в [документации возможностей](docs/codex-capabilities.md).
Допустим и доверенный launcher `(полный_путь_node.exe, полный_путь_codex.js)`.
Batch-файлы `.cmd/.bat` напрямую не поддерживаются.
Каждый artifact_dir должен быть новым; его родитель уже должен существовать.
Файлы содержат вывод задачи: сохраняй их локально и проверяй перед публикацией.

Статусы результата: `success`, `failed`, `timed_out`. Неподходящие аргументы API
вызывают исключение до запуска. Неизвестные JSONL-события сохраняются; повреждённый
JSON, ненулевой exit code или отсутствие итогового файла исключают `success`.
Сохранённые потоки читаются в память с лимитом 8 MiB на файл. Рост файлов на
диске пока не ограничен. После таймаута завершение дерева процессов выполняется
best-effort с ограниченным временем; ошибки очистки возвращаются в errors.

Автоматические тесты запускают настоящие дочерние процессы Python без модели и
без доступа к платным API. Полный набор, включая регрессию Payroll Demo:

```powershell
$pytestTemp = Join-Path '.cache' ('pytest-' + [guid]::NewGuid().ToString('N'))
.venv/Scripts/python.exe -m pytest -q -ra --basetemp $pytestTemp
```

Уникальный basetemp сохраняет временные файлы subprocess-тестов внутри проекта.
Не указывай существующий каталог с пользовательскими файлами: Pytest управляет
содержимым basetemp и может очищать его при повторном запуске.

В sandbox агента настоящий CLI останавливался на определении Codex home.
Разрешённый запуск вне sandbox с существующей авторизацией подтвердил настоящий
запрос к модели и resume с тем же ID. Отдельно было разрешено сохранение сессии
самим CLI в его пользовательском каталоге для этой проверки; это исключение из
workspace-only, а не новая постоянная привилегия агентов.
Адаптер не меняет HOME/CODEX_HOME, не читает auth-файлы и не подключает API-ключи.

Проверено 231 автоматическим тестом: 84 случая адаптера и 147 Payroll Demo.
Reviewer approved после одного цикла исправлений JSONL. В live-проверке оба вызова
успешны как протокол; строгая проверка содержимого вернула exit 1, поскольку
модель добавила точку к ожидаемому второму ответу. Это расхождение не скрыто и
не исправлялось изменением ожиданий: модель может нарушить формат запроса даже
при полностью исправном адаптере. Детали — в [отчёте v0.4](reports/v0.4-report.md).

## Детерминированный оркестратор — v0.5

Core расположен в `src/orchestra/orchestrator.py`, исполнители — в `runners.py`.
[Контракт v0.5](docs/orchestrator-contract.md) задаёт точные структуры и переходы.
`Orchestrator(agent_runner, check_runner).run(task, run_dir=...)` принимает
`TaskSpec`: описание, критерии, области записи, каталог инструкций и доверенные
команды проверок. YAML автоматически не загружается.

Последовательность фиксирована: Architect → Developer и QA одновременно →
команды проверок → Reviewer → приёмка. Python ограничивает параллельность двумя
исполнителями и фиксирует цикл 0 для первой реализации. При дефектах Developer
получает один пакет замечаний; после исправления заново выполняются все команды
и ревью. После неуспеха цикла 3 — `incomplete`, четвёртого исправления нет.
Если проверка невозможна или нарушен протокол исполнителя — `blocked`.

`accepted` требует нулевых кодов всех текущих проверок, положительного ревью и
всех согласованных критериев. Утверждение агента «тесты прошли» не является
результатом запуска команды. Критерии и scopes нельзя расширить ответом модели.
Сами команды проверок приходят от доверенного вызывающего кода.

Исполнители передаются в конструктор: core решает **когда** выполнить этап,
runner — **как**. Это позволяет проверять управление без случайных ответов LLM.
Произвольный Python callback должен сам ограничивать время выполнения:
движок не обещает принудительно завершить зависший поток. `SubprocessCheckRunner`
реально запускает команды без shell и ограничивает ожидание процесса.

Демонстрация без сети и модели, из корня проекта в PowerShell:

```powershell
$repoRoot = (Get-Location).Path
New-Item -ItemType Directory -Force .cache | Out-Null
$demoRun = Join-Path $repoRoot ('.cache/workflow-' + [guid]::NewGuid().ToString('N'))
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $repoRoot 'src'
    .venv/Scripts/python.exe examples/run_workflow_demo.py --workspace $repoRoot --run-dir $demoRun
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
```

Пример использует явно названный `ScriptedAgentRunner` и настоящую Python-команду
проверки. Это демонстрация workflow, **не работа четырёх AI-агентов**.
Настоящие субагенты использовались для разработки самого проекта.

В новом каталоге запуска сохраняются `journal.jsonl`, `state.json`, снимки
инструкций, запросы, отчёты и результаты проверок. Snapshot обновляется атомарной
заменой файла; транзакция между журналом и snapshot и recovery после сбоя пока
не реализованы. Старый каталог не переиспользуется и не очищается.

`CodexAgentRunner` связывает core с адаптером v0.4 и разбирает строгий JSON-отчёт.
Он отклоняет непустые области записи до обращения к CLI, поскольку адаптер
остаётся read-only. Полноценный live software-writing workflow этим мостом
**не поддерживается**. Scopes и инструкции не являются технической изоляцией;
исполнители — доверенная часть программы. Журнал хранит факты, а не доказывает
математически корректность субъективной оценки Reviewer.

Результаты реализации и проверок — в [отчёте v0.5](reports/v0.5-report.md).
Заключительный набор: **370 passed, 1 skipped**. Symlink-сценарий пропущен из-за
прав Windows, не засчитывается как успешный. Реальная scripted demo завершилась
accepted/cycle0; её [снимок состояния](reports/v0.5-demo-state.json) и
[журнал](reports/v0.5-demo-journal.jsonl) сохранены для изучения.

## Git-подэтап — v0.6a

`src/orchestra/workspaces.py` содержит `GitWorkspaceManager`. Он создаёт отдельные
detached worktree от одного закреплённого коммита и экспортирует проверяемые
кандидаты. [Контракт](docs/workspace-isolation-contract.md) задаёт ограничения
формата и доверия. Применения изменений к основному checkout, merge, force,
reset/clean и автоматического удаления в API нет.

У репозитория теперь есть локальный baseline v0.5: `749e8c8` (36 рассмотренных
файлов). Его создание не означает отправку на GitHub. Библиотека сама никогда
не создаёт commit. Dirty/untracked файлы source не переносятся в worktree:
исходная точка — сохранённый commit, а не текущее незакоммиченное содержимое.

`GitWorkspaceManager(repo, allowed_root).prepare(new_path)` возвращает
`prepared` либо `blocked`. Внутри repo allowed_root должен быть Git-ignored,
например `.cache`. Worktree всегда создаётся в новом каталоге и detached HEAD;
последующие вызовы того же manager используют первоначальный commit, даже если
source HEAD сдвинется.

`manager.export(workspace, scopes, export_dir=new_path)` сравнивает baseline
с конечными файлами и отдельно проверяет index. В область проверки попадают
staged, unstaged, ignored/untracked, удаления и обе стороны переименования.
Успешный результат `exported` сохраняет `manifest.json` и raw bytes под числовыми
именами в files/. SHA256 и размер позволяют проверить каждый файл. Это данные
для просмотра, не применение patch и не одобрение кода.

Минимальный формат поддерживает regular files; ссылки, reparse points, hardlinks,
submodules, изменение file mode и секретоподобные имена блокируются. Лимиты:
8 MiB на файл/вывод Git и 64 MiB суммарного содержимого кандидата. Ошибка Git/IO,
превышение лимита или выход за scopes не объявляются успешным экспортом.
Repo/config/Git binary и производитель изменений должны быть доверенными;
producer необходимо остановить перед export. Race с заменой файлов не защищён.

Настоящая Git-demo без сети и AI создаёт **disposable** repo внутри .cache,
два worktree и два пакета кандидатов; root-репозиторий она не commit-ит:

```powershell
$repoRoot = (Get-Location).Path
New-Item -ItemType Directory -Force .cache | Out-Null
$gitDemo = Join-Path $repoRoot ('.cache/git-demo-' + [guid]::NewGuid().ToString('N'))
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $repoRoot 'src'
    .venv/Scripts/python.exe examples/run_workspace_demo.py --run-dir $gitDemo
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
```

Демонстрационные worktree и пакеты остаются для осмотра. Модуль не удаляет их
автоматически. Служебная регистрация worktree записывается в общий gitdir;
исходная ветка, index и пользовательские файлы при операциях менеджера сохраняются.

Worktree разделяет наборы изменений, но не права процесса: Git описывает общую
метаинформацию linked worktrees в [официальной документации](https://git-scm.com/docs/git-worktree).
Проверка scope после работы не предотвращает доступ к чужим файлам. Поэтому
v0.6a не включает запуск недоверенных producers, OS sandbox или автоматическое
слияние кандидатов в workflow v0.5. CodexAgentRunner остаётся read-only.
Docker/WSL не устанавливались, системные настройки не менялись.

Результаты и текущая граница v0.6a/v0.6b — в [отчёте v0.6](reports/v0.6-report.md).
Полный набор: **460 passed, 3 skipped**; пропуски относятся к symlink без прав
Windows. Сохранены [manifest настоящего кандидата](reports/v0.6-candidate/manifest.json)
и [свидетельство проверки на текущем проекте](reports/v0.6-root-probe.json).
В .gitattributes raw `*.bin` помечены `-text -diff -merge`: Git не должен менять
CRLF-байты, размер и SHA256 или выполнять текстовое слияние этих данных.

# Детерминированный оркестратор — контракт v0.5

task_id разработки: `taskorchestra-v0.5`. Контракт до кода, 2026-12-07.

## Граница этапа

Один синхронный программный workflow, stdlib: Architect → Developer и QA параллельно → настоящие команды проверок → Reviewer → детерминированная приёмка. Состояния, лимиты и приёмку определяет Python, а не свободный текст модели. Нет Web/БД/general DAG, автоматического recovery, собственного sandbox или чтения config.yaml. Это законченный исполняемый core с внедряемыми исполнителями, не обещание автономной live-разработки через текущий read-only CodexAdapter.

Исполнитель — доверенный callable. Он может быть настоящим AI-провайдером или явно обозначенным тестовым/демонстрационным сценарием. Scripted/fake runner не называется реальным AI-агентом. Инструкции и scope не являются технической изоляцией; исполнитель обязан соблюдать их, реальное разграничение прав относится к v0.6.

## Файлы и API

Developer: `src/orchestra/orchestrator.py`, `src/orchestra/runners.py`, `examples/run_workflow_demo.py`. Существующий CodexAdapter не менять; root `__init__.py` можно дополнить экспортами, но обычный импорт из модулей достаточен. QA: только `tests/test_orchestrator.py` (свои временные helpers внутри tmp_path). Документы и отчёты — главный агент.

Все следующие структуры — frozen dataclass; вложенная глубокая неизменность dict не обещается. Имена являются точным контрактом:

```python
CheckSpec(check_id: str, argv: tuple[str, ...], timeout_seconds: float = 30.0)
TaskSpec(task_id: str, description: str, workspace: Path, instructions_dir: Path,
         developer_paths: tuple[str, ...], qa_paths: tuple[str, ...],
         criteria: tuple[str, ...], checks: tuple[CheckSpec, ...])
AgentRequest(task_id: str, role: str, cycle: int, description: str,
             instructions: str, workspace: Path, write_paths: tuple[str, ...],
             artifact_dir: Path, context: dict[str, object])
AgentReport(task_id: str, role: str, status: str, summary: str,
            artifacts: tuple[str, ...], checks: tuple[str, ...],
            issues: tuple[str, ...], next_step: str, payload: dict[str, object])
CheckRequest(spec: CheckSpec, workspace: Path, artifact_dir: Path)
CheckResult(check_id: str, status: str, returncode: int | None,
            stdout: str, stderr: str, errors: tuple[str, ...])
WorkflowResult(task_id: str, status: str, cycle: int, run_dir: Path,
               reports: tuple[AgentReport, ...], checks: tuple[CheckResult, ...],
               issues: tuple[str, ...])

Orchestrator(agent_runner, check_runner)
orchestrator.run(task: TaskSpec, *, run_dir: Path) -> WorkflowResult
```

`agent_runner(request: AgentRequest) -> AgentReport` должен быть thread-safe для двух независимых запросов. `check_runner(request: CheckRequest) -> CheckResult` вызывается последовательно. Функции/объекты с __call__ достаточны, отдельная иерархия provider не нужна. Исполнители гарантируют собственное ограниченное время выполнения; core не обещает убивать зависшие Python callbacks. Thread future timeout не является принудительным завершением потока. Настоящий CodexAdapter уже ограничивает subprocess timeout.

Роли: `architect`, `developer`, `qa_engineer`, `reviewer`; status отчёта только `completed`/`blocked`. Состояние задачи не выводится из report.status.

Поля dataclass без `=` обязательны; скрытых defaults нет. Для JSON AgentReport tuple сериализуются как arrays. В context используются следующие точные ключи: Architect — `criteria`, `developer_paths`, `qa_paths`, `checks`; Developer/QA в cycle0 — `architecture`; Reviewer — `architecture`, `developer`, `qa_engineer`, `checks`; Developer в fix — `architecture`, `feedback`, `checks`. architecture/developer/qa_engineer — сериализованные полные AgentReport, checks — массив сериализованных текущих CheckResult (у Architect — CheckSpec). feedback содержит `check_failures` (check_id nonzero проверок), `review_issues` (строки), `verdict`, `missing_criteria` (строки). Список критериев доступен в architecture.payload.criteria. Пустые кортежи кодируются `[]`, а не отсутствующими полями.

## Структурированный результат роли

Общие поля AgentReport соответствуют AGENTS.md. Поле checks — только информационные утверждения роли, **никогда не источник фактической приёмки**. Дополнительный payload фиксирован:

- Architect: `{"plan": str, "developer_paths": [str], "qa_paths": [str], "criteria": [str]}`. plan непустой. Пути и criteria должны точно совпадать с согласованным TaskSpec (порядок несущественен). Архитектор не может сам расширить полномочия; изменение плана требует нового согласованного TaskSpec.
- Developer и QA: `{}`. Общие summary/artifacts/issues описывают работу, но сами не доказывают качество.
- Reviewer: `{"verdict": "approved" | "changes_requested", "accepted_criteria": [str]}`. Успех требует ровно всех criteria, без неизвестных и повторов, approved и пустых issues. changes_requested или неполный accepted_criteria — пакет дефектов. approved с issues также не проходит приёмку.

Для blocked-отчёта payload может быть `{}` у любой роли; issues должны содержать причину. completed-отчёт с неверным payload, task_id/role или типами трактуется как нарушение протокола → blocked. Общие поля обязательны, строки/списки проверяются, bool не принимается вместо чисел в числовых структурах. Для completed issues у Developer/QA/Architect также не должны быть непустыми: незавершённость работы нельзя замаскировать формальным completed; такой результат блокирует переход до уточнения.

`parse_agent_report(text: str) -> AgentReport` в orchestrator.py: ровно один строгий JSON object, без Markdown fences, без NaN/Infinity и дублирующихся ключей, с полями `task_id, role, status, summary, artifacts, checks, issues, next_step, payload`; лишние верхнеуровневые поля отклоняются. JSON arrays преобразуются в tuple; payload остаётся dict. Ошибка → ValueError. Это протокол Orchestra, не предположение о схеме Codex JSONL. Типизированный результат callback валидируется так же, включая role-specific payload.

## Валидация до запуска

- task_id/description и criteria — непустые str без NUL; criteria непустые, уникальные. task_id используется только как метаданные, не как часть пути.
- workspace — существующая директория. instructions_dir — существующая директория внутри workspace; прочитать все четыре role.md как непустой строгий UTF-8 до первого вызова. Передавать **полный текст**, не путь/пересказ. Снимки инструкций сохранить в run_dir/instructions/.
- write_paths — относительные пути внутри workspace, без `..`, абсолютных/drive/UNC путей, пустых компонент, `.` и NUL. Для переносимости запрещены backslash и `:`; разделитель `/`. Пустые кортежи разрешены для read-only задач. Дубликаты запрещены.
- Разрешить пути через resolve и проверить принадлежность workspace, включая существующие symlink/junction. Запретить scopes, пересекающиеся с `.git`, `.codex`, `.agents`, `.aws`, instructions_dir и run_dir. Каждый scope обозначает файл или дерево. Если пути равны либо один — предок другого, они пересекаются: сравнивать компоненты разрешённых путей с нормализацией регистра ОС. `src/a` и `src/ab` не пересекаются. Проверить Developer против QA; проверить также дубликаты/вложенные scopes внутри роли. Запись после проверки не защищена от symlink race — это явно не security boundary.
- checks — непустой tuple, уникальные непустые check_id; argv — непустой tuple непустых str без NUL; первый элемент не .cmd/.bat независимо от регистра. Это доверенные команды оператора, не команды из ответа агента; не извлекать executable из narrative/payload.
- Timeout каждой проверки — конечный положительный int/float, кроме bool.
- run_dir — новый путь внутри workspace с существующим parent. Не использовать существующий каталог даже пустой. Путь не пересекается с областями записи, защищёнными `.git`, `.codex`, `.agents`, `.aws` и instructions_dir: запрещены равенство, расположение внутри них и роль их предка, даже при пустых scopes. Каталог создаётся эксклюзивно, не очищается/не переиспользуется.
- Неверные типы → TypeError, значения/скоупы/отсутствующие инструкции → ValueError; существующий run_dir → FileExistsError. До окончания preflight исполнители не вызываются.

При отсутствии обязательных checks вместо ValueError вернуть терминальный blocked с причиной и журналом в новом run_dir; не запускать агентов. Это нормальная неполнота задания, не успешная приёмка.

## Workflow и счётчик

Состояния: `created`, `architect`, `implementation`, `checks`, `review`, `fix`, терминальные `accepted`, `incomplete`, `blocked`. cycle начинается с 0.

1. Architect вызывается первым с write_paths=(). Его context содержит criteria, согласованные developer_paths/qa_paths и checks (check_id/argv/timeout). Невалидный/blocked отчёт либо исключение исполнителя → blocked. Дальше не переходить.
2. Отдать Developer и QA полные собственные инструкции, согласованные scopes и одинаковый архитектурный контракт. Использовать ThreadPoolExecutor(max_workers=2). QA не получает отчёт Developer во время независимой подготовки. Не принимать результат стадии, пока оба вызова не завершились. При отказе одного всё равно собрать факты второго, но не запускать следующие стадии.
3. Запустить все обязательные checks последовательно. `CheckResult.status` только `completed`, `blocked`, `timed_out`; completed означает реальный запуск/завершение, returncode — int (не bool). returncode=0 и пустые errors — успешная проверка; nonzero — дефект продукта. timed_out/blocked, исключение runner, неверный check_id/тип, completed с returncode=None или errors — невозможность надёжной проверки → blocked. Факты сохранять для каждой реально вызванной проверки. Отсутствие результата не считать PASS.
4. Если все команды реально завершились (даже с nonzero), вызвать Reviewer с write_paths=(), архитектурой, обоими отчётами и **текущими** результатами checks. Агент получает факты провалов, а не только утверждение passed.
5. accepted только при нулевых кодах всех текущих checks, approved, ровно всех accepted_criteria и отсутствии issues. Мнение Reviewer не отменяет nonzero, а нулевые tests не отменяют отказ Reviewer. Проверка criteria формальна: система связывает объективные команды с независимым утверждением Reviewer, но не превращает субъективную оценку LLM в математическое доказательство.
6. Иначе объединить nonzero checks, issues Reviewer, verdict/непринятые criteria в один пакет. Если cycle==3 → incomplete, не вызывать Developer четвёртый раз. Иначе увеличить cycle перед возвратом Developer, состояние fix; передать пакет, исходную архитектуру и последние проверки. Developer получает прежние scopes, QA-тесты не переписывает.
7. В исправлениях вызывается только Developer, затем **все** checks и Reviewer заново. Исходный QA-отчёт сохраняется. Обоснованная ошибка теста требует отдельного вмешательства/задания QA, не автоматической правки Developer. Предыдущий успешный review/check не заменяет проверку изменённого результата.

blocked роли, provider exception/timeout и непроведённая проверка — blocked с фактической причиной, без нового цикла дефектов. Если это произошло в cycle=2, результат остаётся cycle=2. Счётчик не сбрасывается перезапуском callback. Фиксированная схема workflow не поддерживает произвольное возвращение к Architect/QA.

## Журнал и сохранение фактов

run_dir содержит `journal.jsonl`, `state.json`, `instructions/`, `requests/`, `reports/`, `agents/`, `checks/`. Имена вызовов формируются только из известной role и cycle; ID из пользовательских данных не используется в имени файла. JSON/JSONL записываются UTF-8, ensure_ascii=False, allow_nan=False. Requests включают инструкции и структурированный context; reports — точные принятые данные исполнителей. Следить за отсутствием секретов в демонстрационной задаче.

Единственный писатель состояния — главный поток. Journal — append-only с последовательным seq (с 1), timestamp UTC ISO, state, cycle, event и data. События: transition, agent_started, agent_result, check_started, check_result, error. Начало callback фиксируется перед submit/call; agent_result означает момент обработки результата, а не заявленный точный момент завершения worker. Результаты параллельной пары обрабатывать в порядке Developer → QA для воспроизводимой схемы; не выдумывать фактический порядок завершения.

state.json — атомарная замена через временный файл в run_dir и os.replace после каждого события. Содержит task_id, state, cycle, last_seq, reports/checks накопленной истории, issues; terminal state совпадает с WorkflowResult. До замены сначала append/flush journal; fsync и транзакция между двумя файлами не обещаются. При штатном возврате последнее событие и snapshot согласованы. Сбой записи persistence — OSError наружу, accepted не возвращается; не обещать сохранение финального blocked на недоступном диске.

Запуск в старом run_dir запрещён. Автоматического resume/recovery нет; state — доказательства и диагностика, не checkpoint для перезапуска. В возвращаемом WorkflowResult.checks хранится вся история, а приёмка использует только набор последнего цикла. Сведения о тестовом fake callback не записываются как запуск настоящего AI-процесса.

## Конкретные исполнители и демонстрация

`SubprocessCheckRunner.__call__(request)` в runners.py реально запускает доверенный argv shell=False, cwd=workspace, stdin=DEVNULL; собственный новый artifact_dir. stdout/stderr перенаправляются в raw файлы, затем читаются ограниченно (8 MiB на поток, UTF-8 с errors=replace). Ошибки файлов/запуска/превышение лимита возвращают blocked + errors; timeout → timed_out. При timeout переиспользовать `_stop_process` из существующего providers.codex как внутренний временный helper: без копии сложной tree-cleanup логики и без изменения адаптера. Запускать Popen в новой POSIX session как в адаптере. Нулевой код при наличии errors не считается пройденной проверкой. Не поддерживается shell interpolation; дисковый рост файлов не ограничен, как и в v0.4.

`CodexAgentRunner(adapter: CodexAdapter, timeout_seconds: float = 120.0)` — небольшой мост в runners.py. Если request.write_paths непуст, вернуть blocked с объяснением read-only **до вызова CLI**. Иначе сформировать prompt из полного role instructions, полей запроса/context и явной JSON-схемы отчёта; вызвать adapter.run с workspace и новым artifact_dir. Только result.status=success допускает parse_agent_report(final_message); ошибку парсинга/CLI вернуть как blocked с фактами. shell/конфигурацию/права не расширять. Отдельная CLI-сессия каждого вызова достаточна, resume workflow здесь не нужен.

`examples/run_workflow_demo.py` запускается `python examples/run_workflow_demo.py --workspace ABS_REPO --run-dir ABS_NEW_DIR` из repo с PYTHONPATH=src. Использует явно названный ScriptedAgentRunner (в примере), четыре роли, read-only scopes=(), согласованные criteria и настоящую проверку `[sys.executable, "-c", "print('ORCHESTRA_CHECK_OK')"]` через SubprocessCheckRunner. Это исполняемая демонстрация управления состояниями и subprocess, **не генерация кода AI-командой**. Нужные role instructions читаются из workspace/agents. Exit 0 только при accepted, иначе 1; stdout содержит status/cycle/run_dir. Без сети, модели и платных API.

Полноценный live software-writing workflow этим мостом не поддерживается: при ненулевых scopes результат blocked честен. Возможность переключения sandbox не добавляется. Внедряемый callback допускает другого заранее разрешённого исполнителя в будущем; это не автоматическое предоставление ему доступа.

## Обязательные независимые проверки

1. Сценарий accepted в cycle0: реальная синхронизация callbacks доказывает overlap Developer/QA; Architect завершён раньше обоих, checks позже обоих, Reviewer позже checks; максимум активных callbacks 2.
2. QA получает полный текст своей инструкции и архитектуру, но не реализацию Developer; role scopes точны; Architect/Reviewer пустые scopes.
3. Сценарии исправлений до успеха в cycles1/3; постоянный провал даёт incomplete в3. Developer всего 4 вызова (0,1,2,3), Architect/QA по1, Reviewer/checks по4. Ни cycle4, ни повторного старта из старого каталога нет.
4. Проверки nonzero + Reviewer approved не проходят; нулевые checks + changes_requested тоже; неполные criteria не проходят; сообщения агента «tests passed» не подменяют check_runner.
5. Провайдер exception/blocked, нарушение структуры JSON/role/task_id, timeout checks, невозможность команды, отсутствие checks → blocked с фактами и без неверного увеличения cycle.
6. Paths: overlap равных/предок/потомок, `src/a` против `src/ab`, абсолютные/UNC/drive/.., symlink escape (если ОС позволяет); protected paths и run_dir; отсутствие/пустота/неверный UTF-8 instructions; запуск callbacks при preflight ошибке исключён.
7. Структурированный JSON: fences, NaN, duplicate keys, неверные типы/поля/payload; completed не равен accepted; итоговое состояние, накопленные проверки и seq journal согласованы после success/incomplete/blocked; полный UTF-8 snapshot инструкций.
8. SubprocessCheckRunner запускает реальный Python child с stdout/stderr/exit nonzero и отдельный timeout; не shell-команду. Ошибка запуска — blocked. Существующий каталог не перезаписывается. Основной процесс timeout ограничен существующим helper; ошибки tree cleanup сохраняются, новая production-гарантия изоляции не заявляется.
9. Codex bridge fake adapter: полный prompt, строгий parse, ошибка CLI/JSON → blocked, ненулевые scopes не вызывают adapter. Fake adapter явно тестовый, не live свидетельство.
10. Настоящий запуск demo, все прежние тесты (Payroll/Codex), независимый Reviewer approved, сохранённые команды/codes/counts. Все tmp_path/--basetemp внутри workspace. Отдельные live запросы модели не обязательны для локальной приёмки core и не имитируются.

## Объяснение архитектуры

Dependency injection здесь означает простую передачу исполнителя в конструктор: core решает **когда**, runner решает **как** выполнить работу. Благодаря этому порядок, лимиты и статусы проверяются без случайных ответов модели. Строгий структурированный отчёт задаёт границу между вероятностным ответом LLM и детерминированным переходом. Журнал сохраняет наблюдаемые факты; он не заменяет тестирование, техническую изоляцию и транзакционное хранилище будущих этапов.

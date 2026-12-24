# Техническое руководство по агентам — отчёт

task_id: taskorchestra-agents-tech-guide. Дата: 2026-12-23.
Итоговый статус: **accepted**. Критерии документа выполнены, обязательные
документные проверки успешны, финальный Reviewer approved, issues пусты.

## Запрос и область

Пользователь запросил техничку о создании агентов и их взаимодействии с правилами
корневого каталога Orchestra. Создаётся docs/agents-technical-guide.md, root
обновляет навигацию README, контекст и этот отчёт. Правила AGENTS/ролей, исходный
код, config.yaml, permissions и existing dirty работа сохраняются.

## Реальная команда

- /root/docs_architect — план и критерии до текста; .cache/agents-tech-plan.md.
- /root/docs_developer — только docs/agents-technical-guide.md.
- /root/docs_qa — независимый checklist/проверки; .cache/agents-tech-qa.md.
- /root/docs_reviewer — независимое ревью, без редактирования проверяемых файлов.

Максимум два работающих субагента; Developer/QA получили непересекающиеся scopes.
Первичная реализация cycle 0. Для Markdown не добавляются продуктовые unit tests.
Проверки содержания/ссылок/форматов фиксируются отдельно от исторических pytest.

## Источники и границы

Прочитаны AGENTS.md, четыре agents/*.md, workflow, config.yaml, core/runners,
README и Pilot 001 report. Использован навык openai-docs. Root проверил официальные
[AGENTS instructions](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
и [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents).
Внешние сведения не подменяют факты текущего runtime и кода проекта.

Факты и границы переданы автору/QA через .cache/agents-tech-sources.md:
Markdown не native registration, config.yaml не исполняется core, отдельный
контекст не отдельный worktree/sandbox. Реальные внешние роли, Python callbacks
и approval lifecycle объясняются раздельно. Новые конфиги/модели не настраиваются.

## Первичная проверка и цикл 1

Developer создал guide, 338 строк; PowerShell UTF-8/JSON/link checks exit 0.
Системный python.exe оказался недоступен, попытка exit 1; это не ошибка документа.
Проверки root/QA используют существующий .venv/Scripts/python.exe.

QA cycle 0: пять автоматических assertion-групп — UTF8, 22 local links,
JSON syntax/обязательные поля, Markdown/Mermaid structure, полный актуальный текст
Developer. Первый запуск exit 1 на сравнении CRLF/LF; нормализация проверочной
процедуры дала exit 0, guide ради этого не менялся. Ручная сверка выполнена отдельно.
Это документные проверки, не pytest. Mermaid renderer не запускался.
YAML parse не запускался: config.yaml неизменён, Markdown не добавляет YAML,
PyYAML отсутствует; установка новой зависимости вне scope, PASS не заявлялся.

Root обнаружил, что учебный human JSON не становится машинным AgentReport
после простого добавления payload. Реальный parse_agent_report подтвердил
`invalid agent report: checks must be str` (expected mismatch, probe exit 0).
Reviewer независимо подтвердил medium замечание по checks/payload и low по
неверной ссылке Approval layer на контракт v0.5. Verdict changes_requested.
Единый пакет передан Developer как **цикл исправлений 1**.

Предыдущая JSON-проверка покрывала синтаксис/поля, но не wire compatibility;
QA повторно проверит машинный пример реальным parser. Уточнения Mermaid и
generated .cache согласованы без изменения правил проекта или runtime.

## Итоговые изменения и проверки

Создано [техническое руководство](../docs/agents-technical-guide.md).
README дополнен ссылкой на него, PROJECT_CONTEXT — фактическим прогрессом,
создан этот отчёт. Нового product/runtime кода и тестовых файлов нет;
AGENTS, четыре роли, workflow и config.yaml не менялись. Существующая dirty
работа Pilot 001 сохранена, коммит/push не выполнялись.

Developer исправил единый пакет в **цикле 1**: строгий машинный JSON с checks
строками и payload, разграничение человеческого отчёта, точные approval links.
Дополнительно уточнены Reviewer checked-files и генерируемая .cache.
QA повторил пять групп — exit 0: strict UTF8/nonempty, 23 локальные ссылки,
реальный parse_agent_report (один пример), Markdown/Mermaid structure,
полный актуальный текст Developer. Пробел первой JSON-проверки зафиксирован,
ожидания не ослаблялись. Root отдельно подтвердил parser+23 links — exit 0.

Финальное независимое Reviewer: approved, обязательных замечаний нет.
Reviewer перечитал исправления и свидетельства; собственные автоматические
проверки повторно не заявлял, проверяемые файлы не редактировал.

Исправлений: **1 цикл** после initial 0. Продуктовые pytest не запускались
и не требуются для Markdown-only scope. Mermaid проверен структурно/вручную,
графический renderer не запускался. Config.yaml не менялся, YAML parse
неприменим этому изменению и не заявляется PASS; PyYAML не устанавливался.
Нерешённых обязательных проблем документа нет. Ограничения реального продукта
(read-only bridge, отсутствие доказанной OS isolation) описаны без изменения.

Финальная проверка root: exit 0, FINAL_GUIDE_DOCS_VALID — четыре непустых
UTF-8 документа, 49 локальных ссылок в итоговом комплекте, core JSON принят.
SHA256 ранее применённого pilot CLI не изменился. `git diff --check`: exit 0,
только существующие предупреждения LF/CRLF, без whitespace errors.

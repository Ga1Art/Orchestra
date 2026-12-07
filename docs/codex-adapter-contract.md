# Codex CLI adapter — контракт v0.4

Контракт до реализации, 2026-12-06. Цель: один управляемый subprocess Codex CLI, его фактический результат и явное возобновление сессии. Не реализуются workflow, автоматические повторные попытки, нативные роли, авторизация, учёт расходов и изменение глобальных настроек. Только stdlib в рабочем модуле.

## Подтверждённый интерфейс CLI

Локальная справка CLI 0.174.0 подтверждает `exec`, stdin `-`, `--json`, `--output-last-message`, `--color never`, `--sandbox read-only`, `exec resume SESSION_ID`, глобальный `-a never`. Справка resume не перечисляет sandbox/color: не переносить туда параметры exec вслепую. Проверка справки не доказывает авторизованный запрос модели или полную схему событий.

Общий argv после доверенного executable prefix:

```text
-a never -s read-only exec -C ABS_CWD --json --color never --output-last-message ABS_FINAL_PATH -
-a never -s read-only exec -C ABS_CWD --json --color never --output-last-message ABS_FINAL_PATH resume SESSION_ID -
```

`cwd` передаётся параметром Popen и явным `-C ABS_CWD` до resume, а не shell-командой. Согласно проверенной главным агентом [официальной документации non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode), resume наследует сохранённый cwd и sandbox, поэтому явные overrides должны находиться до resume. Модель/профиль/флаги возможностей не переопределяются. Адаптер не отключает правила или sandbox. Read-only ограничивает команды агента, но не запрещает самому CLI сохранять историю и заданный final-message файл. Это не полноценная изоляция от всех настроек/интеграций пользователя.

## Публичный Python API

Модуль `src/orchestra/providers/codex.py`. Экспорт через `src/orchestra/providers/__init__.py`; `src/orchestra/__init__.py` может быть пустым.

```python
CodexAdapter(executable: tuple[str, ...])
adapter.run(prompt: str, *, cwd: Path, artifact_dir: Path,
            timeout_seconds: float = 120.0) -> CodexResult
adapter.resume(session_id: str, prompt: str, *, cwd: Path, artifact_dir: Path,
               timeout_seconds: float = 120.0) -> CodexResult
```

`CodexResult` — frozen dataclass, поля:

- `status: Literal["success", "failed", "timed_out"]`;
- `returncode: int | None`: реальный exit code дочернего процесса; None, если процесс не запущен или его завершение не удалось подтвердить;
- `stdout: str`, `stderr: str`: декодированные захваченные потоки;
- `events: tuple[dict[str, object], ...]`: JSON-объекты stdout в исходном порядке, включая неизвестные типы;
- `final_message: str | None`: только содержимое файла output-last-message, без strip/подмены текстом событий;
- `session_id: str | None`: обнаруженный идентификатор или явный resume ID;
- `errors: tuple[str, ...]`: диагностические сообщения адаптера/CLI, стабильность текста не обещается;
- `elapsed_seconds: float`: неотрицательное время по monotonic от подготовки запуска до завершения обработки результата.

Frozen запрещает переназначение полей; глубокая неизменность вложенных event dict не обещается. Отдельная базовая Provider abstraction сейчас не нужна: второй провайдер ещё не реализуется.

## Валидация и доверенный launcher

- executable — непустой tuple непустых str без NUL. Это **доверенная настройка вызывающего кода**, а не пользовательский prompt. Первый элемент разрешается через shutil.which либо как существующий файл; сохранить абсолютный разрешённый путь. Невозможность разрешить executable до запуска — ValueError.
- Запрещены .cmd/.bat независимо от регистра в первом элементе executable. Не запускать через cmd.exe/PowerShell и не собирать shell-строку. На Windows даже shell=False недостаточен для безопасного произвольного batch-файла.
- Поддерживаемые примеры: `(absolute_native_codex_exe,)`, `(absolute_node_exe, absolute_installed_codex_js)`, `(sys.executable, fake_child_script)`. Не извлекать произвольную команду из содержимого .cmd. Родитель обнаружил companion native codex.exe в установленном npm-пакете: путь зависит от установки, не hardcode в библиотеке. Автопоиск npm-пакета в v0.4 не нужен.
- prompt — непустой после strip str без NUL; передаётся целиком как UTF-8 bytes в stdin и закрывается EOF. Содержимое prompt не попадает в argv. Shell-метасимволы остаются данными. Файл prompt не сохраняется автоматически.
- session_id — непустой str без whitespace, NUL и начального `-`; это явный ID/имя, не `--last`. Адаптер не ищет последнюю сессию и не перечисляет историю.
- cwd — существующая директория, разрешённая в абсолютный путь до Popen. artifact_dir — новый путь с существующей родительской директорией. Создать его эксклюзивно (exist_ok=False); существующий путь, даже пустой каталог, отклоняется. Ничего не удалять/перезаписывать. Проверить аргументы до создания каталога и subprocess.
- timeout_seconds — положительное конечное int/float, кроме bool. Ошибочные типы — TypeError, неверные значения/пути — ValueError; существующий artifact_dir — FileExistsError. Эти ошибки использования API выбрасываются, subprocess не запускается. Операционные ошибки после начала выполнения возвращаются как failed + errors.

## Файлы, память, encoding и subprocess

В artifact_dir зарезервированы `stdout.jsonl`, `stderr.log`, `final-message.txt`. Первые два создаёт адаптер, третий — CLI через абсолютный --output-last-message. Отсутствие старого каталога исключает чтение результата прежнего запуска.

Popen вызывается списком argv, shell=False, stdin=PIPE, stdout/stderr перенаправлены непосредственно в бинарные файлы. Сохранить исходные байты потоков; не делать PIPE + неограниченный communicate output. В communicate передавать UTF-8 prompt bytes и реальный timeout. Environment наследуется: адаптер сам не ищет, не читает и не выводит файлы токенов; не меняет HOME/CODEX_HOME и конфигурацию.

После остановки процесса из каждого из трёх файлов читать максимум 8 MiB + один байт для обнаружения превышения. Сохранить в результате не более 8 MiB каждого потока; превышение любого файла — errors и failed (либо timed_out при таймауте). Это ограничивает память адаптера; размер файлов на диске в процессе выполнения пока не ограничен и явно указывается как ограничение v0.4.

stdout/stderr декодировать UTF-8; при неверных байтах сохранить декодированный текст с replacement characters и добавить ошибку. final-message читать строго UTF-8, при ошибке final_message=None и ошибка. Сохранять переводы строк и пробелы, не использовать системную кодировку Windows. Raw-файлы при некорректном выводе остаются точными байтами и поэтому не обещаются корректными UTF-8. Создаваемая адаптером документация — UTF-8.

## Реальный timeout и завершение

По истечении timeout статус всегда timed_out; сохранить доступные выходы и добавить причину. Нельзя бесконечно повторять communicate/wait.

На Windows завершать именно дерево запущенного PID: системный taskkill.exe `/PID <pid> /T /F`, argv list, shell=False, timeout не более 5 секунд. Никаких фильтров по имени процесса. При неуспехе — best-effort process.kill() и wait(timeout=5); отразить неудачу cleanup в errors. Не обещать успешное уничтожение дерева, если ОС вернула ошибку. На POSIX запускать в новой сессии и завершать её process group через SIGKILL с bounded wait. Закрывать собственные handles.

Timeout относится к subprocess; на обработку cleanup допустимо дополнительно до 10 секунд плюс короткое чтение ограниченных файлов. Тест должен измерять фактическое время, а не подменять ожидание мок-ответом. Прямое перенаправление stdout/stderr в файлы позволяет не ждать EOF от унаследованных pipe-дескрипторов потомков.

## JSONL и итоговый статус

- Разбирать каждую непустую строку stdout как JSON object. Пустые строки пропускать. Некорректный JSON или JSON не-object — errors, но остальные корректные объекты сохраняются. Не обрывать разбор на первом дефекте.
- Неизвестные event type и неизвестные поля сохраняются без ошибки. Минимально распознаются `type="error"` и `type="turn.failed"`: их наличие добавляет errors и исключает success. Другие схемы не угадывать по произвольному слову error в тексте.
- Если встретился `type="thread.started"` с непустым строковым thread_id, использовать его как session_id. При run без такого события session_id=None допустим. При resume исходный явный ID используется как fallback; если CLI выдал другой thread_id — ошибка несоответствия. Это минимальная поддержка ожидаемого события, его реальный формат ещё требует live-проверки.
- final_message берётся только из final-message.txt. Отсутствующий, пустой или состоящий только из whitespace файл — ошибка. Текст в JSONL не компенсирует отсутствующий файл.
- success означает: процесс завершился с кодом 0, есть хотя бы один JSON-object event, final-message корректен/непуст, errors пуст. Событие turn.completed само по себе не доказывает успех и не обязательно для неизвестной совместимой схемы.
- Nonzero exit — failed даже при красивом final_message. Ошибка запуска ОС — failed, returncode=None, stdout/stderr/events могут быть пустыми. При таймауте timed_out имеет приоритет над прочими ошибками.

## Декомпозиция и критерии приёмки

Developer пишет только `src/orchestra/__init__.py`, `src/orchestra/providers/__init__.py`, `src/orchestra/providers/codex.py`, `pyproject.toml` (добавить src в pythonpath, сохранив прежний `.`). QA независимо пишет `tests/test_codex_adapter.py`; fake child лучше создавать через tmp_path из тестового кода. Документация/README и отчёты — Orchestrator.

Обязательные реальные unit/integration subprocess-проверки без модели:

1. Python fake child реально запускается; проверяет argv/cwd, точные UTF-8 stdin с shell-метасимволами, пишет JSONL/stderr/final-message.
2. run success, resume с явным ID; session ID найден/отсутствует; несовпадение ID; неизвестные события сохранены.
3. Nonzero exit, error/turn.failed при exit 0, повреждённая строка среди корректных, JSON scalar, пустой stdout; отсутствующий/пустой final-message; stdout-текст не заменяет файл.
4. Неверный UTF-8, вывод выше лимита; frozen-поля; правильные returncode/status/errors и elapsed_seconds.
5. Реальный timeout процесса и его потомка: дерево завершается в пределах разумного допуска cleanup; если недоступна ОС-проверка потомка, это явное ограничение, не PASS.
6. Неверные аргументы/пути, .cmd/.bat, отказ существующему artifact_dir до старта, недоступный запуск после разрешения launcher; отсутствие устаревших артефактов.
7. Регрессия: все предыдущие тесты Payroll Demo остаются успешными; независимое Reviewer approved.

Отдельное live-свидетельство: безопасный небольшой prompt через установленный native Codex, затем resume полученного ID с новым artifact_dir. Не подключать платный API и не читать auth-файлы. Если авторизация/сеть/окружение не позволяют, отметить live-проверку blocked, сохранить exit code/диагностику. Успешные fake-child тесты подтверждают адаптер, но не работу модели, реальный формат событий или реальное возобновление. В итоговом отчёте отдельно указать приёмку адаптера по локальным критериям и неподтверждённую live-интеграцию; не объявлять всю live-интеграцию accepted при blocked smoke.

Фактическое свидетельство Orchestrator до реализации: установленный native CLI завершился exit 1 с `Error finding codex home / Could not find home directory` до модели. Это проверенная error-path CLI, а не успешный model smoke и не доказательство отсутствия авторизации пользователя. Адаптер может быть принят по обязательным локальным критериям и корректной обработке этого реального отказа; успешная live-интеграция и live resume остаются pending/blocked отдельно.

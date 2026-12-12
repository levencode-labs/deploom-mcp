# Runtime and data diagnostics / Диагностика runtime и данных

## English

Call `get_installed_state` from the connected MCP client or run:

```console
deploom diagnose --client codex
deploom diagnose --client codex --json
deploom diagnose --json --package react-dom --from-version 18.2.0 --to-version 18.3.1 --manager npm
```

The command reads the selected installed runtime and local data. It does not
install, repair, refresh, run project code or contact a publisher. Network
refresh remains the separate explicit `deploom cache refresh` operation.
The optional exact query uses the ordinary cache-only batch reader. Its result
distinguishes a checked absence of matching records from unavailable data,
an expired edition and an unsupported private scope. Package names and private
record bodies are omitted from this diagnostic query summary.

If present, `knowledgeStates.comparison` compares the verified local selection
to the fixed r108 rollout baseline. `revisionGap` counts revisions below this
baseline. `typedReader` describes v4 support and activation independently.
`publisher: NOT_CHECKED` means the current remote revision is unknown even
when `status` is `AT_BASELINE`. Older readers can omit this comparison.

The schema-1 installed-state report has additive `diagnosticVersion: 1` fields.
Every source retains its original status and reason. `dimensions` reports
signature, publication freshness, completeness and scope independently. An
expired edition may still have a valid signature and all bytes; it remains
unusable. A corrupt shard does not erase the verified index signature. A
retained lifetime proof does not make a missing index available. Coverage counts
describe the inspected corpus and never infer native or browser acceptance.

`diagnosis` provides a short explanation and next action. `lastRefresh` is
operational history only: a failed transport attempt does not discard verified
local data. Its bounded observations preserve actual HTTP status codes and
opaque resource fingerprints. Unknown mechanisms remain `UNCLASSIFIED`; no
exception message, credentials, query string or arbitrary URL is included.
Legacy history without observations remains readable.

Runtime information includes the running MCP and Python versions, bundled Core
revision/content inventory and verified Skill bundle. A verified distributed
Skill is distinct from a client's loaded context, which is not observed by this
command. Source identity reports the observed manifest and installer archive
hashes; it does not claim that a publisher was contacted or independently attest
an unavailable Git commit. Publication/installed acceptance remains a release
gate.

The Playground diagnostic viewer opens this same JSON locally and displays its
recorded conclusions. It does not upload the file or re-attest the installation.
Project build, tests and affected user flows remain required after a migration.

## Русский

Поле `knowledgeStates.comparison` сопоставляет проверенную локальную редакцию
с фиксированным ориентиром r108. `revisionGap` показывает отставание от него,
а `typedReader` отдельно показывает поддержку и активацию v4. Даже при
`AT_BASELINE` статус `publisher: NOT_CHECKED` означает, что текущая удалённая
редакция неизвестна. В старых отчётах этого сравнения может не быть.

Вызовите `get_installed_state` из подключённого MCP-клиента или выполните команды
выше. `--client` выбирает реально активный профиль. По умолчанию диагностика
только читает локальное состояние. Для обновления данных отдельно и явно
запускается `deploom cache refresh`.

Подпись, срок действия, полнота и область доказательств показаны независимо.
Просроченная редакция может иметь правильную подпись и полный набор файлов, но
остаётся непригодной. Повреждение индекса не отменяет сохранённый срок действия.
OSV, каждая версия публичных знаний и настроенный частный источник показаны
отдельно. Числа покрытия не переносятся автоматически на другие ОС и браузеры.

Необязательный запрос точного перехода отличает подтверждённое отсутствие
карточек от отсутствия данных, истечения срока и неподдержанного scope.
Диагностика даёт причину и следующую проверку. Предыдущий сетевой сбой не
подменяет результат повторной локальной верификации; неизвестный механизм
сохраняется как `UNCLASSIFIED`. Исходный HTTP 200 не превращается в 304.

Для runtime выводятся версии и идентичность Core и Skill. Проверка файлов Skill
не означает, что клиент загрузил его в контекст. Хеш установленного архива из
метаданных установщика также не заменяет проверку опубликованных байтов.

JSON можно открыть в разделе диагностики Playground. Файл обрабатывается
локально; интерфейс показывает вывод исходного отчёта. После миграции по-прежнему
нужно проверить сборку, тесты и затронутые пользовательские сценарии проекта.

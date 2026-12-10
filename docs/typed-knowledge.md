# Typed applicability / Типизированная применимость

## English

The ordinary `get_upgrade_plan` EDITS migration card and
`get_shared_migration_knowledge` use the same local applicability evaluator.
For standalone knowledge inspection, pass the explicit `project_path`.
The evaluator reuses the plan's pinned TypeScript AST observations; standalone
inspection starts a bounded parse only when matched signed records request it.
No project module, configuration function, recipe command or downloaded code is executed.

A record can declare bounded predicates for imports/exports, lexically bound
API calls, module loading, configuration keys/shapes, Node and toolchain
versions, held/selected peers, workspace context and manager/platform/browser
scopes. Each predicate binds one zero-based narrative condition index.
Unmapped narrative conditions remain unknown. Predicates combine with AND.
`APPLICABLE` describes observed static conditions; recipient checks are always
required. `NOT_APPLICABLE` retains the contrary observation. `UNKNOWN` retains
the reason and the next check, including in compact output. A non-exact
transition cannot become applicable solely from an exact donor predicate.

For example, the same signed `API_USAGE` predicate for `react-dom` `render`
matches a bound `import {render as mount} from 'react-dom'; mount(...)` call,
does not match an unrelated shadowed function, and stays unknown if source
coverage, imports or aliases cannot be resolved. Dynamic configuration, missing
files and unsupported syntax cannot be treated as proof that no edit is needed.
The observed Node/platform belongs to the current host; it is not evidence for
deployment jobs. A browser predicate is unknown unless its browser context is
observed. Declared `packageManager` versions are labelled as declarations.

### Versioned rollout

Legacy `/v2/` and `/v3/` outputs keep their exact closed schema. Typed records use
the parallel `/v4/` endpoint, index schema 4, record/shard schema 3 and signature
domain `DepLoom public migration records v4\0`. Every typed record retains its
evidence scope, source and fixture hashes. The `applicability` declaration is
part of its signed shard bytes. The evaluator does not interpret prose or
attach unbound external recipe catalog assertions.

Install and qualify the new reader first; only then publish v4 alongside the
legacy editions. The same index/lifetime/shard verifier and rollback controls
are used. An expired or damaged time-bound newer edition cannot silently fall
back to a timeless older edition. Evidence detail requests accept exact schema,
revision and digest pins for all three editions. Recommendation identity v2
includes the typed declarations; records with different predicates never merge.
Old records keep recommendation identity v1.

## Русский

Обычная migration card плана `get_upgrade_plan` в режиме EDITS и пакетный
`get_shared_migration_knowledge` используют один механизм применимости.
Для отдельного запроса знаний передайте явный `project_path`. План повторно
использует уже собранные AST-наблюдения закреплённого TypeScript. Отдельный
запрос запускает ограниченный разбор только для найденных подписанных карточек
с типизированными условиями. Код проекта и функции конфигурации не исполняются.

Условия описывают import/export, вызов API с проверенной локальной привязкой,
способ загрузки модуля, ключ и форму конфигурации, версии Node/toolchain,
удержанные peers, workspaces и manager/platform/browser scope. Каждое условие
привязано к индексу исходного текстового условия. Неописанные условия остаются
UNKNOWN. Все условия объединяются через AND.

`APPLICABLE` подтверждает только наблюдённое статическое условие. Проверка
принимающего проекта остаётся обязательной. `NOT_APPLICABLE` содержит причину
и противоречащее наблюдение; `UNKNOWN` объясняет, каких данных не хватает и
какую проверку выполнить. Эти сведения сохраняются в краткой выдаче.
Динамические imports/config, отсутствующие файлы и неразрешённые aliases не
становятся выводом «изменения не нужны». Версия Node и платформа относятся
к текущему хосту, а browser scope без отдельного наблюдения остаётся UNKNOWN.

Новые подписанные условия публикуются в отдельной редакции v4 после приёмки
нового runtime. Форматы v2/v3 для старых читателей сохраняются. Подпись,
freshness, точные evidence pins и история отката проверяются тем же механизмом;
условия входят в подписанные bytes. Карточки с разными условиями не объединяются.

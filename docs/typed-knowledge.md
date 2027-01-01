# Typed applicability / Типизированная применимость

## English

The migration card in `get_upgrade_plan` (EDITS mode) and
`get_shared_migration_knowledge_batch` use the same local applicability evaluator.
For the plan, supply `project_path` and a v3 `workspace_request` with
`goalKind=TARGETED_UPGRADE`, `responseMode=EDITS` and `migrationCard=true`.
Omit `preflight`.

For a batch lookup, pass 1–32 exact transitions in `transitions`. Each entry
requires `package`, `from_version`, `to_version` and `package_manager`.
To check conditions against a local project, add the optional top-level
`project_path`. The plan reuses AST observations from its pinned TypeScript
parser. A batch lookup starts a bounded parse only when matched signed records
request it.
No project module, configuration function, recipe command or downloaded code is executed.

In 0.2.37 the batch budget is 32,768 bytes. The MCP response may use shorter
summaries to fit both representations. For details, pass the query, record
ID and snapshot pins to `get_shared_migration_evidence`. An evidence page
has a separate budget of 65,536 canonical JSON bytes.

A record can declare bounded predicates for imports/exports, lexically bound
API calls, module loading, configuration keys/shapes, Node and toolchain
versions, held/selected peers, workspace context and manager/platform/browser
scopes. Each predicate binds one zero-based narrative condition index.
Unmapped narrative conditions remain unknown. Predicates combine with AND.
An optional `coverage: "PARTIAL"` on a predicate states that it covers only part
of its narrative condition. A matching import can then confirm a static fact
while `PARTIAL_NARRATIVE_COVERAGE` keeps the remaining setup/configuration
premise unknown. Matching a configuration key can confirm its presence, while
a negative requires the owning config file and selector to have been inspected.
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

### Decision procedure for agents

1. Reuse a connected server for one project session. If the reader or the
   local edition is unclear, call `get_installed_state` once. Recheck after a
   process change, refresh, expiry, policy change or a snapshot mismatch.
2. Collect exact transitions from the owners' locks and send one batch with
   the approved project root. Keep source and target versions separate across
   workspaces. Reuse a duplicate result only within that response.
3. Keep the record ID and all three snapshot pins for evidence pages.
   When a pin no longer matches, repeat the batch. Never reuse observations
   after the manifest, lock, owner, configuration or proposed selection changes.
4. For a missed match, report whether the edition was actually checked.
   For a private skip, keep the query local. For a major-line candidate or
   partial match, state the missing condition and run the recipient check.
   No card can authorize edits or replace a typecheck, build or behavior test.
5. Check the full file inventory against the allowed paths, including new and
   untracked files. Use the host's permitted temporary directory for comparisons.
   Never leave audit copies, patches or command logs inside a restricted project.
   If a file was already present, preserve it and report any conflict.

In the working reader, conflicting nested npm versions give
`LOCKED_DEPENDENCY_OWNER_AMBIGUOUS`. If a selected name has multiple owners
or slots, confirm its owner before inferring which instance changes.
The bounded pnpm observation reads an exact `packageManager` declaration
and a v9 lock with one root importer. A competing lock, workspace marker or
oversized lock leaves this observation unknown. It establishes neither the
installed pnpm version nor permission to execute a pnpm plan.

### Recipient checks in the development candidate

The batch and the pinned evidence detail both check the original lock version
when evaluating typed v4 cards. A source mismatch returns `NOT_APPLICABLE`.
A missing source, ambiguous owner or unresolved override keeps the result
`UNKNOWN`. A contradictory manager now returns `NOT_APPLICABLE` for legacy
records too. Legacy records without machine-readable conditions still cannot
become `APPLICABLE`.

The supported observations are the npm owning slot, a pnpm v9 root importer
with matching package and snapshot keys, ordinary Yarn Classic registry
descriptors, and Yarn Berry npm descriptors with explicit local `nodeLinker`.
The native non-npm lock inspection is bounded to 2 MiB and one root. Berry
installation claims require a signed specific mode. An absent or ambiguous
linker cannot confirm either Berry installation profile. These observations
describe declarations and locked resolutions. They do not establish that
an installation succeeded.

Where the full workspace cannot be inventoried, a separate diagnostic can
read the root manifest and one canonical lock (up to 8 MiB) twice. It can
compare npm root slots, pnpm v6/v9 importer entries and catalog selectors,
and Yarn descriptors. The pnpm and Berry portions parsed as YAML are limited
to 1 MiB. The client never follows a workspace path from the lock. A profile
reported with `managerBasis=LOCAL_LOCK_SELECTOR_ONLY` has
`typedContextStatus=UNAVAILABLE`. It cannot make a signed predicate true.
When a root selector and workspace members resolve the same source version,
the check uses the root declaration only. `matchingOwnerCount` counts the
issuers within the reported scope. Review other workspaces separately. A section identified by
`declarationBasis=LOCK_IMPORTER` comes from the pnpm importer and still
requires checking its owning manifest.

For npm, a nested copy at a different version still leaves signed ownership
ambiguous. A separate root check can report the direct slot when the manifest
and lock digests match the original observation. A dev dependency that also
declares a peer can receive a dev range check only if that peer range admits
both versions. This check says nothing about consumers of the published package.
Yarn Berry archive locators must match the exact canonical npm tarball.
None of these hints establishes that installation or execution succeeded.

On a verified edition, the result row can carry a separate `diagnostic`
alongside the signed card. A card can be contradicted or applicable while
the local diagnostic still calls for recipient verification. When available,
`observedVersion` and `targetInDeclaredRange`
show the source version and whether the target fits the owning declaration.
The proposed check describes which selector to revisit and how to check the
candidate lock. A record from another manager is only an investigation lead.
A reduced transport summary can require a single-query replay for full details.
A skipped private scope or unavailable edition has no coverage verdict.

To replay the signed synthetic matrix, install the wheel in a fresh environment
with the release lock. Run the following from outside the checkout, replacing
the path with the repository root.

```sh
python /path/to/deploom-mcp/scripts/measure_recipient_controls.py controls.json
```

The script writes all 137 cases and exits nonzero for any wrong outcome.
The sample contains 110 contradictions, 22 missing observations and five
positive controls. An ephemeral test signer and a controlled Node observation
isolate reader semantics. The matrix does not establish production signatures,
recipient usefulness, or successful installs. The same test module runs in CI.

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

Before activation, the normal explicit updater still refreshes OSV and v1–v3.
It does not contact `/v4/` merely because the reader supports it. Local
`deploom diagnose` displays the optional edition as `NOT_CONFIGURED`; it never
probes a remote endpoint. After the publisher has released v4, activate it with
an explicit refresh, then check both its signed index and publication lifetime:

```sh
DEPLOOM_MCP_KNOWLEDGE_V4=1 deploom cache refresh
deploom diagnose --json
```

In PowerShell, set `$env:DEPLOOM_MCP_KNOWLEDGE_V4 = '1'` before the refresh.
The existing cache-only, disabled and mirror-only policies still apply. Once a
local v4 database exists, subsequent explicit updates include it and readers
check its signed lifetime even without the flag. An expired or damaged bound
v4 edition blocks an older v3/v2 fallback; a timeless v4 edition cannot bypass
an older authenticated window. A failed refresh is recorded independently of
the integrity and current validity of the retained local edition.

## Русский

### Порядок работы агента

1. Используйте одно подключение к MCP для проекта. Проверьте `get_installed_state`
   при сомнениях в версии или данных. Повторите после смены процесса, обновления
   данных, истечения срока, изменения политики или несовпадения снимка.
2. Соберите точные переходы по владельцам из lock-файла. Отправьте от 1 до 32
   переходов в одном запросе с разрешённым `project_path`. Сохраняйте границы
   рабочих пространств и отдельно учитывайте разные исходные версии.
3. Для деталей сохраните ID записи, `snapshotSchema`, `snapshotRevision` и
   `snapshotSha256`. При расхождении повторите пакетный запрос. Изменение
   манифеста, lock-файла, конфигурации, владельца или плана требует нового наблюдения.
4. Разделяйте отсутствие совпадений, недоступные данные и пропуск приватного пакета.
   При частичном совпадении укажите неизвестное условие и проверку проекта.
   Полномочия на запись, сборку и поведенческие проверки подтверждайте отдельно.
5. Сверьте полный список изменённых и новых файлов с разрешёнными путями.
   Для сравнений используйте разрешённый временный каталог. Не оставляйте
   копии, патчи и журналы в проекте с ограниченным списком изменений.
   Сохраняйте ранее существовавшие файлы и сообщайте о конфликтах.

В рабочей версии ридера конфликтующие вложенные версии npm дают
`LOCKED_DEPENDENCY_OWNER_AMBIGUOUS`. Для нескольких владельцев или слотов
уточните, какой экземпляр меняет план. Для pnpm доступно ограниченное чтение
декларации `packageManager` с точной версией и lock-файла v9 с единственным
корневым импортёром. Признаки workspace, другой lock-файл или превышение
лимита оставляют версию неизвестной. Декларация не подтверждает установленную
версию pnpm и не даёт разрешения выполнить план.


### Проверки получателя в кандидате

Для типизированной записи v4 ридер сопоставляет исходную версию запроса
с записью владельца в lock-файле. При расхождении версий или менеджера
он возвращает `NOT_APPLICABLE`. Это касается и несовпадения менеджера
в старых редакциях. При отсутствии данных или неоднозначности владельца
решение остаётся `UNKNOWN`. Для Yarn Berry настройка `nodeLinker` должна
явно указывать `node-modules` или `pnp`. Для выводов об установке требуется
соответствующий подписанный профиль. Для pnpm и Yarn анализ ограничен
одним корнем и размером lock-файла до 2 МиБ при проверке предикатов.

Если инвентаризация workspace недоступна, отдельная диагностика может
сопоставить декларации с корневым lock-файлом до 8 МиБ. Она проверяет
слоты npm, импортёры и каталоги pnpm, дескрипторы Yarn. Ридер дважды
сверяет входы и не переходит по путям из lock-файла. Если в ответе
`managerBasis=LOCAL_LOCK_SELECTOR_ONLY`, профиль подтверждён только для
поиска по lock-файлу. Условия карточки остаются непроверенными.

Для проверенной редакции поле `diagnostic` передаёт локальные наблюдения
независимо от применимости подписанной карточки. При наличии данных поля
`observedVersion` и `targetInDeclaredRange` показывают версию в lock-файле
и соответствие цели диапазону из манифеста. В `nextProjectCheck` указано,
какую декларацию и какой режим установки проверить. Чужой профиль годится
только для расследования. Недоступный снимок и пропуск приватного пакета
не дают основания судить о покрытии.

Карточка миграции в `get_upgrade_plan` (режим EDITS) и пакетный запрос
`get_shared_migration_knowledge_batch` используют один механизм проверки применимости.
Для плана передайте `project_path` и `workspace_request` версии 3 с параметрами
`goalKind=TARGETED_UPGRADE`, `responseMode=EDITS` и `migrationCard=true`.
Пропустите `preflight`.

В массиве `transitions` передайте от 1 до 32 переходов между точными версиями.
Для каждого перехода укажите `package`, `from_version`, `to_version` и `package_manager`.
Чтобы проверить условия в локальном проекте, добавьте необязательный параметр
`project_path` на верхнем уровне запроса. План повторно использует результаты
разбора AST закреплённой версией TypeScript. Пакетный запрос запускает ограниченный
разбор, только если этого требуют найденные подписанные карточки.
Код проекта и функции конфигурации не исполняются.

В версии 0.2.37 для пакетного ответа отведено 32 768 байт. MCP может
сократить карточки, чтобы уместить оба представления результата. За подробностями
обратитесь к `get_shared_migration_evidence`. Передайте параметры запроса,
идентификатор записи и точные данные снимка. Для страницы доказательств
действует отдельный лимит в 65 536 байт канонического JSON.

Условия описывают import/export, вызов API с проверенной локальной привязкой,
способ загрузки модуля, ключ и форму конфигурации, версии Node/toolchain,
удержанные peers, workspaces и manager/platform/browser scope. Каждое условие
привязано к индексу исходного текстового условия. Неописанные условия остаются
UNKNOWN. Все условия объединяются через AND.
Маркер `coverage: "PARTIAL"` означает, что predicate покрывает только часть
текстового условия. Обнаруженный import подтверждает статический факт, а
непроверенная роль файла остаётся `UNKNOWN` с причиной `PARTIAL_NARRATIVE_COVERAGE`.
Для отрицания ключа конфигурации обязательны проверенный файл и проверенный ключ.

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

До активации явное обновление по-прежнему обрабатывает OSV и v1–v3, без
запросов к `/v4/`. Локальная команда `deploom diagnose` показывает для
неактивной редакции `NOT_CONFIGURED` и не обращается в сеть. После публикации
v4 включите её для первого явного обновления, затем проверьте подпись индекса
и срок действия публикации:

```sh
DEPLOOM_MCP_KNOWLEDGE_V4=1 deploom cache refresh
deploom diagnose --json
```

В PowerShell перед обновлением задайте `$env:DEPLOOM_MCP_KNOWLEDGE_V4 = '1'`.
Ограничения локального режима, запрета и зеркала сохраняются. Если локальная
база v4 уже существует, следующие явные обновления учитывают её без флага.
Снятие флага не отменяет подписанный срок действия: истёкшая или повреждённая
ограниченная по времени редакция v4 блокирует переход к v3/v2. Редакция v4
без срока не может обойти проверяемое ограничение предыдущей редакции.
Ошибка последнего обновления и результаты проверки локальных данных показаны
отдельно.

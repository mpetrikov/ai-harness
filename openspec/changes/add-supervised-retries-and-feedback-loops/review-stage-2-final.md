# Stage 2 · Независимая итоговая проверка offline

**CHANGES REQUIRED.** R1 и R2 закрыты. R3 закрыт только для проекта с собственным
Git-корнем. В допустимом generic-проекте внутри другого рабочего дерева runner
создаёт файлы, уже занятые в индексе Git. Воспроизведены обычная активация,
восстановление и принятие такой группы при повторной проверке. Блокер N1 ниже.

## Решение по каждому пункту

| Пункт | Verdict | Основание |
| --- | --- | --- |
| F1 | RESOLVED | Запечатанный memfd, повторное открытие stdin и дочерний процесс проверены. |
| F2 | RESOLVED | Dispatch фиксирует способ получения, профиль и идентичность workspace. Controlled review сверяется с исходным ответом. |
| F3 | RESOLVED | Полнота claims до публикации и обязательный формат v2 при чтении. |
| F4 | RESOLVED | Доказательства source и tests поступают из проверенного дерева с учётом ownership и исходного снимка. |
| F5 | RESOLVED | Проверяется точное имя прямого ref вместе с object ID и пустым symref. |
| F6 | PARTIALLY RESOLVED | Индекс родительского Git-репозитория пропускается для физических outputs и receipts, N1. |
| F7 | RESOLVED | До передачи mount ожидание ограничено сроком, отменой и жизнью runner. После передачи обязателен drain. |
| R1 | RESOLVED | Оба файла связаны с точными байтами controlled response. |
| R2 | RESOLVED | Старый pass не проходит replay даже с полными файлами и сохранённым успешным исходом. |
| R3 | PARTIALLY RESOLVED | Intent, blobs и manifest используют общий publisher, который пропускает N1. |
| Task 2.1 · offline implementation and qualification | CHANGES REQUIRED | Локальная изоляция подтверждена. Передача результатов через holder затронута N1. |
| Task 2.2 | CHANGES REQUIRED | Не гарантирована свобода физического назначения в Git. |
| Task 2.3 | CHANGES REQUIRED | В N1 успешная публикация и recovery допускают конфликтующую группу. |
| Stage 2 overall offline acceptance | CHANGES REQUIRED | Требуется устранить N1 и повторить адресную проверку. |
| Production worker admission readiness | BLOCKED | Нет утверждённого live-профиля и production-проверки эффектов. Dispatch закрыт. |
| Readiness to proceed to Stage 3 | BLOCKED | Ожидается независимая offline-приёмка Stage 2. Реальный провайдер для этого перехода не требуется. |

## N1 · MEDIUM · Физическая публикация пропускает индекс родительского Git-репозитория

**Контракт.** [Revision 4, AR-06](design.md#ar-06--one-proof-of-production-and-recovery)
исключает tracked destinations. [Complete attempt publication and original bindings](specs/workflow-orchestration/spec.md#requirement-complete-attempt-publication-and-original-bindings)
исключает конфликтующие файлы из действующих доказательств. Это продолжение F6/R3.
Для generic-плана создание run в подкаталоге checkout разрешено фактическим API.
Наличие локального Git checkout для такого плана не требуется.

**Причина.** [Общая проверка](../../../harness/artifacts.py#L275) вызывает
`require_untracked` только при `lexists(root / ".git")`. В подкаталоге
рабочего дерева это условие ложно, хотя Git из того же cwd видит tracked
путь. Проверка пропускается при резервировании, внутри
[publish_new_file](../../../harness/artifacts.py#L67) и в
[completion_evidence](../../../harness/stage_evidence.py#L300).
То же допущение есть в проверках логических путей
[outputs](../../../harness/stage_evidence.py#L210) и
[receipts](../../../harness/approval_evidence.py#L64).
Обязательные проверки Git для SDLC с baseline не доказывают защиту generic-плана.

**Независимое воспроизведение.** Все проекты созданы заново. В каждом случае
физический файл изначально отсутствовал. В индекс родителя внесена только
запись режима 100644 с blob от `HEAD:.gitignore` через `git update-index
--add --cacheinfo`. Наличие записи подтверждено `git ls-files`. Доступ
worker к индексу не требовался. SQLite и seal в этих опытах не редактировались.

1. Взять [RestrictedWorkerTest](../../../harness/tests/test_restricted_worker.py#L240),
   выполнить `init_git(self.root)`, оставить проект в `self.root/project`,
   вызвать `_import_run(existing_project=True)` и тестовый `_offline_import_proof()`.
   В callback `pause` метода `_begin_import(execution, "complete", ...)`
   после dispatch внести в индекс родителя
   `project/<attempt_directory>/workspace-handoff/blob-0`. Проверить отсутствие
   файла и продолжить реальный изолированный Python worker. Holder записал
   `b'findings'`. После `_seal_agent(worker)`, обычного finish и reopen получены
   `complete=True`, `producer_records={'author': 4}`, `holds=()`.
2. В свежем проекте повторить с `capture.json`, выйти из execution после
   seal до finish. Manifest появился в tracked destination. После reopen
   был один hold. `resolve_interrupted` той же попытки при подтверждённой
   остановке вернул успех, producer 4 и пустые holds. После нового reopen
   `verify_saved_production` принял группу. Подстановки admission и effects
   ограничены фикстурой. Пробой production-изоляции этим не показан.
3. Для двух независимых generic-проектов `repo/sub` использовать схему
   [регрессий F6](../../../harness/tests/test_stage2.py#L198) с
   `UUID(int=1)` и индексом в `repo`. До резервирования занять соответственно
   `sub/<attempt_directory>/published/report` и
   `sub/<receipt_directory>/decision`. Полный claim дал `COMPLETED`,
   байты `b'new'` и producer gate 3. Отдельный approve создал JSON receipt
   и producer review 2. Эти два случая не требуют worker или verifier.

**Граница повторного использования.** В дополнительном контроле с Git
непосредственно в корне проекта после корректного finish добавил в индекс
путь существующего `blob-0` с другим Git blob без изменения файла. Inspect
и прямой `verify_saved_production` прошли. [Проверка сохранённой группы](../../../harness/stage_evidence.py#L333)
проверяет байты и происхождение без повторной проверки индекса.
Это наблюдение относится к валидатору. Успешный новый dispatch при таком
позднем изменении индекса не утверждается. Исторический inspect допустим.

**Минимальное исправление.** Централизованно определять применимое Git-дерево
для project root. При вложенном проекте проверять индекс с корректным
префиксом проекта либо запрещать такой root до записи. Отличать подтверждённое
отсутствие checkout от ошибки проверки. Применять правило к резервированию,
каждой записи, completion, recovery и проверке актуальности перед использованием.
Сохранить чтение исторических данных и поддержку действительно non-Git fixtures.
Добавить регрессии с индексом родителя для intent, blob, manifest, output и
receipt, включая позднюю коллизию и повторную проверку после seal. Ожидаются
отказ до записи занятого файла, сохранение ранее записанных байтов и отсутствие
новой активации. Для уже начатой неразрешённой попытки сохранять hold.

## Проверка остальных контрактов

- **F2/R1.** [Reducer](../../../harness/lifecycle.py#L231) определяет обязательность
  handoff по стадии. [Capture](../../../harness/trusted_import.py#L255) сверяет
  dispatch, intent, unit, digest и выбранные файлы. Для controlled review
  [один parser и serializer](../../../harness/reviewer.py#L33) определяет байты
  обоих членов и сверяет SHA-256 на зарезервированных путях.
  [Seal и finish](../../../harness/run_state.py#L813) и
  [recovery](../../../harness/run_state.py#L533) сопоставляют реальные файлы
  с checkpoint. При reload успешного результата проверяются effects, равенство
  outcome и seal и связь seal с ответом. Незавершённая попытка доступна для
  диагностики без активации. Регрессия проверяет обе смены verdict и подмену
  findings при неизменном execution, восстановление исходных байтов и отказ
  при согласованной подмене outcome. Дополнительно после штатного Code Review
  изменил только findings. Inspect сохранил историю, проверка producer отвергла
  файл, следующий advance вернул BLOCKED без attempt и вызова адаптера.
- **F3/R2.** [Publisher](../../../harness/stage_evidence.py#L246) разделяет
  revisions, reused originals и generated claims, проверяет весь набор до
  первой установки. [Manifest и replay](../../../harness/lifecycle.py#L231)
  используют целочисленную версию 2 при schema 4. Повторная проверка pass
  есть в finish, recovery, reducer успешного исхода и проверке prerequisites.
  В дополнение к отказу для прерванного v1 заменил только версию в уже
  завершённой двухфайловой истории. Повторное открытие отказало до использования.
- **R3/F6.** При собственном Git-корне отказ для всех трёх листьев подтверждён.
  [Launcher](../../../harness/restricted_worker.py#L419) проверяет intent,
  [holder](../../../harness/worker_supervisor.py#L285) после drain сверяет
  каталог и использует включённую в профиль копию publisher для каждой записи.
  Перемещённый quarantine не пересоздаётся. Штатные тесты создают Git именно
  в корне проекта, поэтому не ловят N1. Независимая гонка с внешним Git
  между проверкой и установкой файла для воспроизведения не нужна.
- **F1/F7.** [Seals stdin](../../../harness/worker_supervisor.py#L354)
  запрещают изменение размера и содержимого. [Holder](../../../harness/worker_supervisor.py#L243)
  контролирует pidfd, отмену и deadline при ожидании соединения и FD.
  Проверены потеря runner до service, молчащий peer, отмена, ограничения
  доступа и завершение потомков. Потеря самого holder или хоста остаётся
  за пределами доказательства сохранности tmpfs.
- **F4/F5.** [Выбор файлов](../../../harness/trusted_import.py#L163)
  проверяет полный delta, категории, операции и режимы, запрещает вторую
  копию в reports. Проверены сохранённый Backend-план и add/edit/delete.
  [Retention](../../../harness/artifacts.py#L195) отклоняет packed child
  и symbolic ref, чтение после GC прошло. Полная сверка цепочки операторских
  коммитов остаётся в 5.2. Recovery успеха writer и Release закрыт.
- **SQLite activation.** Временный trigger на соединении disposable run
  прервал вставку `run_completed` после полного двухфайлового v2 pass.
  [Транзакция outcome](../../../harness/run_state.py#L877) откатилась.
  После reopen сохранились один hold, пустой producer index и
  `complete=False`. После закрытия соединения recovery исходной попытки
  дал один producer gate 3, завершённый run и пустые holds без повторного
  handler. N1 касается допуска доказательства до атомарной активации.

## Срез, проверки и ограничения

Проверено незакоммиченное дерево поверх
`1678157a1d2cd604e2fe224c47cd06bac9405d26`. Staged diff пуст.
До и после проб, до добавления отчёта, 42 изменённых и новых файла дали
одинаковую контрольную сумму. Design и specs этого change без diff к HEAD.

```text
git ls-files -m -o --exclude-standard -z | sort -z | xargs -0 sha256sum | sha256sum
da5d113eb87e931eab4dabbd6bd3159db709a12354a7ac7d8c0cbb0bd1c235f6
```

Основания проверки включают [утверждение Revision 4](architecture-review-response.md),
[исходное ревью](review-stage-2.md), [Block A и incident](review-stage-2-fixes-a.md),
[Block B](review-stage-2-fixes-b.md), [follow-up](review-stage-2-followup.md),
[Block C](review-stage-2-fixes-c.md), [AGENTS](../../../AGENTS.md) и
[SDLC](../../../harness/workflows/sdlc.md).

**34 штатных unittest прошли без пропусков** двумя выборками по 30 и 4
за 34.003 и 14.215 с. Независимые временные пробы выше в число тестов
не входят. Полные 227 тестов и provider E2E не повторялись.

| Набор | Число | Покрытие |
| --- | ---: | --- |
| test_restricted_worker | 17 | Два cleanup guards, stdin, защищённые inputs, сеть, потомки, preflight, setup, отмена, смерть runner, capture, unit, handoff, quarantine, оба writer tests |
| test_reviewer | 4 | Все роли с Quality Gate, частичная публикация, подмена при публикации, R1 |
| test_orchestration | 4 | Текущий, устаревший и некорректный pass, восстановление с проверкой файлов |
| test_stage2 | 9 | Admission, claims, retention и GC, physical output и receipt, forged QA, crash и замена члена группы |

WSL2 6.6.87.2, Python 3.12.3 с `-B`, Bubblewrap 0.9.0, пользовательский
systemd. OpenCode 1.19.6 использован только для offline preflight из временного HOME.
SHA-256 ELF `aab0a58cd7fc5a1f17495b76c08e79989d331653d8b63156aca2f6e9e36d1173`.
Очищенное окружение, временные HOME и XDG data/config/cache/state, системный
runtime для user manager. Проекты Git, SQLite и staging одноразовые.
Очистка ограничена собственными TemporaryDirectory и выделениями launcher.
Рекурсивная очистка родителя или пути из IPC не выполнялась.

Strict OpenSpec validation этого change прошла. Общий `git diff --check`
отметил существующие whitespace в `.gitignore` и `harness/workflows/sdlc.md`.
Они оставлены без изменений.

## Tracking и границы решения

[Tasks](tasks.md) и [ROADMAP](../../../harness/ROADMAP.md) согласованы
на момент среза. Приняты 2/18, Stage 2 имеет 0/3, 2.1 остаётся открытой,
2.2 и 2.3 реализованы и ожидают решения. Stage 3 зависит от принятых 1 и 2.
Локальные ссылки и якоря этапов в tasks проверены. Строка о 18 открытых
задачах в architecture review response относится к моменту утверждения.
Синхронизация решения по N1 оставлена владельцу отдельной операцией.

[Production admission и effects](../../../harness/attempt_artifacts.py#L148)
возвращают `None` и `False`. Требуются утверждённый профиль, ограниченные
credentials и egress, эквивалентность preflight и выполнения, проверяемые эффекты
и разрешения владельца. После устранения N1 и независимой offline-приёмки
Revision 4 допускает offline Stage 3 при закрытом live dispatch. Реальные
credentials, provider calls, production admission и Stage 3 не использовались.

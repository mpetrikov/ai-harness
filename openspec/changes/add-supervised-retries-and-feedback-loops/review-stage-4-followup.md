# Stage 4 · Независимое targeted review после Fixes A

| Объект | Verdict | Основание |
|---|---|---|
| S4-F1 | **PASS** | Исходная декларация связана с review ID и receipt. Расхождение с планом блокирует маршрут. |
| S4-F2 | **PASS** | Конфликт операций и неприменимость к failed revision дают отказ с проверенным feedback. |
| Task 4.1 | **PASS** | На schema 8 сохранены проверка полного набора пар и восстановление отрицательного решения. |
| Task 4.2 | **PASS** | Проверены полномочия, пересечение маршрутов, оригиналы и отсутствие мутации. |
| Stage 4 overall offline acceptance | **PASS** | Оба исходных finding закрыты. Новых блокирующих замечаний в проверенном объёме нет. |
| Readiness for Stage 5 | **NO-GO** | Технические критерии Stage 4 выполнены. Требуется отдельное решение owner по 4.1, 4.2 и этапу в целом. |

[Трекер](tasks.md) сохраняет 0/2 и 8/18. Stage 3 принят offline.
Stage 5 не начат. Production admission и live dispatch закрыты.

## Основание и идентичность среза

Сверены [AGENTS](../../../AGENTS.md), [SDLC](../../../harness/workflows/sdlc.md),
[handoff](handoff.md), [roadmap](../../../harness/ROADMAP.md),
[первичное review](review-stage-4.md#findings) и [Fixes A](review-stage-4-fixes.md).
[Решение owner](architecture-review-response.md), [proposal](proposal.md),
[Revision 4](design.md), [orchestration](specs/workflow-orchestration/spec.md),
[planning](specs/workflow-planning/spec.md) и openspec/specs совпали с `f9c77ae`.
Фокус на AR-07, AR-08, AR-10 и затронутых проверках исполнения и replay.

HEAD совпал с принятой базой `fe3c1426a4f808f5e40fb1b7f9878720ce2f8095`.
По [алгоритму Fixes A](review-stage-4-fixes.md#verified-slice) независимо
получен SHA-256 для 16 файлов, включая оба новых Python-файла и SDLC JSON.

`07b2184132215864718b5629bc03b87d9f400ed385f452dada32581d4d5a159d`

## S4-F1 · Архитектурное решение и текущие полномочия

[Review](../../../harness/approval_evidence.py#L36) включает ownership в
идентификатор и receipt только для architecture-approval.
[Запись](../../../harness/run_state.py#L917) сохраняет его в решении.
[Replay](../../../harness/lifecycle.py#L191) сверяет форму, ID, каталог,
digest и pending receipt, затем [сопоставляет решение с pending](../../../harness/lifecycle.py#L632).
[Reload](../../../harness/run_state.py#L497) проверяет старые публикации
в исходной области. [Проверка полномочий](../../../harness/run_state.py#L215)
строит review по текущему плану. [Inspection](../../../harness/remediation.py#L182)
проверяет оригиналы с одобренной декларацией и требует равенства обеих
деклараций до выбора writer.

Независимые проверки на отдельных TemporaryDirectory с offline_workers и
[RemediationTests.prepare](../../../harness/tests/test_remediation.py#L46).

- Для Backend и full-stack пересчитаны SHA-256 сортированного JSON из run_id, stage_id, inputs, ownership и digest байтов receipt. Совпали ID решения, ownership плана и сохранённый digest. У requirements approval дополнительного поля нет.
- На full-stack с отрицательными QA, Code и Security удаление edit только из operations Backend в runs.plan сохранило replay, но изменило текущий review ID. Проверка текущих gates вернула stale architecture-approval. Inspection вернул changed_approved_ownership с исходным feedback без request и token. После возврата плана совпал исходный token. Product failure не дал technical retry.
- На отдельном run сразу после approval добавление delete в план заблокировало advance без вызова адаптера. После восстановления плана и открытия нового RunStore сохранённая invalidation продолжала блокировать advance. В отличие от этой операции, inspection ничего не инвалидировал.
- Отдельно проверены reject без artifacts и прерывание publish_new_file после pending. После повторного открытия явное подтверждение сохранило то же решение с ownership.
- Добавление пробела к исходному receipt дало stale_remediation_bindings без маршрута. Изменение operations отдельно в pending и final history дало соответственно invalid approval decision и несовпадение с pending. После восстановления записей вернулся прежний token. При user_version 7 получен отказ с ожидаемой версией 8.

## S4-F2 · Применимость операций

[Выбор writer и проверка Git](../../../harness/remediation.py#L133)
выполняются до построения запроса. Для одного канонического пути требуется
одна операция. Проверяются типы объектов и предков, включая предлагаемые
добавления. Независимо на full-stack заменялось только предложение Security
при сохранении edit от QA и Code. Delete того же файла дал
`conflicting_proposed_operations`, delete каталога дал
`inapplicable_proposed_operation`, add нового вложенного файла вместе с
edit другого пути дал eligible. Во всех случаях feedback совпал с контролем,
оригиналы трёх findings прочитаны повторно. На отказах request и token отсутствовали.

Отдельно семь вызовов _operation_refusal на локальном Git commit после
изменения рабочей копии. Удалённый локально executable в commit допускает
edit/delete. Заменённая локально обычным файлом ссылка в commit исключает
edit/delete и add дочернего пути. Локальный файл вне commit допускает add
и исключает edit. Это изолированная проверка предиката дерева.

Для независимых вызовов inspect_remediation, включая исключения, сравнивались
относительные имена и байты файлов проекта, включая Git и SQLite, и список
вызовов адаптера. Различий нет. Сравнение не отслеживает временные записи
между снимками или все метаданные. При конфликте намерений сохранён проверенный
feedback. При повреждении доказательств допустим отказ до выдачи индекса.

## Contract Coverage Matrix

[Матрица 4.2](review-stage-4-fixes.md#contract-coverage-matrix) достаточна
для read-only checkpoint с указанными границами. Строки в порядке отчёта,
assertions сверены с [тестами](../../../harness/tests/test_remediation.py).

| Строки | Проверяемое поведение и ограничения |
|---|---|
| 1–4 | До gate нет основания. После отрицательного решения при отсутствии writer есть Code findings и нет request. Backend и Frontend проверяют роль, token, отрицательные маршруты, UX originals, отсутствие или замену UX receipt и invalidation. В no-writer нет отдельного assert для token. |
| 5–6 | Backend сравнивает stage graph, prior attempt, baseline, HEAD, producer, attempt и байты результатов, findings, плана, diff и receipts. Frontend проверяет присутствие passing QA в индексе. Проверены недоверенные ссылки, подмена роли и неточный diff. Наличие в индексе само по себе не доказывает чтение каждой пары. |
| 7 | changed_ownership проверяет исходный receipt и расширения operations, source и tests по отдельности, отказ, сохранение оригиналов и возврат token. Отдельные проверки replay и актуальности выше дополняют эту строку. |
| 8 | proposed_operations проверяет согласованные edit/add/delete, два конфликта, существующие и отсутствующие объекты, каталоги и коллизии предков. Проверяются точные предложения, target, token либо отсутствие обоих выходов, feedback и побочные эффекты. |
| 9–10 | Реальный hold другого run блокирует маршрут. Для 1/2 подставлены iteration и feedback из 0, проверена арифметика 2/1/0. Проверены отсутствие метода авторизации, CLI exit 2 и blocked advance без дополнительного вызова. |

[Матрица 4.1](implementation-task-4-1.md#contract-coverage-matrix) остаётся
достаточной в границах [исходного review](review-stage-4.md).
[QA и gate](../../../harness/tests/test_gate_provenance.py#L489) и
[reviewers](../../../harness/tests/test_reviewer.py#L166) проверяют строгую
схему, идентичность, оба порядка дублей и отказ публикации. Для последней
пары blocked/unrun проходят через advance, часть повреждений проверяется
на handler. Recovery проверяет четыре разных producer, отказ stop и
положительных claims, FAILED/PRODUCT без artifacts, pending Release и запрет
повторного закрытия. Симметричный replay каждого варианта для каждой роли
не заявляется.

## Воспроизведение и границы

WSL2, Python 3.12, disposable fixtures в /dev/shm.

```sh
TMPDIR=/dev/shm python3.12 -B -m unittest harness.tests.test_{remediation,gate_provenance,reviewer,approvals,stage2,stage1,retry,effect_evidence}
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
```

Независимый прогон завершился OK за 476,601 с. Прошли 148 тестов без
пропусков. В проверенном объёме нет регрессий admission и WAL, подтверждения
публикаций, holds, технического retry и recovery. Strict OpenSpec прошёл
5/5. Scoped git diff --check, проверка пробелов в семи новых файлах,
AST 15 Python-файлов, разбор JSON и проверка целей локальных ссылок прошли.
Тексты и отметки 18 задач совпали с HEAD. Индекс пуст. Исходные отличия
в .gitignore и harness/workflows/sdlc.md исчезают при игнорировании CR на
концах строк и исключены из среза.

Полные 283 теста относятся к отчёту Fixes A на совпавшем срезе.
Повтор полного suite и полного review Stages 1–3 не потребовался.
Оценка оператора выполняется по отчётам. Семантическая полнота разбора
текста findings, фактическая дельта writer, резервирование выходов, расход
бюджета и child iteration не доказаны этой проверкой. Реальных provider calls
не было. Решение owner не записывалось.

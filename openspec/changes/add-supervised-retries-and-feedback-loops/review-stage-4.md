# Stage 4 · Независимое offline review

| Решение | Verdict | Основание |
| --- | --- | --- |
| Task 4.1 | **PASS** | Полные пары, типизация и восстановление подтверждены. Ожидается owner acceptance. |
| Task 4.2 | **FAIL** | S4-F1 и S4-F2 открыты. |
| Stage 4 overall offline acceptance | **FAIL** | Достоверность eligibility не подтверждена. |
| Readiness for Stage 5 | **NO-GO** | Нужны исправления, повторное независимое review и решение owner. |

[Задачи](tasks.md) остаются открытыми. Принято 0/2 в Stage 4, 8/18 в change.
[Stage 3](review-stage-3-followup-d.md) принят owner offline. Production admission и live dispatch закрыты.

## Срез и критерии

HEAD и baseline совпадают, `fe3c1426a4f808f5e40fb1b7f9878720ce2f8095`.
Проверены [AGENTS](../../../AGENTS.md), [SDLC](../../../harness/workflows/sdlc.md),
[решение owner](architecture-review-response.md), [proposal](proposal.md),
[Revision 4, особенно AR-02, 06–08 и 10](design.md),
[orchestration](specs/workflow-orchestration/spec.md) и [planning](specs/workflow-planning/spec.md).
Proposal, design, обе дельты, запись approval и openspec/specs без отличий от
`f9c77ae`. Тексты 18 задач сверены отдельно от отметок и записей прогресса.

По [алгоритму 4.2](implementation-task-4-2.md#verified-slice) совпали оба SHA-256.

- 15 файлов Stage 4, включая два новых Python-файла и workflow JSON — `fc870f9544ff4530588a7e121a3b48b444abc91d8585303dd90a0fc8abe0ff44`.
- Четыре файла 4.2 — `7f646637c6c83970ac486dce2a225c8f851ac502124ec74705ff4408d7589249`.

[Срез 4.1](implementation-task-4-1.md#verified-slice) исторический. Его команда
сейчас даёт `90f65b282320fafec3e342cd0fb06b94cbc16b1d1df17332cd5c5c103fcf222a`
из-за последующих изменений общих файлов. Выводы относятся к объединённому срезу.

## Findings

### S4-F1 · High · Изменение ownership после approval меняет eligibility

[Проверка плана](../../../harness/plan_authority.py#L123) проверяет допустимые
значения и отсутствие пересечений. [Review ID](../../../harness/approval_evidence.py#L27)
зависит от входов approval. [Manifest](../../../harness/lifecycle.py#L286)
сохраняет worker, но не фиксирует исходный список разрешённых операций writer.
[Маршрутизация](../../../harness/remediation.py#L133) и
[формирование запроса](../../../harness/remediation.py#L186) используют текущую
декларацию. Включение её в новый token не доказывает соответствия ранее одобренной.

Независимая проверка на [RemediationTests](../../../harness/tests/test_remediation.py#L44)
с отдельным TemporaryDirectory и offline workers. После `prepare({"backend"}, {CODE})`
запрос `{CODE: {BACK: "delete"}}` дал `outside_approved_ownership` без token.
Через тот же fixture для проверки целостности runs, что и в
[тесте подмены роли](../../../harness/tests/test_remediation.py#L276), изменён
только список operations сохранённого Backend, добавлен delete. Повторный
inspect вернул **eligible** и token. У architecture-decision остались те же
producer 20, путь и digest. Ни повторного approval, ни нового writer не было.

Нарушена привязка к approved ownership и immutable plan по AR-07/08.
Это проверка рассогласования данных в копии fixture. Она не доказывает, что
worker способен записать каноническую БД. Для закрытия подтвердить отказ
при изменении разрешённых операций или расширении путей относительно
исходной утверждённой декларации с неизменными receipts. Сохранить
положительный контроль и отсутствие побочных эффектов inspection.

### S4-F2 · Medium · Несовместимые предложения получают единый маршрут

[_targets](../../../harness/remediation.py#L133) проверяет префикс пути и
членство операции в списке. [Пересечение](../../../harness/remediation.py#L170)
сравнивает только writers. В результате request может содержать противоречивые
операции относительно одного failed commit. Для сравнения,
[проверка источников](../../../harness/trusted_import.py#L166) различает add
и edit по наличию файла в исходном дереве.

На full-stack fixture со scope backend, ui-design, security-sensitive и
дефектами QA, Code и Security использован `BACK = src/backend/implementation.py`.
Все три edit дали ожидаемый Backend. Замена только QA на add для того же
существующего BACK также дала **eligible**, request и token. Отдельно все
три add для BACK, edit отсутствующего `src/backend/missing.py` и edit каталога
`src/backend` дали тот же результат. Для add нового `src/backend/new.py`
получен request со старым backend-changes, содержащим только BACK.
Последний случай сам по себе не доказывает запрет новых файлов внутри
ownership. Шаблон выхода не доказывает исполнимость предложенного изменения.

Для закрытия проверить согласованность предложений по одному пути между
отчётами и применимость операции к объекту failed revision до возврата
eligible. При конфликте сохранить feedback без request и token. Это проверка
заявленного намерения для AR-08/10. Проверка фактического нового дерева,
резервирование и авторизация остаются задачами Stage 5.

## Сверка Contract Coverage Matrix

Нумерация соответствует строкам каждого отчёта в исходном порядке.

### [Task 4.1](implementation-task-4-1.md#contract-coverage-matrix)

| Строки | Фактические проверки и границы |
|---|---|
| 1–2 | [SDLC](../../../harness/tests/test_approvals.py#L392) сравнивает оба шаблона с общим helper, проверяет инструкции QA. [QA](../../../harness/tests/test_gate_provenance.py#L489) и [все reviewers](../../../harness/tests/test_reviewer.py#L166) меняют IDs, revision, типы, поля. Несогласованность disposition и Boolean явно проверена у QA. |
| 3–4 | [QA](../../../harness/tests/test_gate_provenance.py#L505) проверяет отсутствие seal и файлов, обе очередности duplicate passed на публикации, reload и recovery. У reviewers обе очередности проверены при публикации. Missing/blank у них проверены на обычном шаблоне. Прямая проверка false без findings есть у QA. Отдельного симметричного replay обеих очередностей для каждого reviewer нет. |
| 5 | [Последняя пара](../../../harness/tests/test_gate_provenance.py#L567) проверяет blocked/unrun через advance с TERMINAL. Malformed, stale, missing findings и повтор producer проверены вызовом handler с изменёнными входами. Отсутствие checkpoint при прямом вызове не проверяет запись orchestrator. Удаление обоих оригиналов проверено независимо ниже. |
| 6–7 | [Recovery и verdict](../../../harness/tests/test_gate_provenance.py#L612) проверяют четыре разных producer links, совпадение внутри пар, отказ stop, положительных claims, изменённых findings и второго recovery. Проверены PRODUCT, отсутствие artifacts и файла, pending Release и ноль вызовов. [По ролям](../../../harness/tests/test_reviewer.py#L258) проверены FAILED, диагностика и блокировка следующего этапа. Тип проверяется отдельно. |
| 8 | [QA без dispatch](../../../harness/tests/test_stage2.py#L366) и [противоречие execution](../../../harness/tests/test_reviewer.py#L597) отвергают недоказанное происхождение. Второй тест использует Code Review. |

Покрытие достаточно для 4.1 с указанными границами. [Общий parser](../../../harness/stage_evidence.py#L178)
и [контролируемая публикация](../../../harness/reviewer.py#L30) проверяют
точные типы, identity и непустой UTF-8. [Сбор пар](../../../harness/stage_evidence.py#L244)
предшествует [verdict](../../../harness/checks.py#L69). [Проверки seal](../../../harness/stage_evidence.py#L430),
[истории](../../../harness/lifecycle.py#L696) и [recovery](../../../harness/run_state.py#L698)
не допускают положительного исхода отрицательного checkpoint. Содержательность
объяснения blocker проверяется человеком, parser проверяет форму.

### [Task 4.2](implementation-task-4-2.md#contract-coverage-matrix)

| Строки | Фактические проверки и границы |
|---|---|
| 1, 4 | [До и после gate](../../../harness/tests/test_remediation.py#L232) проверены причины, сохранение findings и отсутствие request при отсутствии writer. До gate проверена причина. |
| 2–3 | [Backend](../../../harness/tests/test_remediation.py#L119) проверяет пустой Security, лишний путь, запрещённую операцию, traversal и неполную карту. [Frontend](../../../harness/tests/test_remediation.py#L187) проверяет конфликт writers, Design только для Frontend и три варианта утраты UX authority. Проверки роли и UX в успешной ветке условны на наличие request. Нет проверок S4-F2. |
| 5–6 | [Индекс](../../../harness/tests/test_remediation.py#L146) сверяет выбранные файлы с retained bytes, attempt и producer с записью указанного в индексе stage. У разных findings одинаковый payload. Для passing QA проверены ключи, не содержимое. Проверены неверные ссылки, замена файла, исходные роль, операции и выход. |
| 7 | [Отрицательные контроли](../../../harness/tests/test_remediation.py#L267) проверяют неточный diff и подмену роли. Сравнение plan с run.plan покрывает граф. Проверки неизменности допустимой по форме декларации ownership нет, см. S4-F1. |
| 8 | [Бюджет](../../../harness/tests/test_remediation.py#L243) при 0 реальный, при 1 и 2 заменены iteration и _feedback. Проверена арифметика 2/1/0, не расход через durable authorization. Реальный другой run удерживает проект. Сравнения дерева охватывают имена и байты файлов. |
| 9 | [API и CLI](../../../harness/tests/test_remediation.py#L286) проверяют отсутствие метода и exit 2. Backend проверяет blocked advance и неизменность вызовов. В diff нет создания child iteration, расхода бюджета, invalidation для remediation или dispatch Stage 5. |

Покрытие 4.2 частичное. [Индекс](../../../harness/remediation.py#L84)
перепроверяет активные оригиналы, receipts и diff. [Inspection](../../../harness/run_state.py#L544)
использует существующий механизм приватной копии. Единица оценки оператора —
отчёт. Текст findings не задаёт права. Смешанные пути двух writers внутри
одного отчёта и пустая оценка дают отказ. Несколько смысловых дефектов внутри
одного текста независимо не классифицируются. Полнота оценки каждого такого
дефекта остаётся ответственностью оператора.

## Независимые проверки и ограничения

- Disposable GateProvenanceTests с отрицательной QA. Удаление обоих файлов Security до advance дало BLOCKED, gate PENDING без checkpoint. При blocked Security получен FAILED/TERMINAL без checkpoint. После прерывания перед finish новый чистый HEAD исключил recovery. Возврат исходного HEAD позволил закрыть тот же attempt как FAILED/PRODUCT без artifacts. Вызовов адаптера после подготовки не было.
- На full-stack fixture passing Design остался в индексе вместе с тремя отрицательными парами. Получено 31 имя, включая оба writer, baseline, revision, diff, plan, требования, UX, архитектуру и receipts. Один Security с путями обоих writers и пустой Code по отдельности дали outside_approved_ownership. Имена и байты всех файлов остались прежними. Retry дал not_technical_failure без token, остатки 1/8. Изменённый checkout дал stale_remediation_bindings.

### Результаты

WSL2, Python 3.12, локальные fixture в /dev/shm. Оба прогона завершились OK,
всего 146 тестов, без пропусков.

```sh
# 93 passed
TMPDIR=/dev/shm python3.12 -B -m unittest harness.tests.test_remediation harness.tests.test_gate_provenance harness.tests.test_reviewer harness.tests.test_approvals harness.tests.test_stage2
# 53 passed
TMPDIR=/dev/shm python3.12 -B -m unittest harness.tests.test_stage1 harness.tests.test_retry harness.tests.test_effect_evidence
# 5 passed
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
```

Scoped git diff --check относительно baseline, проверка новых файлов,
AST 14 Python-файлов, разбор workflow JSON и проверка локальных ссылок прошли.
Индекс пуст. В .gitignore и harness/workflows/sdlc.md подтверждены только
исходные CRLF-различия. По targeted-проверкам регрессий admission, публикации,
holds и технических retries не обнаружено. S4-F1 показывает границу
повторной проверки ownership из принятого кода при новом использовании в 4.2.

Полный suite повторно не запускался. 281 тест — результат отчёта реализации
на совпавшем срезе. Реальные провайдеры, live dispatch, production admission,
мутация remediation, переход в дочернюю итерацию и Stage 5 не проверялись
в исполнении. Решение owner не записывалось.

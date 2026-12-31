# Stage 3 · Независимое функциональное ревью

**Stage 3 — FAIL.** Принято 0/3 задач этапа, 5/18 по change. Реализация представлена для всех трёх задач. S3-F1–S3-F3 блокируют приёмку. Stage 4 не начат. Production admission и live dispatch закрыты.

| Задача | Verdict | Основание |
| --- | --- | --- |
| [3.1](implementation-task-3-1.md) | FAIL | S3-F1. API и replay допускают outcome, противоречащий наблюдению worker. S3-F2 и S3-F3 также выявили неполную проверку связей между фазами. |
| [3.2](implementation-task-3-2.md) | FAIL | S3-F2. Противоречивый predecessor прошёл inspect, authorization и claim. |
| [3.3](implementation-task-3-3.md) | FAIL | S3-F3. Clearance снял project hold при частичной публикации без checkpoint. |

## Проверенный срез

Рабочее дерево main поверх принятого Stage 2 `964d5f4e878ff73b48aa4efec9438274ec9a3c4c`, schema 6, phase v1. До ревью индекс пуст относительно HEAD. В `git status --short -uall` было 16 изменённых и 6 новых файлов. Это 14 Python-файлов, три отчёта реализации, handoff, tasks, ROADMAP и прежние CRLF-only изменения в `.gitignore` и `harness/workflows/sdlc.md`. Последние проверены через `git diff --ignore-cr-at-eol`. Предыдущего review-stage-3.md и необъяснённых изменений не обнаружено. Утверждённые артефакты и записи приёмки не изменены.

SHA-256 Python-среза совпал с итоговым отчётом 3.3 до и после проверки. Промежуточные хеши 3.1 и 3.2 относятся к более ранним состояниям.

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
# f85f02e63cb919d5049c7a405d6a08a6adea11127217b071b97030883bffe981
```

Основания — [утверждение Revision 4](architecture-review-response.md), [AR-02–AR-06](design.md#ar-02--derive-state-from-ordered-records), [требования к жизненному циклу](specs/workflow-orchestration/spec.md#requirement-deterministic-lifecycle-authority), [восстановлению](specs/workflow-orchestration/spec.md#requirement-recovery-without-replay), [эффектам](specs/workflow-orchestration/spec.md#requirement-verified-execution-effects-and-project-holds) и [retry](specs/workflow-orchestration/spec.md#requirement-supervised-technical-retry). Сверены [Stage 1](review-stage-1-followup.md), [Stage 2](review-stage-2-block-d-followup.md), [задачи](tasks.md#3-technical-retry-and-effect-clearance) и [SDLC](../../../harness/workflows/sdlc.md).

## Findings

### S3-F1 · High · Пропуск execution скрывает фактический исход

[RunExecution.finish](../../../harness/run_state.py#L1082) сравнивает результат только при наличии ключа `execution`. [Валидатор](../../../harness/lifecycle.py#L333) допускает его отсутствие для неуспеха, [replay](../../../harness/lifecycle.py#L744) тогда пропускает проверку digest. Нарушено согласование phase и outcome по AR-02.

В одноразовой fixture `RetryTests` начать author, как в `temporary_failure` вызвать через `_dispatch_agent` OpenCode с EAGAIN в `_executable_identity`. Получен LAUNCH_FAILURE, записан NO_INVOCATION с digest. В том же execution вызвать `finish(StageStatus.TIMED_OUT, {})`. Без правки SQLite новый RunStore прочитал `timed_out / terminal`, execution отсутствует, holds пуст, inspect_retry возвращает `not_technical_failure`. Теряется право на безопасный технический повтор. Штатный orchestrator передаёт execution, дефект воспроизведён на уровне Python API.

Критерий закрытия — отказ записи и загрузки такого противоречия при наличии наблюдаемого результата. Проверить правильный исход, отсутствие execution, несовместимый статус и отдельный штатный stop прерванной попытки.

### S3-F2 · High · Противоречие между prompt и результатом даёт новый start

[apply_record](../../../harness/effect_evidence.py#L234) сверяет CLOSED_PREFLIGHT с фазами, но не с типом завершения. [permits_retry](../../../harness/effect_evidence.py#L175) принимает CLOSED_PREFLIGHT без проверки соответствия prompt и execution. У [OpenCode](../../../harness/opencode.py#L398) PRECALL_TIMEOUT перед prompt даёт TIMEOUT, а не EXECUTION_FAILURE с exit code 1.

В `FakeProviderE2ETest` выполнить author со сценарием `reject` и завершить FAILED с исходным execution. Наблюдались agent и run, EXECUTION_FAILURE, exit code 1 и hold. Через `state_fixtures.tamper(store, "history")` в одноразовой БД заменить два effect_observation с помощью `observation`, сохранив исходные intent и operation. Для prompt взять PRECALL_TIMEOUT без digest, для worker_completion взять CLOSED_PREFLIGHT с digest исходного execution, оба с runner-v1. Outcome и hold не менять. После reload вызвать resolve_effects по исходной worker operation. Получены пустые holds, `eligible`, успешная авторизация с новым ключом и новый attempt ID через start. Списан один retry. Второго вызова провайдера не выполнялось.

Критерий закрытия — отклонить несовместимый журнал до clearance и выдачи полномочий, без spend и start. Покрыть также корректный TIMEOUT до prompt и отказ при неизвестной отправке. Проверять совместимость типизированных полей независимо от текста диагностики.

### S3-F3 · High · Одинокая запись PUBLICATION_SEALED снимает hold

[Запись seal](../../../harness/run_state.py#L1112) атомарно сохраняет observation и checkpoint. [Replay](../../../harness/lifecycle.py#L718) проверяет digest при наличии checkpoint, но допускает observation без парного checkpoint. [clearance_closes_hold](../../../harness/effect_evidence.py#L154) считает достаточным отсутствие unknown в самой записи.

Повторить `test_worker_clearance_preserves_partial_publication_and_project_hold` до stop включительно. Первый файл записан, второй write завершился OSError. Заменить только publication observation через тот же механизм fixture на `observation(intent, Fact.PUBLICATION_SEALED, "runner-v1", "0"*64)`. Не добавлять artifact_publication. Новый RunStore принял журнал, файл существовал, hold был активен. После resolve_effects по worker operation получили `holds == ()`. Проект потерял блокировку при незавершённой публикации. Успех попытки этим не подтверждён.

Критерий закрытия — на reload требовать парный checkpoint с правильным digest для каждого PUBLICATION_SEALED. Проверить отсутствие пары, неверный digest, stop и clearance, блокировку другого run через alias. Сохранить возможность восстановления по полной паре без запуска.

S3-F2 и S3-F3 моделируют логически повреждённую историю на одноразовых данных, как в отрицательных тестах репозитория. Они проверяют обязательный отказ при противоречиях. Эти пробы не показывают, что обычный crash SQLite создаёт такие записи или что worker может редактировать БД.

## Проверки и покрытие

Python 3.12, WSL2, `TMPDIR=/dev/shm`, запуск через `python3.12 -B -m unittest` с указанными модулями в `harness.tests`. Использованы только локальные fixtures, native fake-provider работал на изолированном loopback. Полный offline suite не повторялся. Число 255 относится к отчёту реализации 3.3.

| Модули | Результат |
| --- | --- |
| test_retry, test_effect_evidence, test_stage1, test_reviewer | 64 passed, 0 skipped |
| test_stage2, test_restricted_worker | 48 passed, 0 skipped |
| test_fake_provider_e2e | 11 passed, 0 skipped |

- На корректных историях подтверждены private-copy inspection с WAL без SHM, отказ при неподдерживаемой версии, канонический lock, сохранение оригиналов, проверка producer и контроль публикации. Предыдущие решения о приёмке Stages 1–2 остаются в силе.
- Проверены exact duplicate до stale-token, конфликт намерения, конкуренция за один predecessor и claim, сохранение лимитов 1 на stage/iteration и 8 на run, отказ при изменении входов, checkout и approval. Проверка завершённого внешнего Release и частичного импорта опирается на синтетические состояния в `test_settled_hazards_do_not_qualify_at_inspection_or_claim`. Она изолирует предикат и start, не проходит полный путь SQLite authorization.
- Crash-тесты охватывают границы commit авторизации и clearance, start до dispatch, launch, seal до outcome, сохранение spend после stop и hold через alias. Дополнительная инъекция sqlite3.OperationalError перед append OUTCOME после HOLD показала один hold внутри транзакции. После rollback обе записи отсутствовали, остался IN_PROGRESS с производным hold, вызов адаптера один.
- Регрессионное покрытие недостаточно для приёмки. Добавить при исправлении три воспроизведения выше, включая проверки reload и отсутствия новых полномочий. Повторить затронутые offline-группы и представить исправленный срез на независимое ревью. До него все три checkbox остаются открытыми.

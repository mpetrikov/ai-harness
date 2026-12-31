# Stage 3 · Независимое целевое повторное ревью

**Stage 3 overall offline acceptance — FAIL.** Исходные S3-F1–S3-F3 закрыты по их критериям. Новые S3-F4 и S3-F5 блокируют приёмку. Реализованы три задачи, принято 0/3 на этапе и 5/18 по change. Stage 4 не начат. Production admission и live dispatch закрыты.

| [Задача](tasks.md#3-technical-retry-and-effect-clearance) | Verdict | Основание |
| --- | --- | --- |
| [3.1](implementation-task-3-1.md) | FAIL | S3-F4 и S3-F5. Replay принимает факты, невозможные для данного способа публикации или результата запуска. |
| [3.2](implementation-task-3-2.md) | FAIL | S3-F5. Вместо отказа загрузки противоречивого predecessor сервис выводит из него решение об eligibility. Лишнего расхода бюджета или запуска не обнаружено. |
| [3.3](implementation-task-3-3.md) | FAIL | S3-F4. После stop и перезагрузки clearance снимает hold при частичной публикации. |

## Проверенный срез

Рабочее дерево поверх принятого Stage 2 `964d5f4e878ff73b48aa4efec9438274ec9a3c4c`, schema 6, phase/observation v1. До отчёта 16 изменённых и 8 новых файлов, индекс без изменений. Включены три новых Python-файла и пять новых отчётов. Различия в .gitignore и harness/workflows/sdlc.md только в окончаниях строк. До и после проб SHA-256 всех 14 затронутых Python-файлов совпал с [отчётом исправлений](review-stage-3-fixes.md).

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
# bde14bdd4f869646249d839919a604b36dd880fd23cabcb27a6d7a6db0bd8833
```

Основания — [утверждение](architecture-review-response.md), [Revision 4, AR-02–AR-06](design.md#ar-02--derive-state-from-ordered-records), [восстановление](specs/workflow-orchestration/spec.md#requirement-recovery-without-replay), [журнал и авторизация](specs/workflow-orchestration/spec.md#requirement-deterministic-lifecycle-authority), [эффекты и retry](specs/workflow-orchestration/spec.md#requirement-verified-execution-effects-and-project-holds), [SDLC](../../../harness/workflows/sdlc.md). Сохранены решения по [Stage 1](review-stage-1-followup.md) и [Stage 2](review-stage-2-block-d-followup.md).

## Исходные findings

| [Критерии](review-stage-3.md#findings) | Verdict | Проверено на текущем коде |
| --- | --- | --- |
| S3-F1 | PASS | [finish](../../../harness/run_state.py#L1065) отклоняет пропуск наблюдаемого execution и несовместимый статус без изменения состояния. [Replay](../../../harness/effect_evidence.py#L172) требует результат и digest. В EAGAIN fixture корректный FAILED остаётся eligible, подмена на TIMED_OUT без execution отвергнута, отдельный stop сохраняет hold. Вызовов runner нет. |
| S3-F2 | PASS | [Проверка типа и exit code](../../../harness/effect_evidence.py#L166) общая для replay и retry. PRECALL_TIMEOUT с EXECUTION_FAILURE/1 и согласованным digest отклонён до clearance, inspection, authorization и advance. БД и число вызовов неизменны. Настоящий timeout до prompt даёт один claim, отмена после соединения оставляет hold. Текст diagnostics не даёт полномочий. |
| S3-F3 | PASS | [Атомарная запись](../../../harness/run_state.py#L1112) и [проверка следующей записи](../../../harness/lifecycle.py#L460) требуют пару seal/checkpoint. Проверены обрыв в конце, другая следующая запись, неверный digest, stop, отказ clearance и advance через alias. Полная пара восстанавливает исходную попытку один раз без запуска. S3-F4 затрагивает другой тип факта. |

## S3-F4 · High · Неверный тип публикации снимает hold

[Dispatch](../../../harness/lifecycle.py#L669) связывает acquisition со stage. [Обработка фаз](../../../harness/lifecycle.py#L686) не проверяет, что MALFORMED_REVIEW допустим только для controlled review. [Наблюдение](../../../harness/effect_evidence.py#L86) исключает локальную запись, и [clearance](../../../harness/effect_evidence.py#L161) считает публикацию завершённой. В [штатной ветке workspace](../../../harness/run_state.py#L1002) выполняется импорт файлов.

Воспроизведено на [fixture частичной публикации](../../../harness/tests/test_fake_provider_e2e.py#L412). После записи report, OSError на втором файле и stop заменить через tamper только одно observation публикации на `observation(intent, Fact.MALFORMED_REVIEW, "runner-v1", None)`. Сохранить исходные operation, workspace dispatch и outcome. RunStore через alias прочитал один hold. После resolve_effects по worker operation новый RunStore на исходном корне показал `holds == ()`. Первый файл сохранился, вызовы — только agent и run. Успех или повторный запуск не устанавливались.

**Для закрытия** отвергать несовместимый с acquisition факт при загрузке до clearance и любых полномочий. Покрыть stop, сохранность байтов, отказ другого run через alias и положительный случай настоящего malformed review до записи. Сохранить hold при обычном PUBLICATION_FAILED.

## S3-F5 · Medium · Подтверждённое завершение при отсутствии запуска

[apply_record](../../../harness/effect_evidence.py#L222) сверяет NO_INVOCATION и CLOSED_PREFLIGHT с предыдущими фазами. Для VERIFIED_COMPLETION нет симметричной проверки. [Проверка outcome](../../../harness/effect_evidence.py#L172) принимает совпадающий digest и корректный для preflight LAUNCH_FAILURE, хотя [производитель](../../../harness/run_state.py#L1002) требует SUCCESS и проверенные invocation.

В [RetryTests](../../../harness/tests/test_retry.py#L125) создать author, выполнить temporary_failure с EAGAIN и сохранить request. Заменить через tamper только worker observation на `observation(intent, Fact.VERIFIED_COMPLETION, evidence["dispatch"]["worker"], digest(evidence["execution"]))`. Оставить PRECALL_TEMPORARY_FAILURE, исходный FAILED и execution. После reload inspect_retry изменился с eligible на unsafe_effects, holds пусты. authorize_retry с исходным запросом дал RetryRefused(unsafe_effects), БД не изменилась, spend и вызовы runner нулевые. Нарушено требование AR-02 отклонять несовместимые факты до расчёта полномочий. Повтор опасной операции не показан.

**Для закрытия** проверить согласованность VERIFIED_COMPLETION с историей вызовов и доступным типизированным execution при replay. Добавить отказ reload, inspect и authorization для этой подмены. Сохранить штатные EAGAIN, stop с неполной историей, успешную работу других квалифицированных backend и восстановление полной пары.

Обе пробы используют логически повреждённые одноразовые журналы по методике исходного ревью. Они не доказывают, что crash SQLite порождает такие строки или что worker имеет доступ к БД.

## Проверки и полнота покрытия

WSL2, Python 3.12, `TMPDIR=/dev/shm python3.12 -B -m unittest -v`, модули в harness.tests. **45 passed, 0 skipped**. Использованы одноразовые данные и изолированный fake-provider на loopback.

| Группа | Результат и границы |
| --- | --- |
| [test_retry](../../../harness/tests/test_retry.py), [test_effect_evidence](../../../harness/tests/test_effect_evidence.py) | 24/24. Включены crash до и после commit авторизации и clearance, start, launch и seal, гонки, stale inputs, checkout, approval, duplicate до stale token и лимиты 1/8. |
| [test_fake_provider_e2e](../../../harness/tests/test_fake_provider_e2e.py) | 6/6. Выбор по префиксам test_prompt_pre_call, test_restricted_preflight, test_worker_clearance, test_cancellation_after, test_closed_attempt, test_native_opencode_output. |
| test_stage1, test_stage2, test_reviewer | 15/15 с фильтрами unittest `-k wal -k hold -k malformed -k partial_publication -k sealed_group -k forged -k retry -k unknown_completion -k unqualified -k interrupted_publication`. Проверены WAL без SHM и отказ без изменения оригиналов, producer, подложные файлы и checkpoint, незавершённая публикация. |

[Первое ревью](review-stage-3.md) охватило все три группы задач, но его 123 теста не исчерпывают обязательные сочетания AR-02/04. Для 3.1 есть проверки pre-call, plugin/preflight, сети, позднего timeout, невалидного объекта, reviewer, частичных эффектов и неопределённого Release. Проверки потомков опираются на прежний запуск test_restricted_worker. Пропущены несовместимые типы фактов S3-F4/F5. Для 3.3 прежняя инъекция rollback между HOLD и OUTCOME дополняет повторённые crash-тесты. Не хватало проверки типа публикации при clearance.

Для 3.2 прежний тест settled hazards проверял предикат и start на синтетическом состоянии. Дополнительно в памяти подставлены те же два снимка через RunStore._run в authorize_retry. Завершённый внешний Release и частичный импорт без восстановления получили unsafe_effects без изменения байтов БД. Это проверка сервиса с подменой снимка, полный путь таких фактов через SQLite не доказан. Отдельная проба advance с 0, −1, infinity и True сохранила исходный pending retry и один расход. В проверенных корректных историях регрессий Stages 1–2 не обнаружено.

Полный suite и полное ревью Stages 1–3 не повторялись. 257 тестов относятся к отчёту исправлений. Реальных provider calls не было. Следующая операция — исправление S3-F4/S3-F5 с регрессиями и повторная независимая проверка исправленного среза до приёмки.

# Stage 3 · Независимое финальное offline review Fix C

**Stage 3 overall offline acceptance — FAIL.** S3-F1–F5 закрыты по их критериям.
Две дополнительные пробы выявили блокирующие противоречия S3-F6 и S3-F7.
Оба позволяют снять project hold, S3-F7 также позволяет авторизовать и
начать новую попытку в том же слоте. Принято 0/3 задач этапа и 5/18 по change.

| Решение | Verdict | Основание |
| --- | --- | --- |
| [3.1](implementation-task-3-1.md) | FAIL | S3-F6 и S3-F7. Replay принимает сочетания наблюдений и результата, которые не может записать штатный производитель. |
| [3.2](implementation-task-3-2.md) | FAIL | S3-F7. Недостоверное доказательство отсутствия записи дало eligibility, расход и новый claim. |
| [3.3](implementation-task-3-3.md) | FAIL | S3-F6 и S3-F7. После reload разрешено снять hold на противоречивой истории. |
| Stage 3 overall offline acceptance | FAIL | Требуется устранить оба расхождения и независимо проверить исправленный срез. |
| Readiness to proceed to Stage 4 | NO-GO | Рекомендую сначала закрыть S3-F6/F7. Формальные зависимости Stage 4 от Stages 1–2 выполнены. Нового требования к графу задач это решение не вводит. Stage 4 не начат. |

Production admission и live dispatch закрыты. Stage 5 зависит от Stages 3 и 4.
Решения owner о приёмке нет. [Задачи](tasks.md#3-technical-retry-and-effect-clearance)
· [Handoff](handoff.md) · [Roadmap](../../../harness/ROADMAP.md)

## Проверенный срез и основания

Рабочее дерево main поверх принятого Stage 2
`964d5f4e878ff73b48aa4efec9438274ec9a3c4c`, SQLite schema 6, phase и
observation v1. До отчёта 16 изменённых и 13 новых файлов, индекс пуст.
В том числе сохранены исходные CRLF-only изменения в `.gitignore` и
`harness/workflows/sdlc.md`. SHA-256 всех 14 изменённых и новых Python-файлов
совпал с [Fix C](review-stage-3-fixes-c.md#verified-slice) до и после проверки.

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
# f4a09d7115ae2413d1baaea5e22ca664cea55e09504a2d1e09169d5fb1c86408
```

Критерии взяты из [утверждения Revision 4](architecture-review-response.md),
[AR-02–AR-06](design.md#ar-02--derive-state-from-ordered-records),
[orchestration delta](specs/workflow-orchestration/spec.md#requirement-deterministic-lifecycle-authority),
[планирования](specs/workflow-planning/spec.md), [контракта OpenCode](../../specs/agent-execution/spec.md#requirement-bounded-opencode-execution),
[согласованности исходов](../../specs/workflow-orchestration/spec.md#requirement-consistent-execution-outcomes)
и [SDLC](../../../harness/workflows/sdlc.md). Проверены
[Minimal correction plan](stage-3-validation-architecture-analysis.md#minimal-correction-plan)
и [Acceptance and regression coverage](stage-3-validation-architecture-analysis.md#acceptance-and-regression-coverage).

## Вердикты по прежним findings

| Finding | Verdict | Независимая проверка |
| --- | --- | --- |
| S3-F1 | PASS | [finish](../../../harness/run_state.py#L1068) и replay требуют наблюдаемый execution и согласованный статус. Отказ при пропуске результата EAGAIN и подмене статуса, допустим отдельный пустой stop с hold. |
| S3-F2 | PASS | Все три SQLite-варианта ложного PRECALL_TIMEOUT с совпадающим digest отклонены до открытия оригинала. Дополнительно проверен TIMEOUT с обоими полями ответа. Подлинный no-prompt допускает одну авторизацию и один новый start в том же stage и iteration. S3-F6 относится к утверждению о возврате после запуска. |
| S3-F3 | PASS | [Атомарная запись](../../../harness/run_state.py#L1112) и [replay](../../../harness/lifecycle.py#L460) требуют смежную пару seal/checkpoint. Обрыв, промежуточная запись и неверный digest отвергнуты. Полная пара восстановлена один раз без повторного вызова. |
| S3-F4 | PASS | Workspace с MALFORMED_REVIEW отвергнут по acquisition. При PUBLICATION_FAILED первый файл и hold переживают worker clearance. Настоящий malformed controlled review отвергнут до записи. S3-F7 возникает при правильном acquisition и валидном ответе. |
| S3-F5 | PASS | VERIFIED_COMPLETION после EAGAIN либо с digest неуспешного результата другого backend отвергнут. Проверены штатные успех, полная публикация и recovery. |

Сопоставлены [первое ревью](review-stage-3.md#findings), [первые исправления](review-stage-3-fixes.md),
[follow-up](review-stage-3-followup.md), [Fix B](review-stage-3-fixes-b.md)
и [follow-up B](review-stage-3-followup-b.md).

## Контракт и переходы

Fix C выполнил целевую часть плана для pre-call. Сохранены [общая форма результата](../../../harness/execution.py#L65),
[проверка фактов](../../../harness/effect_evidence.py#L246) и одна
[проверка совместимости](../../../harness/effect_evidence.py#L195) при
[записи worker observation](../../../harness/run_state.py#L981),
[checkpoint](../../../harness/lifecycle.py#L727) и [обычном outcome](../../../harness/lifecycle.py#L750).
Она разделяет отказ до запуска, завершившийся listing со своим exit code
и deadline до prompt. Проверяет status, exit code, строго пустой text,
отсутствие session, model, usage и cost. Diagnostics и duration не решают
вопрос о запуске. Правила OpenCode не подменяют verifier другого backend.

Дублирующего хранилища или второго источника полномочий не обнаружено.
[Канонический lock и private copy](../../../harness/run_state.py#L396)
охватывают проверку всех run до writable open и сверку оригинала.
[Проверка перехода](../../../harness/run_state.py#L291) повторяет reducer
в транзакции. Незавершённый start удерживает проект. Digest без результата
не даёт успех или retry. Stop и отдельная clearance сохраняют исходный
outcome. [Авторизация](../../../harness/run_state.py#L544) проверяет точный
duplicate до stale token, расходует бюджет при записи, а
[claim](../../../harness/lifecycle.py#L560) связывает новый start с одним
предшественником. Перед dispatch повторно проверяются gates и bindings.

Общий контракт **неполон**. Два потребителя используют принятые reducer
факты о завершении вызова и об отсутствии записи. Для этих фактов replay
не проверяет все доступные ограничения производителя. Оба дефекта
воспроизведены через штатные API после изменения одной строки в одноразовом
журнале с помощью [tamper](../../../harness/tests/state_fixtures.py#L159).
Пробы проверяют логическую согласованность истории. Они не доказывают
возникновение такой строки при crash SQLite или доступ worker к БД.

## S3-F6 · High · Несовместимое подтверждение возврата prompt снимает hold

После начала prompt [проверка](../../../harness/effect_evidence.py#L166)
сразу возвращает true для всех наблюдений, кроме PRECALL_TIMEOUT.
При этом [supervisor](../../../harness/worker_supervisor.py#L395) дожидается
завершения процесса и сохраняет returncode. [RestrictedWorker](../../../harness/restricted_worker.py#L593)
либо возвращает CompletedProcess с этим кодом, либо сообщает timeout
исключением. [OpenCode](../../../harness/opencode.py#L353) отмечает
RESTRICTED_RETURN только для подтверждённого возврата. Даже при позднем
возврате [сохраняется exit code](../../../harness/opencode.py#L422).
[TIMEOUT/None при вызове prompt](../../../harness/opencode.py#L400) идёт
через INVOCATION_ERROR. Различие существенно для [clearance](../../../harness/effect_evidence.py#L139).

1. В [FakeProviderE2ETest](../../../harness/tests/test_fake_provider_e2e.py#L398)
   создать author и второй run. Вызвать штатный runner для agent и run.
   После возврата run инъецировать TimeoutExpired с его stdout и stderr,
   как в follow-up B. Записать TIMED_OUT с исходным execution. Получены
   TIMEOUT/None, 16 символов текста, session ID и один hold. Первоначальная
   clearance по worker operation отказала из-за неподтверждённого вызова.
2. Заменить только observation prompt по его operation на
   `observation(prompt_intent, Fact.RESTRICTED_RETURN, evidence["dispatch"]["worker"], None)`.
   Сохранить ADAPTER_RESULT, digest, результат, outcome и hold.
3. Новый RunStore принял историю. resolve_effects снял hold, inspect_retry
   вернул unsafe_effects. Через alias корня удалось записать start второго
   run. Вызовы остались agent и run, повторной отправки не было.

Контроль с часами `[0, 1, 2, 3, 18, 19]` дал настоящий поздний возврат
TIMEOUT/0, RESTRICTED_RETURN, один hold, затем clearance и unsafe_effects.
При ложном PRECALL_TIMEOUT с текстом **и** session ID все четыре операции
inspect, inspect_retry, resolve_effects и authorize_retry отказали до
открытия оригинала. Это подтверждает границу исправления S3-F2.

**Критерий закрытия.** Согласовать результат с наблюдаемым путём возврата
или исключения prompt в общей проверке при записи и replay. Отклонять
противоречие до writable open, clearance и старта через alias. Сохранить
штатные поздние и частичные ответы и неизвестные эффекты при потере ответа.

## S3-F7 · High · Валидный ответ принят как отказ до записи

[Publisher](../../../harness/reviewer.py#L59) распознаёт MALFORMED_REVIEW
при разборе ответа до первого файла. [Replay](../../../harness/effect_evidence.py#L288)
проверяет вид acquisition, но не сопоставляет этот факт с доступным
execution.text, идентичностью попытки и revision. Тогда
[clearance](../../../harness/effect_evidence.py#L161) считает запись исключённой,
а [permits_retry](../../../harness/effect_evidence.py#L210) разрешает повтор.

1. Использовать [ReviewerPublicationTests.create("code-review")](../../../harness/tests/test_reviewer.py#L95)
   с компонентным SDLC plan и disposable Git. Как в offline_workers,
   использовать fixture identity и verifier. Для OpenCodeAdapter подставить
   локальный runner с listing `code-reviewer (primary)` и
   [text_event](../../../harness/tests/test_opencode.py#L23) с валидным
   review_response из prompt, FINDINGS и passed=true. Для каждого вызова
   добавить в restricted_returns пару из fixture identity и возвращаемого
   CompletedProcess с тем же argv и кодом 0. Это синтетические наблюдения
   worker. SQLite, publisher, reducer и сервисы retry работают штатно.
2. Как в [тесте частичной публикации](../../../harness/tests/test_reviewer.py#L267),
   записать findings и на втором файле в stage_evidence.publish_new_file
   поднять ArtifactError для получения закрытого FAILED с completion_error.
   Проверить сохранённый text через [_response_bytes](../../../harness/reviewer.py#L37)
   с исходными stage, attempt и baseline. Разбор успешен, байты findings
   совпадают, второго файла нет. До изменения есть один hold и
   project_effect_hold. Контроль с исходным PUBLICATION_FAILED сохраняет
   hold и после worker clearance.
3. Заменить только observation публикации на
   `observation(publication_intent, Fact.MALFORMED_REVIEW, "runner-v1", None)`.
   Сохранить VERIFIED_COMPLETION, digest, execution, исходный FAILED и hold.
   Новый RunStore прочитал hold. resolve_effects по worker operation снял
   его, inspect_retry вернул eligible. authorize_retry с этим token и
   новым ключом прошёл. start("code-review") создал другую попытку, расход
   после reload равен 1. Первый файл остался, вызовы только agent и run.
   Контроль с действительно невалидным текстом дал MALFORMED_REVIEW без
   первого файла и eligible при тех же подтверждённых вызовах.

**Критерий закрытия.** Когда есть байты ответа, проверять совместимость
факта отказа до записи с тем же детерминированным разбором, который применяет
publisher. Требовать отказ при валидном ответе до mutation, clearance,
расхода и claim. Сохранить настоящий отказ до записи и hold при частичной
публикации. Не использовать текст диагностики или наличие произвольного
файла как доказательство.

## Проверки и границы покрытия

WSL2, Python 3.12, одноразовые fixtures, изолированный fake-provider на
loopback. **66 passed, 0 skipped**. Дополнительные пробы и контроли выше
в эти числа не включены. 264 теста относятся к [отчёту исполнителя](review-stage-3-fixes-c.md#verification).
Полный suite и полное ревью Stages 1–2 не повторялись.

После синхронизации документов строгая offline-валидация OpenSpec прошла
5/5, `openspec list --json` подтвердил 5/18. Проверены AST 14 Python-файлов,
ссылки, статусы и зависимости, scoped diff и пробелы нового отчёта.
Утверждённые артефакты и записи приёмки Stages 1–2 совпали с HEAD.

| Выборка | Результат |
| --- | --- |
| [Effects](../../../harness/tests/test_effect_evidence.py) и [retry](../../../harness/tests/test_retry.py) целиком | 31/31 за 4.508 с. Включая пробелы, поля по отдельности и вместе, metadata, digest, диагностику, пустой post-launch timeout, stale bindings, duplicate и конфликт, конкуренцию, лимиты 1/8, rollback hold/outcome и clearance, повтор clearance, restart и exhaustion. |
| OpenCode, reviewer, [Stage 1](review-stage-1-followup.md) и [Stage 2](review-stage-2-block-d-followup.md) | 24/24 за 40.646 с. Обе матрицы scope, история approvals, обе WAL-пробы без SHM, lock и alias, producer, originals, retained Git, tracked destinations, verifier, частичная публикация и восстановление полной группы. |
| [Native fake-provider](../../../harness/tests/test_fake_provider_e2e.py) и [restricted worker](../../../harness/tests/test_restricted_worker.py) | 11/11 за 108.408 с. Изоляция, защищённые входы, родительский Git index, активация и восстановление группы. Для трёх S3-F2 SQLite-вариантов проверены reload, clearance, inspection, authorization и advance обоих run через исходный root и alias. Имена и байты DB и sidecars, строки и частичный файл сохранены. Нет новых записей, расхода, активации или вызовов. |

```bash
export TMPDIR=/dev/shm
python3.12 -B -m unittest harness.tests.test_effect_evidence harness.tests.test_retry
python3.12 -B -m unittest -v harness.tests.test_{opencode,reviewer,stage1,stage2} \
  -k preflight_timeout_does -k run_timeout_preserves -k malformed_or_foreign -k partial_publication \
  -k review_recovery -k interrupted_publication -k PlanAdmissionTests -k LifecycleReplayTests \
  -k uncheckpointed -k unsupported_wal_version -k foreign_producer -k sealed_group -k forged_checkpoint \
  -k unknown_completion -k tracked_physical -k retained_checkout -k distinct_run_originals -k unqualified_adapter
python3.12 -B -m unittest -v \
  harness.tests.test_fake_provider_e2e.FakeProviderE2ETest.test_{prompt_pre_call_timeout_cannot_reclassify_post_launch_result,restricted_preflight_finality_survives_budget_expiry_before_prompt,closed_attempt_reconciles_verified_invocations_without_replaying_handoff,worker_clearance_preserves_partial_publication_and_project_hold,native_opencode_output_group_seals_and_activates_atomically,provider_failures_and_native_worker_crash_keep_effect_holds} \
  harness.tests.test_restricted_worker.RestrictedWorkerTest.test_{read_only_inputs_and_protected_state_denials,real_workspace_group_publishes_and_recovers_only_from_the_existing_seal,parent_index_conflict_after_seal_blocks_finish_recovery_and_reuse,late_tracked_handoff_paths_remain_absent,partial_extra_link_alias_special_mode_and_sparse_outputs_do_not_publish}
```

**Release и partial import.** [Синтетический тест](../../../harness/tests/test_retry.py#L669)
проверяет отказ unsafe_effects при eligibility, входе в authorize_retry
с подставленным snapshot и start с зарезервированной авторизацией без записи.
Для завершённого внешнего Release и завершённого частичного импорта без
точного восстановления нет verifier v1, позволяющего получить эти состояния
через полный SQLite replay. В обоих случаях есть PUBLICATION_FAILED,
поэтому один отказ сам по себе не изолирует вклад каждого домена.
В коде отдельно проверено требование excluded для external_release и
отсутствие разрешения повторять частичный импорт. Неопределённый Release
проверен на уровне reducer, сохранение частичных файлов и hold проверено
через SQLite. Такое ограничение допустимо по текущей матрице offline
и само по себе не блокирует приёмку. Полный путь для обоих состояний,
реальная финальность провайдера и восстановление checkout этим не доказаны.

**Итог.** Целевые регрессии принятых Stages 1–2 прошли, прежние решения
сохраняются. Покрытие Fix C достаточно для пяти прежних findings, но
недостаточно для приёмки общего контракта. Следующая операция — исправление
S3-F6/F7 в рамках Revision 4 с регрессиями на обе пары противоречий и
контролей, затем независимая проверка нового среза. Изменение модели
доверия или правил полномочий требует отдельного решения owner.

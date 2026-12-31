# Stage 3 · Независимое targeted follow-up review D

**Stage 3 overall offline acceptance — PASS. Awaiting owner acceptance.**
Открытых блокирующих findings в проверенном объёме нет. [Задачи](tasks.md#3-technical-retry-and-effect-clearance)
остаются открытыми до решения owner, 0/3 на этапе и 5/18 по change.
[Handoff](handoff.md) · [Roadmap](../../../harness/ROADMAP.md)

| Решение | Verdict | Основание |
| --- | --- | --- |
| Task 3.1 | PASS | Связанные факты вызовов, публикации и результата согласуются при записи и replay. Неизвестные эффекты удерживают проект. |
| Task 3.2 | PASS | Один расход при авторизации, один claim в том же stage и iteration. Eligibility проверяется независимо от clearance. |
| Task 3.3 | PASS | Сохраняются hold, исходный outcome и расход. Подтверждённая группа восстанавливается без нового вызова. |
| Stage 3 overall offline acceptance | PASS | Критерии [последнего ревью](review-stage-3-final.md) выполнены на срезе D. Ожидается приёмка владельцем. |
| Readiness to proceed to Stage 4 | GO по технической готовности | Прежняя рекомендация NO-GO снята. Зависимости от Stages 1–2 выполнены. Stage 4 остаётся в плане, работа не начата. Следующая операция — решение owner по Stage 3. |

Stage 5 зависит от 3 и 4. Production admission и live dispatch закрыты.
Этот отчёт не даёт разрешения на запуск или изменение архитектуры.

## Срез и критерии

WSL2, Python 3.12, main поверх `964d5f4e878ff73b48aa4efec9438274ec9a3c4c`.
До отчёта 17 изменённых и 15 новых файлов, индекс пуст. Сохранены две
исходные разницы CRLF в .gitignore и harness/workflows/sdlc.md.
SQLite schema 6, phase и observation v1. SHA-256 15 изменённых и новых
Python-файлов совпал с [Fixes D](review-stage-3-fixes-d.md#verified-slice).

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
# 61f968b80367401e1e88278f76029f5d01c6cc8f6b9a858f1a0242c559ad2ffd
```

Основания — [AGENTS](../../../AGENTS.md), [SDLC](../../../harness/workflows/sdlc.md),
[утверждение Revision 4](architecture-review-response.md), [AR-02–AR-06](design.md),
[дельта orchestration](specs/workflow-orchestration/spec.md),
[лимиты плана](specs/workflow-planning/spec.md), [OpenCode](../../specs/agent-execution/spec.md),
[совместимость исходов](../../specs/workflow-orchestration/spec.md#requirement-consistent-execution-outcomes)
и [критерии регрессии](stage-3-validation-architecture-analysis.md#acceptance-and-regression-coverage).

## Findings и отдельные verdicts

| Finding | Verdict | Независимое наблюдение |
| --- | --- | --- |
| S3-F1 | PASS, закрыт | Пропуск наблюдаемого execution и неверный статус отклонены. Пустой stop сохраняет hold. |
| S3-F2 | PASS, закрыт | Ложный PRECALL_TIMEOUT с согласованным digest отклонён для failure/1 и timeout без кода с text, session и обоими полями. Реальный no-prompt дал один расход и один новый start. |
| S3-F3 | PASS, закрыт | Отсутствие, разрыв и подмена digest пары seal/checkpoint отвергнуты. Полная пара восстанавливает ту же попытку один раз. |
| S3-F4 | PASS, закрыт | Workspace не принимает MALFORMED_REVIEW. После worker clearance сохраняются частичный файл и hold. |
| S3-F5 | PASS, закрыт | VERIFIED_COMPLETION после EAGAIN и с привязанным неуспехом другого backend отклонён. Штатная публикация и recovery проходят. |
| S3-F6 | PASS, закрыт | Подмена исключения подтверждённым возвратом при TIMEOUT без кода отвергнута. Подлинный поздний возврат с кодом 0 сохраняет ответ, допускает clearance и остаётся unsafe_effects. |
| S3-F7 | PASS, закрыт | Валидный ответ при частичной записи исключает MALFORMED_REVIEW. Настоящее несовпадение attempt или revision даёт eligible без записи файлов. При потере ответа clearance worker сохраняет hold публикации. |

### Общий контракт и пробы D

[Форма execution](../../../harness/execution.py#L65) и [статус этапа](../../../harness/lifecycle.py#L315)
проверяются отдельно. После проверки порядка, идентичности операции и verifier
[общий валидатор](../../../harness/effect_evidence.py#L218) связывает digest worker
с результатом. Его используют [запись](../../../harness/run_state.py#L981),
[checkpoint и обычный outcome](../../../harness/lifecycle.py#L727).
При отсутствии результата допустим незаконченный префикс с hold. Для
явного stop требуются пустой результат и resolution. Доступный ответ
проверяется до использования его последствий. Повторная проверка
[перехода](../../../harness/run_state.py#L291) выполняется в транзакции.

- **F6.** [OpenCode](../../../harness/opencode.py#L339) различает завершение
  процесса и исключение. CLI_RETURN и RESTRICTED_RETURN требуют кода,
  SUCCESS и INVALID_RESPONSE требуют нуля. EXECUTION_FAILURE возможен и
  при нуле с ошибкой в потоке. INVOCATION_ERROR требует отсутствия кода,
  допускает partial response для timeout и process error. Простой CLI exit
  не доказывает finality. [Native fixture](../../../harness/tests/test_fake_provider_e2e.py#L398)
  инъецирует timeout после локального вызова и меняет только факт prompt.
  Дополнительно в памяти через ReviewerPublicationTests._review_adapter
  сохранил измеренный возврат, заменил в результате _execute только status
  на TIMEOUT и exit_code на None. Получены INTERRUPTED, hold, исходный
  RESTRICTED_RETURN и отсутствие terminal worker observation.
- **F7.** [Publisher](../../../harness/reviewer.py#L37) и валидатор вызывают
  review_response_bytes на тех же text, stage, attempt и integrated revision.
  Диагностика и файлы не доказывают отказ до записи.
  [SQLite-тест](../../../harness/tests/test_reviewer.py#L324) заменяет только
  PUBLICATION_FAILED после записи findings. Дополнительно повторил этот
  тест с passed=false через callback _review_adapter. Оба валидных ответа
  отвергают ложный отказ. После возврата исходного факта остаются findings
  и hold, второго файла нет. Ложное исключение publisher при записи
  прерывает попытку до сохранения наблюдения.

[Общая проверка SQLite](../../../harness/tests/state_fixtures.py#L191)
требует конкретную ошибку истории для inspect, inspect_retry, resolve_effects,
authorize_retry и advance, включая второй run через alias. Под [проектным
lock](../../../harness/run_state.py#L396) private copy отклоняет историю
до open_sqlite оригинала. Сверены имена и байты БД и sidecars, строки
журнала, частичные файлы и вызовы agent/run. Нет clearance, расхода,
claim, старта или активации. Тест использует фиктивный token. Причину
отказа подтверждают текст ошибки и отсутствие открытия БД до проверки token.

## Contract Coverage Matrix

Все десять строк [матрицы D](review-stage-3-fixes-d.md#contract-coverage-matrix)
сверены с Tasks 3.1–3.3 и assertions. Покрытие достаточно для offline
приёмки в рамках v1. Существенных пропусков обязательных сценариев не выявлено.

| Строки по порядку | Проверка фактического покрытия |
| --- | --- |
| 1–3 | [Effect evidence](../../../harness/tests/test_effect_evidence.py) и [OpenCode](../../../harness/tests/test_opencode.py) покрывают привязки, invalid adapter, временный и постоянный отказ, границы deadline, plugin, сеть, пустой и частичный timeout, metadata и инвариантность к diagnostics. Таблица записи использует CLI_RETURN и исключение. Точный RESTRICTED_RETURN при записи дополнительно проверен выше. |
| 4–5 | [Review](../../../harness/tests/test_reviewer.py#L324) и [native](../../../harness/tests/test_fake_provider_e2e.py#L398) подтверждают отказ на общей границе допуска, сохранение частичных данных и положительные контроли. Запрет claim в этих пробах следует из отсутствия доступа к оригиналу. Прямой claim проверяется отдельно. |
| 6–7 | [Retry](../../../harness/tests/test_retry.py#L441) проверяет дубликат после прогресса, конфликт, stale token, входы, checkout, approval, гонки, lost ack и лимиты 1/8. [Авторизация](../../../harness/run_state.py#L544) возвращает точный duplicate до CAS. [Проверка retry](../../../harness/lifecycle.py#L403) действует и при claim, перед dispatch повторяются gates и bindings. |
| 8–9 | [Crash tests](../../../harness/tests/test_retry.py#L259) проверяют прерывания до dispatch, после launch и seal, rollback outcome с hold, повтор clearance, stop, exhaustion и alias. Отдельно проверены потомки, поддельная публикация и повторная проверка originals. |
| 10 | [Stage 1](review-stage-1-followup.md) сохраняет обе scope-матрицы, историю approval, producer и парные WAL без SHM под lock. Для [Stage 2](review-stage-2-block-d-followup.md) повторены изоляция, защищённые входы, Git retention и index, tracked destination, verifier, полная группа и recovery. Прежние решения сохраняются. |

**Границы доказательств.** [Settled hazards](../../../harness/tests/test_retry.py#L669)
проверяет inspection, authorization и claim на синтетических состояниях.
Оба содержат PUBLICATION_FAILED. Чтобы изолировать условия, отдельно вызвал
[permits_retry](../../../harness/effect_evidence.py#L247) на допустимой для
предиката controlled-review конфигурации с MALFORMED_REVIEW. Изменение
только external_release или provider_operation prompt с excluded на settled
по отдельности запрещает повтор, возврат восстанавливает разрешение.
Отдельно PUBLICATION_FAILED с settled local также запрещает повтор.
Это проверки предиката. В v1 нет verifier для полного пути SQLite с
завершённым внешним Release или завершённым частичным импортом без точного
восстановления. Реальная финальность провайдера и restoration не доказаны.

## Выполненные проверки

**81 passed, 0 skipped** в двух запусках (71 за 131.756 с и 10 за 3.694 с).
Дополнительные пробы в счётчик не входят. Временные fixtures, WSL2,
изолированный loopback fake provider и синтетические worker returns для review.
Изменения строк журнала проверяют логическую согласованность. Они не
моделируют повреждение SQLite при crash. Полный suite не повторялся.
271/271 — [результат исполнителя](review-stage-3-fixes-d.md#verification).
Полная переоценка Stages 1–2 и реальные provider calls не проводились.

После синхронизации strict OpenSpec в изолированном namespace прошёл 5/5,
openspec list подтвердил 5/18. Fingerprint повторно совпал. Проверены
локальные ссылки, статусы и зависимости, scoped diff и пробелы отчёта.

<details>
<summary>Воспроизведение выборки в Bash</summary>

```bash
export TMPDIR=/dev/shm; python3.12 -B -m unittest -v \
  harness.tests.test_effect_evidence \
  harness.tests.test_retry \
  harness.tests.test_reviewer.ReviewerPublicationTests \
  harness.tests.test_stage1.{PlanAdmissionTests.test_both_scope_matrices_and_persisted_authority,WalAcceptanceTests.test_recovers_uncheckpointed_closed_hold_without_shm_under_one_lock,WalAcceptanceTests.test_effective_unsupported_wal_version_without_shm_preserves_exact_files,LifecycleReplayTests} \
  harness.tests.test_stage2.AttemptArtifactTests.test_{retained_checkout_supplies_source_and_tests_after_git_collection,no_dispatch_crash_and_forged_files_cannot_recover,sealed_group_recovers_after_outcome_crash_and_rechecks_originals,unknown_completion_verifier_blocks_other_runs_before_original_sqlite_open} \
  harness.tests.test_fake_provider_e2e.FakeProviderE2ETest.test_{restricted_preflight_finality_survives_budget_expiry_before_prompt,prompt_pre_call_timeout_cannot_reclassify_post_launch_result,restricted_prompt_return_cannot_reclassify_invocation_timeout,late_restricted_prompt_return_keeps_exit_code_and_can_clear_worker_hold,worker_clearance_preserves_partial_publication_and_project_hold} \
  harness.tests.test_restricted_worker.RestrictedWorkerTest.test_{read_only_inputs_and_protected_state_denials,detached_descendants_on_success_failure_timeout_and_cancellation}
export TMPDIR=/dev/shm; python3.12 -B -m unittest -v \
  harness.tests.test_opencode.OpenCodeTests.test_{nonzero_exit_preserves_partial_text_and_stderr,zero_exit_with_run_error_is_execution_failure,successful_runner_result_at_or_after_deadline_is_a_timeout,run_timeout_preserves_complete_records_without_assuring_cancellation,budget_exhaustion_during_or_after_preflight_never_launches_prompt} \
  harness.tests.test_stage1.HistoryTests.test_append_only_schema_and_foreign_producer_refusal \
  harness.tests.test_stage2.AttemptArtifactTests.test_{tracked_physical_output_is_refused_at_reservation_and_at_write,forged_checkpoint_owner_cannot_activate_output} \
  harness.tests.test_restricted_worker.RestrictedWorkerTest.test_{parent_index_conflict_after_seal_blocks_finish_recovery_and_reuse,real_workspace_group_publishes_and_recovers_only_from_the_existing_seal}
```

</details>

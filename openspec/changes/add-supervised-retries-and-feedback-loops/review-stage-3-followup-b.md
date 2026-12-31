# Stage 3 · Независимое целевое повторное ревью B

**Stage 3 overall offline acceptance — FAIL.** S3-F4 и S3-F5 закрыты. S3-F2 открыт повторно по исходному критерию согласованности типизированных полей. Реализованы три задачи, принято 0/3 и 5/18 по change. Stage 4 не начат. Production admission и live dispatch закрыты.

| [Задача](tasks.md#3-technical-retry-and-effect-clearance) | Verdict | Основание |
| --- | --- | --- |
| 3.1 | FAIL | Журнал допускает результат с данными ответа prompt одновременно с доказательством отсутствия вызова. |
| 3.2 | FAIL | После clearance несовместимый predecessor получает eligibility, один расход и новый start. |
| 3.3 | FAIL | После reload можно снять hold при противоречащих друг другу фактах о завершённой попытке. |

## Срез и основания

Принятый Stage 2 `964d5f4e878ff73b48aa4efec9438274ec9a3c4c` плюс рабочее дерево до отчёта (16 изменённых, 10 новых файлов, пустой staged diff). Schema 6, phase/observation v1. SHA-256 всех 14 изменённых и новых Python-файлов до и после проверок совпал с [fixes B](review-stage-3-fixes-b.md#verified-slice). Различия в .gitignore и SDLC только в окончаниях строк.

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } | LC_ALL=C sort | xargs sha256sum | sha256sum
# bffd664eede1f0f27e477490c10baa7a50272e478db6effc0d59567f7e312ac1
```

Проверены [утверждение](architecture-review-response.md), [Revision 4, AR-02–AR-06](design.md#ar-02--derive-state-from-ordered-records), [журнал и авторизация](specs/workflow-orchestration/spec.md#requirement-deterministic-lifecycle-authority), [эффекты и retry](specs/workflow-orchestration/spec.md#requirement-verified-execution-effects-and-project-holds), [recovery](specs/workflow-orchestration/spec.md#requirement-recovery-without-replay) и [SDLC](../../../harness/workflows/sdlc.md).

## Проверка критериев

| Finding | Verdict | Результат |
| --- | --- | --- |
| S3-F1 | PASS | [finish](../../../harness/run_state.py#L1065) требует исходный execution, replay сверяет digest и статус. EAGAIN без результата и неверный статус отклонены. Отдельный stop сохраняет hold. |
| S3-F2 | FAIL | Исходный EXECUTION_FAILURE/1 отвергается, подлинный PRECALL_TIMEOUT допускает один claim. Вариант TIMEOUT с данными ответа прошёл тот же путь до нового start. Подробности ниже. |
| S3-F3 | PASS | [Запись пары](../../../harness/run_state.py#L1112) атомарна. [Reducer](../../../harness/lifecycle.py#L460) отклоняет обрыв, иной следующий record и подмену digest. Полная пара восстанавливает исходную попытку один раз, один запуск. |
| S3-F4 | PASS | [Dispatch](../../../harness/lifecycle.py#L669) проверяет acquisition по плану. [apply_record](../../../harness/effect_evidence.py#L230) запрещает MALFORMED_REVIEW для workspace. После stop отказали reload, clearance и advance другого run через alias. БД и первый файл сохранены, вызовы только agent/run. При PUBLICATION_FAILED hold остаётся после worker clearance. Настоящие malformed review перезагружаются без публикации пары. |
| S3-F5 | PASS | VERIFIED_COMPLETION при наличии фаз OpenCode требует двух RESTRICTED_RETURN. Подмена EAGAIN отвергнута до reload, inspection и authorization без записи и вызовов. [Общий валидатор результата](../../../harness/effect_evidence.py#L172) требует SUCCESS даже при совпадающем digest у другого backend. Проверены успешная recovery, stop неполной попытки и ошибка публикации после успеха worker. |

[Исходные критерии F1–F3](review-stage-3.md#findings) и [критерии F4–F5](review-stage-3-followup.md) применены отдельно. Запись проверяет переход через [повторное построение состояния](../../../harness/run_state.py#L291). При загрузке, checkpoint и обычном outcome применяются те же правила фаз и привязки доступного результата. STOPPED требует пустого результата, resolution и hold. При clearance проверяется операция, исходный outcome сохраняется. Общая проверка результата используется также в permits_retry, поэтому её пропуск влияет на несколько решений.

## S3-F2 · High · Повторно открыт

[OpenCode](../../../harness/opencode.py#L399) до запуска prompt возвращает TIMEOUT с пустым text и без session_id. После запуска [нормализация](../../../harness/opencode.py#L166) может сохранить оба поля из stdout при том же TIMEOUT и exit_code=None. [Проверка pre-call](../../../harness/effect_evidence.py#L166) сравнивает только status и exit_code. Digest подтверждает неизменность результата, но не совместимость с фазой. По AR-02 и AR-04 такое противоречие должно остановить загрузку до [clearance](../../../harness/run_state.py#L695) и [вычисления retry](../../../harness/run_state.py#L354).

Воспроизведение в одноразовом [FakeProviderE2ETest](../../../harness/tests/test_fake_provider_e2e.py#L143), без изменений файлов тестов.

1. Через create_run, execution и begin создать author со стандартным success. Обернуть adapter._runner, вызвав исходный runner один раз для каждого argv. Для agent вернуть его результат, для run после возврата r смоделировать потерю своевременного ответа через `raise subprocess.TimeoutExpired(argv, 18, output=r.stdout, stderr=r.stderr)`.
2. Выполнить dispatch, сохранить execution_evidence(result) и finish(TIMED_OUT, {"execution": saved}). Наблюдались TIMEOUT, exit_code=None, непустой session_id, 16 символов text, RESTRICTED_RETURN на preflight, INVOCATION_ERROR на prompt и ADAPTER_RESULT у worker. Изначально inspect_retry вернул project_effect_hold.
3. Как в [регрессии S3-F2](../../../harness/tests/test_fake_provider_e2e.py#L371), через tamper(store, "history") заменить только два effect_observation по operation. Использовать исходные intent, runner-v1, для prompt PRECALL_TIMEOUT без digest, для worker CLOSED_PREFLIGHT с digest(saved). Сохранить outcome, execution и hold без изменений.
4. Новый RunStore прочитал один hold. resolve_effects по исходной worker operation вернул пустые holds. inspect_retry вернул eligible. authorize_retry с полученным token и свежим ключом принят. В execution вызов start("author") дал новый attempt ID. После reload одна авторизация, вызовы только agent и run. На этом проба остановлена.

Это проверка логически повреждённого журнала. Инъекция моделирует timeout, не измеряет реальное истечение дедлайна. Нет доказательства, что SQLite создаёт эти записи при crash или что worker может менять БД. Реального повторного внешнего действия не было.

**Для закрытия** проверить поля, невозможные до prompt, независимо от diagnostics. Покрыть отдельно непустой text и присутствующий session_id при TIMEOUT/None с корректным digest. Требовать отказ до clearance, inspection, authorization и advance, без записи, spend, start или новых вызовов. Сохранить штатный timeout до prompt, hold после неопределённой отправки и все четыре закрытых finding.

## Проверки и совокупное покрытие

WSL2, Python 3.12, одноразовые fixtures, только изолированный fake-provider на loopback. **40 passed, 0 skipped** (26 + 12 + 2). Отдельная проба выше в число успешных регрессий не входит.

```bash
export TMPDIR=/dev/shm
python3.12 -B -m unittest harness.tests.test_retry harness.tests.test_effect_evidence
python3.12 -B -m unittest harness.tests.test_{fake_provider_e2e,reviewer,stage1,stage2} -k malformed_or_foreign -k worker_clearance -k prompt_pre_call -k cancellation_after -k restricted_preflight -k closed_attempt -k uncheckpointed -k unsupported_wal_version -k sealed_group -k forged_checkpoint -k unknown_completion -k tracked_physical_output
python3.12 -B -m unittest harness.tests.test_opencode -k preflight_timeout_does -k run_timeout_preserves
```

- **3.1.** [Первое ревью](review-stage-3.md) и [follow-up](review-stage-3-followup.md) охватывают матрицу preflight, plugin, CLI, network, ошибки адаптера, reviewer, потомков, локальные эффекты и неопределённый Release. B добавляет исправленные ветви F4/F5 и сопоставление двух путей timeout. Регрессии не охватывают обнаруженное противоречие.
- **3.2.** Повторены duplicate до stale token, конфликты, конкуренция authorization и claim, лимиты 1/8, stale inputs, checkout, approval, потеря подтверждения и восстановление. Для завершённого внешнего Release и частичного импорта без восстановления проверены синтетические снимки при eligibility и claim, в предыдущем follow-up также на входе сервиса authorization. Полный SQLite-путь этих двух состояний не доказан. Для S3-F2 путь через SQLite воспроизведён.
- **3.3.** Crash до dispatch, после launch и после seal, stop, exhaustion, alias, повторный reload и append-only clearance дополнены прежней проверкой rollback между HOLD и OUTCOME. Снятие hold при S3-F2 остаётся блокером.
- **Stages 1–2.** Целевые проверки WAL без SHM, отказа по неподдерживаемой версии, блокировки через alias, tracked output, владельца checkpoint, verifier и восстановления группы прошли. [Stage 1](review-stage-1-followup.md) и [Stage 2](review-stage-2-block-d-followup.md) сохраняют прежнюю приёмку. Общий отказ при противоречиях в новых фазах Stage 3 подтверждён лишь частично.

Полное ревью и full offline suite не повторялись. 259 тестов относятся к fixes B. Следующая операция — исправление S3-F2 с регрессиями и независимая проверка нового среза. До неё все три задачи остаются открытыми.

# Независимое ревью Stage 1 · Revision 4

**Verdict — CHANGES REQUIRED**\
**WAL checkpoint — PASS**\
**Readiness for Stage 2 — нет.** До перехода к Stage 2 устранить F1–F3 и повторить проверки отказа на create, reload и advance.

| Задача | Acceptance | Основание |
| --- | --- | --- |
| 1.1 | CHANGES REQUIRED | Классификация и проверка графа выдержали пробы. Статически несовместимая привязка контролируемого отчёта проходит обе границы допуска (F3). |
| 1.2 | CHANGES REQUIRED | Обе проверки WAL пройдены. Replay принимает запрещённое восстановление и неполные либо противоречивые данные попытки (F1, F2). |

Проверен рабочий diff относительно `48026fb`, включая новые модули и тесты. Основания — AGENTS.md, harness/workflows/sdlc.md, действующие specs workflow-planning и workflow-orchestration с дельтами change, design.md AR-01–03 и tasks.md §1. Архитектура Revision 4 принята как заданная. Отсутствие механизмов следующих этапов при закрытом пути исполнения не учитывалось как дефект.

## Findings

Пробы выполнялись на отдельных временных проектах. Для моделирования недопустимой истории использованы `insert_record` и `replace_record` из `harness/tests/state_fixtures.py`. К моменту admission схема и триггеры штатные. Это проверки валидатора сохранённого состояния. Они не предполагают доступ рабочего агента к SQLite.

### F1 · High · Replay разрешает восстановление агента без доказательства завершения и снимает блокировку проекта

**Код** — `harness/lifecycle.py:508–535,550–556`, `harness/run_state.py:416–429,451–458`. Требования — Recovery without replay, Deterministic lifecycle authority, AR-02/03.

1. Создать A и B с одним generic agent без входов и выходов. В A выполнить `execution.start("first")` и выйти без outcome. В B получить `INTERRUPTED`. Попытка `resolve_interrupted` для A с подтверждением остановки и пустым набором артефактов закономерно отклонена.
2. Добавить в A для того же attempt запись `attempt_outcome` со статусом `succeeded`, `failure_kind=null`, `evidence={artifacts: {}, execution: asdict(ExecutionResult(ExecutionStatus.SUCCESS, 0.1))}` и `resolution={operator: "op", prior_work_stopped: true, recorded_at: "2026-12-23T10:00:00+00:00"}`. Добавить `run_completed` с пустым payload. Доказательств завершения и проверки эффектов нет.
3. Фактически `inspect(A)` вернул `complete=True, holds=()`. Затем `advance(B)` вернул `COMPLETED`, один вызов mock-адаптера.

Поле resolution явно отличает восстановление от обычного завершения. Replay проверяет его форму, но пропускает запрещённое для агента сочетание с успехом. Исчезает блокировка, выведенная из открытой попытки. Отдельное событие effect_hold в этой пробе не удалялось и не требовалось. До появления проверяемого контракта recovery такой outcome должен приводить к отказу при загрузке всего store до открытия оригинала, записи и dispatch.

### F2 · High · Несогласованный checkpoint или неполный start допускают следующий dispatch

**Код** — `harness/lifecycle.py:218–229,419–425,486–489,528–532`, `harness/run_state.py:158–193,358–381`, `harness/stage_evidence.py:230–249`. Требования — Current deterministic gate pass evidence, Deterministic lifecycle authority, AR-02.

1. Создать последовательный generic plan из deterministic gate `check` с выходом `proof → proof.txt` и независимого агента `other`. Штатно записать start, создать proof.txt, записать `_record_gate_pass({})` и успешный outcome.
2. На отдельных БД проверить два варианта. В первом заменить путь `proof.txt` на `different.txt` одновременно в `gate_pass.artifacts.proof.files` и `attempt_outcome.evidence.artifacts.proof.files`, сохранив digest и исходные destinations. Во втором оставить checkpoint и outcome без изменений, заменить только `attempt_started.starting_outputs` на `{}`.
3. В обоих вариантах inspect показал `check=succeeded`, затем advance вернул `COMPLETED` для other с одним вызовом mock-адаптера.

Проверка подмножества разрешает пропуск обязательного file output. Равенство checkpoint и outcome не связывает их пути с фиксированной привязкой и start. При dispatch независимого этапа проверка prerequisites не посещает этот gate. Даже если прямой потребитель позже остановится, недопустимая история уже получила право на запись и исполнение. При replay нужны точное множество файловых выходов и согласованность путей start, bindings, checkpoint и outcome до выдачи authority. Проверка не требует чтения исторических байтов из текущего checkout.

### F3 · Medium · Недопустимый режим публикации Code Review проходит admission

**Код** — `harness/plan_authority.py:214–221`, `harness/reviewer.py:56–64`, `harness/stage_evidence.py:119–129`. Требования — Validate the current SDLC plan at admission, Current supervised SDLC plan contract, AR-01.

1. В disposable Git-проекте взять штатный `build_plan(load_workflow(), "opencode")` и `bindings(plan)`. Задать `mapping["code-review-result"]["reuse_original"] = True`. Подготовить change-request.
2. Create сохранил run, повторный inspect принял SDLC. Advance вызвал mock-адаптер Requirements один раз. В пробе mock намеренно вернул execution_failure.

Для обоих выходов контролируемого reviewer требуется ровно один генерируемый файл. Это известно уже из плана. Общая проверка ограничивается типом files, а несовместимость обнаруживается позже при подготовке публикации. Доказан преждевременный dispatch, обход Release не установлен. Проверять статические ограничения контролируемых выходов при create и reload с нулём записей и вызовов на отказе. Выделение свежих путей Stage 2 для этого не требуется.

## WAL checkpoint · PASS

Независимый сценарий на WSL/Linux с Python sqlite3, двумя run в каждом временном проекте и отдельным дочерним процессом. После отключения autocheckpoint и commit процесс завершался через `os._exit` без close. До admission проверены неизменность main, версия 3 по байтам 60–63, непустой WAL и отсутствие SHM после удаления только временного SHM. Вызовы sqlite3.connect отслеживались на уровне модуля.

| Состояние до открытия | Наблюдение |
| --- | --- |
| Main 3, WAL 20 632 байта с завершённой FAILED-попыткой A и effect_hold, без SHM | Сначала открыта копия, затем оригинал. Advance B через alias вернул INTERRUPTED с ID попытки A. После reload у A ровно этот hold, B остался PENDING. Вызовов адаптера 0. Причина блокировки — сохранённый hold закрытой попытки. |
| Main 3, WAL 4 152 байта с committed user_version 713, без SHM | BLOCKED с путём, detected 713 и expected 3. Только одно открытие SQLite, на копии. Словари «имя → все байты» для всего каталога .harness совпали, SHM отсутствует, вызовов адаптера 0. |

**Lock и TOCTOU.** В `harness/project_state.py:76–163,166–181` и `harness/run_state.py:297–350,358–381` один внешний flock охватывает перечисление, копирование, preflight, повторную сверку источников, recovery, транзакции и закрытие оригинала. Попытки независимого LOCK_EX|LOCK_NB через alias не получили lock при обоих открытиях и сразу после close оригинала. Штатные тесты дополнительно проверили конкурента во время копирования, подмену файла, изменение состава sidecars и связанные файлы.

Проверены приватность временного каталога, разные inode и побайтовое равенство main и WAL до открытия копии. SHM не переносится. Обе временные директории исчезли. Версия читается SQLite из восстановленного представления. Для поддерживаемой версии сопоставляются схема, root, integrity, ссылки и повторно прочитанные runs/history. Копия не становится источником исполнения.

В принятой границе доверия эксплуатируемого промежутка TOCTOU не обнаружено. Последняя сверка и открытие по имени — отдельные операции. Гарантия опирается на контроль каталогов и файлов runner и участие всех писателей в блокировке. Произвольный писатель с правами runner, игнорирующий flock, не покрыт. PASS относится к механизму WAL. Общий валидатор истории имеет отдельные дефекты F1–F2.

## Регрессии и validation

**155 + 18 − 5 = 168.** Подсчёт методов test_* в HEAD и рабочем дереве. В пяти изменённых test-модулях 12 прежних имён исчезли, 7 заменены, ещё 18 методов добавлены в test_stage1.py. Семь замен дают нулевой вклад. Они сохраняют проверку handoff полного SDLC, двух случаев provenance агента и собственного generic check, а для QA recovery, review publication и crash resolution проверяют отказ без доказательств вместо прежнего разрешения.

| Удалённое покрытие | Оценка |
| --- | --- |
| test_orchestration.py — completed и interrupted legacy pass (2) | Просмотр legacy pass больше не требуется. Актуальный отказ проверяется в test_orchestration.py:299 и отдельно в двух пробах без version для завершённого и прерванного gate. Обе отклонены без изменения файлов. |
| test_reviewer.py — saved legacy plan keeps direct file contract (1) | Прямой вывод из legacy snapshot больше не поддерживается. Отказы для снятого controlled contract и старого handoff покрыты test_stage1.py:103 и test_reviewer.py:418–492. |
| test_run_state.py — legacy v1 database and journal (1) | Специальная диагностика старой схемы устарела. Сохранность файлов остаётся обязательной. См. test_run_state.py:115–136 и test_stage1.py:251–287. Дополнительная проба с main версии 1 и rollback journal подтвердила отказ create с теми же именами и байтами. |
| test_run_state.py — reopen rejects contradictory history (1) | Гарантия действует. Ранний start, пересечение и start после terminal проверяются на typed records в test_stage1.py:344–379. Для post-terminal тест вызывает только inspect. Дополнительно воспроизведён timeout → later start через advance. Получен BLOCKED с причиной «execution record after terminal outcome», файлы неизменны, вызовов 0. Эту пробу стоит закрепить в suite. |

**72/72, OK** за 32,181 с. Запущены unittest-модули test_stage1, test_approvals, test_run_state, test_orchestration и два метода GateProvenanceTests — test_release_review_decision_and_completion_block_checkout_or_quality_drift и test_changed_or_removed_reports_persistently_block_release. Проверены rollback при ошибке записи, pending receipts, транзитивное использование approvals, сохранение их использования после supersession, блокировка после crash, проверка handler и полный offline SDLC. Часть компонентных тестов подменяет эталон load_workflow через state_fixtures.py. Для выводов о допуске использован настоящий shipped workflow.

Отдельная проба переместила Release непосредственно перед Testing, оставив только Integration и integrated-revision. Create отказал до создания .harness, reload/advance отказали без изменения файлов и вызовов. В тестах независимые reserved markers Release в active, skipped и conditional edges с явным generic отклонены. Обход через такую классификацию не воспроизведён. Публичный dispatch для retry/remediation остаётся закрытым (run_state.py:427–428).

Полный suite повторно не запускался. 168/168 — ранее заявленный результат. Провайдеры не запускались. Изменён только этот отчёт. После исправлений нужны отрицательные тесты F1–F3 и повторная проверка обеих ветвей WAL, поскольку preflight и recovery используют общий валидатор.

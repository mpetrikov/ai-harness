# Независимая приёмка Stage 2

29 декабря 2026 · `add-supervised-retries-and-feedback-loops` · Revision 4 · SQLite schema 4

**Stage 2 не принят. Формальный переход к Stage 3 пока закрыт.** Реальный локальный worker работал в изоляции, но получил доступ на запись к файлу prompt за пределами ограниченного workspace. Кроме того, проверка происхождения результатов допускает потерю обязательного доказательства при recovery и публикацию незаявленных доверенным обработчиком байтов.

| Объект | Verdict | Основание |
|---|---|---|
| Task 2.1, offline implementation and qualification | **CHANGES REQUIRED** | F1, F2, F4. Есть воспроизводимая проверка WSL и native OpenCode. Передача writer outputs и граница дескрипторов не прошли дополнительные проверки. |
| Task 2.2 | **CHANGES REQUIRED** | F4–F6. Индекс и чтение после GC работают в штатном случае. Не обеспечены разделение исходников и отчётов, точное имя retention ref и проверка физических путей в Git. |
| Task 2.3 | **CHANGES REQUIRED** | F2–F4. Атомарность outcome подтверждена. Неполное доказательство может стать основанием успеха. |
| Stage 2 overall acceptance | **CHANGES REQUIRED** | Не выполнено условие активации только полной проверенной группы. Отметки 2.2 и 2.3 в трекере преждевременны. |
| Production worker admission readiness | **BLOCKED** | Нет доверенного production verifier, утверждённого live-профиля и доказательств по credentials, сети и внешним эффектам. Допуск закрыт. |

## Можно ли принять Stage 2 без real-provider qualification

**Да, после исправлений и повторной независимой проверки offline-границы.** [Tasks, строки 3, 25–31, 44–48 и 82–84](tasks.md) требуют реального локального worker с фиктивными credentials, фиксации предпосылок OpenCode и сохранения запрета live dispatch. Stage 3 зависит от принятых 1 и 2. Запуск с реальным провайдером отнесён к последующему E2E. [AR-05](design.md#ar-05--worker-trust-boundary) и [решение по Revision 4](architecture-review-response.md) отдельно ограничивают credential/network integration и live-запуск. [Предыдущее ревью, §§6–7](review-astra-architecture-followup.md) требует и реализации, и реальной проверки изоляции. [Preflight, строки 200–205](worker-isolation-preflight.md) прямо разделяет две проверки.

Это допускает переход к **offline Stage 3** с закрытым live dispatch после приёмки 2.1–2.3. Сам запрет dispatch не заменяет проверку изоляции. Сейчас возможны отдельные эксперименты на фикстурах без объявления Stage 2 завершённым. Изменять архитектуру для сохранения запрета не требуется. Ослабление границы потребует отдельного решения.

## Объём и метод

Проверено рабочее дерево поверх `1678157a1d2cd604e2fe224c47cd06bac9405d26`, включая 23 изменённых и 14 новых файлов до этого отчёта. Из них 26 Python-файлов. Контрольная сумма списка с содержимым — `add5b98cd7dcb50d6427631e93203933ffffba179b73d66776a9c4ae553c067e` по `git ls-files -m -o --exclude-standard -z | sort -z | xargs -0 sha256sum | sha256sum` без этого отчёта. Пути к коду ниже даны от корня репозитория.

Основания — [proposal](proposal.md), [design](design.md), [orchestration delta](specs/workflow-orchestration/spec.md) (далее O), [planning delta](specs/workflow-planning/spec.md), действующие [workflow-orchestration](../../specs/workflow-orchestration/spec.md) и [agent-execution](../../specs/agent-execution/spec.md). Учтены [первоначальные замечания AR-05/06](review-astra-architecture.md), [follow-up](review-astra-architecture-followup.md), [Revision 3](review-astra-architecture-revision-3.md) и [приёмка Stage 1](review-stage-1-followup.md). Для Stage 1 проверены только изменённые контракты admission, истории, holds и восстановления. WAL отдельно не переаттестовывался.

Все пробы выполнялись на временных данных. Использованы тестовые подстановки только внутри отдельных процессов фикстур. Там, где существенна подмена допуска, верификатора, времени сбоя или записи истории, это указано ниже. Ни одна проба не требует доступа к рабочей базе или реальным провайдерам.

## Findings

### F1 · HIGH · Файловый stdin даёт запись вне квоты worker

**Контракт.** AR-05, O 255–262, 2.1. Входные данные доступны только для чтения, запись ограничена рабочей областью попытки.

**Код.** `harness/restricted_worker.py:339–341,466–468`, `harness/worker_supervisor.py:21–25,101–110,286–291`. Launcher создаёт обычный файл в host staging. Supervisor открывает его на чтение и передаёт как FD 0. Режим отдельного дескриптора не делает inode неизменяемым. Файл не относится к read-only bind `/inputs` или к tmpfs `/work`.

**Воспроизведение.** В одноразовом `RestrictedWorkerTest` передать в памяти вместо тела Python-пробы проверку stdin, запустить через `_run` с `data=b'fake prompt'`. Сравнить `fstat(0)` с `stat('/work')`. Проверить возможность повторного открытия FD 0 в режиме чтения и записи через sandbox procfs, сверить inode и содержимое, закрыть без записи. Результат на реальном worker — `stdin_regular True other_fs True writable True`, `same_synthetic_file True True`. Штатная проверка inherited FD использует запуск без prompt, а `test_prompt_is_passed_as_stdin_bytes` проверяет чтение.

**Последствие.** Worker получает изменяемый файл на host FS вне лимита workspace. Возможны изменение переданного ввода и расход диска хоста. Доступа к другим файлам, SQLite или Git через эту пробу не установлено.

**Минимальное исправление.** Передавать prompt по однонаправленному pipe с контролем дедлайна либо через полностью запечатанный memfd. Проверить невозможность изменения размера и байтов через все представления stdin, включая дочерний процесс. Проверить совместимость native OpenCode и прерывание до чтения.

### F2 · HIGH · Восстановление допускает удаление обязательного handoff

**Контракт.** AR-06, O 44–66 и 123–135, 2.3. Нужен один и тот же доказанный способ получения результата при завершении, reload и recovery.

**Код.** `harness/run_state.py:97–100,524–541,752–804`, `harness/lifecycle.py:225–262,561–594`, `harness/stage_evidence.py:316–320`, `harness/trusted_import.py:88–95,196–207`. Dispatch хранит только operation и worker. Обязательность capture нигде не закреплена. Replay строит ожидаемый манифест с `payload.get("handoff")` из проверяемой записи. При отсутствии поля проверка capture исчезает. Имя unit также берётся из самого проверяемого intent.

**Воспроизведение.** Повторить `FakeProviderE2ETest.test_native_opencode_output_group_seals_and_activates_atomically` до `_seal_agent(worker)` включительно, выйти без `finish`. Оставить строгое тестовое сравнение profile, run, stage, attempt и execution из `allow_fixture_seal`. Изменить `blob-0` в disposable quarantine. Первый `resolve_interrupted` отказал с `Workspace capture differs from recorded bytes`. Через штатный `state_fixtures.replace_record` убрать только ключ `handoff` в `artifact_publication`. Повторное открытие и recovery дали `succeeded`, `holds=()`, `complete=True`. Результат повторён с Python worker. В отдельной пробе с целым capture замена только unit в `intent.json` на отсутствующий unit корректного формата также не помешала recovery.

**Последствие.** Повреждённая история допускает более слабый вид доказательства, чем требовался при запуске. Это модель повреждения данных runner с тестовым verifier. Запись worker в защищённую SQLite и обход закрытого production admission не доказаны.

**Минимальное исправление.** До запуска неизменно связать с dispatch тип получения результата, профиль и идентификатор проверенных входов. Для workspace требовать handoff при каждом чтении seal, сверять с независимой записью запуска и связать с ней unit и digest intent. Для controlled review закрепить отдельное правило получения проверенного ответа. Исключить выбор валидатора по наличию поля в самом seal. Проверить удаление поля и подмену unit на всех путях.

### F3 · HIGH · Неполный список результатов check позволяет запечатать посторонний файл

**Контракт.** AR-06, O 137–149 и 264–276, 2.3. Trusted checkpoint должен удостоверять точную полную группу.

**Код.** `harness/orchestration.py:157–169,205–209`, `harness/run_state.py:738–750,806–821`, `harness/stage_evidence.py:246–272`. Проверяются только переданные элементы `published`. Для пропущенного имени условие `if name in claims` отключает сверку. Runner сам объявляет прочитанный digest эталоном.

**Воспроизведение.** В generic плане с одним deterministic gate и двумя файловыми выходами `a,b` handler записывает только `a` и возвращает `CheckResult(True, published={"a": evidence_a})`. На входе в `_record_gate_pass`, уже после возврата handler, поместить `b'unverified'` в staging для `b` и вызвать исходный метод. Прервать `finish`, как в `test_recovery_requires_a_saved_trusted_gate_pass_and_rechecks_its_artifacts`. После повторного открытия `resolve_interrupted` завершил run. `read_attempt_original(..., purpose="output", artifact="b", path="b")` вернул `b'unverified'`. Подмены SQLite, adapter или worker admission не было.

**Последствие.** Файл без подтверждения производителя получил authority через checkpoint. Показано на generic check с инъекцией записи между handler и publisher. Встроенные Integration и Quality Gate в штатной ветке возвращают собственные claims. Подмена встроенного handler не требуется и не показана.

**Минимальное исправление.** До записи первого файла требовать равенство множества файловых claims полному набору генерируемых outputs и точное совпадение путей и digest. Проверять ревизии отдельно. Обязать generic checks возвращать claims либо получать байты непосредственно через доверенный publisher. Закрыть также ветку обычного агента без обязательного handoff из F2.

### F4 · HIGH · Доказательство writer outputs не связано с проверенной дельтой исходников

**Контракт.** AR-05/06, AR-09 в части происхождения файлов, O 123–135 и 264–276, 2.1–2.3. Утверждённое владение ограничивает импорт. Сверка цепочки операторских коммитов, восстановление checkout и полный контроль Integration остаются за 5.2.

**Код.** `harness/trusted_import.py:135–153,173–193,203–214`, `harness/stage_evidence.py:194–211`, `harness/checks.py:34–48`. Из `source/` извлекается дельта, а из независимого `output/` — файлы для публикации. Проверка ownership применяется только к первой группе. Integration интерпретирует логические пути второй как пути в дереве Git. При этом подготовка требует отсутствия даже ранее существовавшего owned файла.

**Воспроизведение.** В `ApprovalTests.test_full_sdlc_with_offline_original_handoffs` остановиться сразу после настоящего `start("backend-implementation")`. Сохранить mapping и ownership теста. Подготовить handoff и запустить изолированный Python worker как в `test_writer_delta_uses_retained_checkout_and_checks_all_paths`. Записать только три ожидаемых файла в `/work/output`, не изменять `/work/source`. Передать в `import_outputs` реальный digest capture и тестовый dispatch профиля по образцу `test_restricted_worker.py:431–455`. Получены claims для `backend-changes.txt`, `backend-unit-tests.txt`, `records/backend-check-results.json` и `source_delta={}`, хотя разрешены только `src/backend` и `tests/backend`. В отдельном Backend-плане с tracked `src/backend/owned.py` как `backend-changes` метод `prepare_outputs` отказал с `Expected a fresh artifact path`.

**Последствие.** Файлы, которые впоследствии трактуются как исходники и тесты, могут не иметь проверенного владельца или соответствующего изменения. Реальный импорт подтверждён до staging. Запись в канонический checkout этой пробой не выполнялась. Штатная SDLC-фикстура вручную копирует результаты перед Integration (`test_approvals.py:342–355,435–442`). Отдельный тест дельты меняет стадию generic author в памяти. Вместе они не доказывают согласованность этих двух представлений.

**Минимальное исправление.** Разделить generated reports и source/test bindings. Формировать последние из проверенного снимка `source` с проверкой категории, владельца, пути, операции, режима и содержимого. Для неизменённых файлов брать доказательство стартового дерева. Исключить независимую вторую версию из `output`. До поддержки этого правила запрещать успешную публикацию writer через общий путь. Проверить расхождение байтов и отсутствие дельты на настоящем SDLC-плане.

### F5 · MEDIUM · Packed дочерний ref проходит как точный retention ref

**Контракт.** AR-05/09, O 264–276, 2.2. Историческое чтение опирается на конкретную привязку run и commit.

**Код.** `harness/artifacts.py:170–195`. При отсутствии loose ref обход заканчивается. `for-each-ref` с таким аргументом выбирает и нижележащие имена, а формат вывода опускает имя.

**Воспроизведение.** На disposable Git после успешного `retain` удалить только тестовый `refs/harness/<run>/<sha>`, создать единственный `<ref>/child` с тем же target. С loose ref проверка отказала. После `git pack-refs --all --prune` запрос `git for-each-ref --format='%(refname)' <ref>` показал только имя с `/child`, а `verify_retained(run, sha)` успешно вернулся.

**Последствие.** Потеря требуемой привязки остаётся незамеченной. В пробе child пока удерживает тот же объект от GC, подмена содержимого объекта не показана.

**Минимальное исправление.** Требовать точные refname, object ID и пустой symref в одной проверке, в том числе после упаковки. Проверить отсутствие точного имени при наличии единственного потомка.

### F6 · MEDIUM · Git проверяется для шаблона вместо физического назначения

**Контракт.** AR-06, O 264–276, 2.2. Не использовать занятые или отслеживаемые назначения.

**Код.** `harness/stage_evidence.py:191–211,269–277`, `harness/approval_evidence.py:60–81`, `harness/artifacts.py:239–241`. Проверка индекса применяется к логическому `raw`. Для пути внутри `.harness/artifacts` проверяется файловая система. Аналогичная проверка индекса отсутствует для физических receipts.

**Воспроизведение.** В новом Git с игнорируемой `.harness/` создать generic check с output `report`. Зафиксировать следующий `harness.run_state.uuid4` как `UUID(int=1)` для детерминированной коллизии. Внести в индекс только `attempt_directory(run.id, uuid.hex)/published/report` через `git update-index --add --cacheinfo` с режимом 100644 и blob от `HEAD:.gitignore`, оставив файл отсутствующим на диске. Подтвердить путь через `git ls-files`. Handler записывает `b'new'` с полным корректным claim. Наблюдение — `AdvanceStatus.COMPLETED`, физический файл содержит `b'new'`. Воспроизведена ветка публикации, receipts оценены по коду.

**Последствие.** Публикация создаёт рабочую копию tracked файла с другими байтами. Случайная коллизия UUID маловероятна. Защита должна также покрывать изменения индекса между резервированием и записью.

**Минимальное исправление.** Под lock проверять физическое пространство хранения, например отказывать при tracked entries под `.harness/artifacts` до резервирования и повторно перед публикацией. Сохранить проверки конфликтов логических путей для генерируемых документов.

### F7 · MEDIUM · Потеря runner до запуска сервиса оставляет staging и ожидающий holder

**Контракт.** AR-05, проверка cleanup в 2.1. Это ограничение жизненного цикла доверенного helper. Рабочему процессу оно не даёт полномочий.

**Код.** `harness/restricted_worker.py:339–369,425–443`, `harness/worker_supervisor.py:208–229,315–357`, `harness/tests/test_restricted_worker.py:594–609`. Ветка теста «before» останавливается уже после появления `ready`, до разрешающего байта. Раньше запуска supervisor некому наблюдать pidfd runner. Holder ждёт соединения до общего deadline.

**Воспроизведение.** На disposable `_import_run` подготовить handoff, запустить launcher в fork с timeout 5 секунд. Обернуть `_retain_workspace` и после возврата реального holder передать его PID и каталог родителю, затем завершить дочерний runner через `os._exit(87)` до `Popen(systemd-run)`. Через секунду pidfd показывал живой holder. К deadline он завершился. Каталог с `prompt` и `inputs/original` остался. Открытая попытка сохранила hold. Внешний временный каталог пробы очищен.

**Последствие.** Лишняя копия входов на хосте и helper, ожидающий до истечения timeout. Этот риск частично раскрыт в [launcher report, строки 127–132](worker-isolation-launcher-implementation.md). Запуска worker, выжившего потомка worker или recovery authority у каталога в данной точке нет.

**Минимальное исправление.** До приёма mount FD отслеживать смерть владельца и отмену, ввести ограниченный срок установки связи. Предусмотреть безопасную уборку подтверждённо бесхозного приватного staging. После передачи mount FD сохранять quarantine и ждать доказанной остановки writers. Не удалять данные попытки.

## Что подтверждено и где заканчивается доказательство

**WSL.** Проверены Ubuntu 24.04, kernel `6.6.87.2-microsoft-standard-WSL2`, Bubblewrap `0.9.0-1ubuntu0.3`, systemd `255.4-1ubuntu8.18`. SHA-256 четырёх host binaries совпали с `restricted_worker.py:28–33`, Linux ELF OpenCode 1.19.6 — с pin `aab0a58c…e36d1173`. Утверждение об отсутствии Bubblewrap в `tasks.md:38–42` устарело. Ранний [runtime report](worker-isolation-runtime-qualification.md) фиксировал доступный AF_VSOCK без фильтра. В текущем [launcher](worker-isolation-launcher-implementation.md) перепроверены отказы для socket и socketpair с VSOCK, PACKET и NETLINK, трёх io_uring операций, host Unix sockets, IP и DNS. Наблюдались отдельные namespaces, нулевые capabilities, отказ nested userns, недоступность путей Windows, Git и runner, сохранение inode, байтов и lock. Это проверка перечисленных каналов. Фильтр не является общим allowlist системных вызовов.

**Containment и импорт.** На тестовом профиле воспроизведены ограничения задач, памяти, CPU, блоков и inode, остановка после потери runner и supervisor и отказ при неизвестном завершении. `worker_supervisor.py:131–205,218–229` удерживает mount до опустошения cgroup и читает по directory FD, проверяя устройство, владельца, тип, число ссылок, режим, размер и изменение файла. `artifacts.py:67–104` публикует через fresh link и fsync. Сработали отказы для symlink, hardlink, FIFO, alias, sparse, extra и partial outputs, подмены при публикации. Подтверждено сохранение частичных данных и отсутствие успеха по одной quarantine, staging или подложенной QA-паре. [Trusted import report](worker-isolation-trusted-import.md) правильно ограничивает сохранность tmpfs при потере самого holder или хоста. Эти проверки не гарантируют устойчивость к произвольному процессу с правами доверенного runner.

**Транзакция и оригиналы.** Дополнительно после полного checkpoint двух файлов установлен временный SQLite trigger `BEFORE INSERT ON history WHEN NEW.kind='run_completed'` с `RAISE(ABORT,'inject')` на тестовой connection. После отказа `finish` и открытия заново получены `in_progress`, активный hold, пустой `producer_records`, `complete=False`. В файле A была ссылка на `stale.txt`. Перенос B из публикации и размещение его точных байтов по этой ссылке не позволили recovery. Возврат B на зарезервированный путь позволил завершить попытку. Это подтверждает откат outcome вместе с активацией (`run_state.py:288–294,872–886`) и приоритет явной привязки. Пройдены отдельные проверки pending receipts, несовпадающих байтов, оригиналов разных запусков и чтения после Git GC. Поиск и отображение устаревших ссылок в feedback остаются за 4.2.

**OpenCode.** Воспроизведён [fake-provider E2E](worker-isolation-fake-provider-e2e.md) с настоящим ELF, отдельными cgroups preflight и run, общей конфигурацией синтетических ролей, нулём обращений при preflight и тремя запросами при успехе (title и два author). Инструмент записи создал оба файла. Проверку чтения оригинала выполняет fixture driver (`fixtures/fake_provider.py:142–151`), в запросе модель получает путь. Синтетический refresh выполняет тот же driver (строки 165–171). Проверено отсутствие canary в проверяемых потоках и сохранённых файлах. Это не проверка встроенного OAuth или изоляции секрета от процессов внутри worker.

Для рабочего `opencode.jsonc` (blob `a52d87e84c8cc2d888b32b668c95215059def084`) отдельно проверены effective deny для edit, bash, task у трёх primary reviewers. В fake E2E проверен набор tools синтетического reviewer. Полный diff от HEAD также меняет режимы ролей, глобальные permissions и variant code-reviewer с high на medium. Рассуждение о трёх правках bash в отчёте относится к промежуточной версии. Нативный preflight реальных ролей и запуск с синтетическими ролями не доказывают эквивалентность live-конфигурации.

**Обычные точки входа.** `attempt_artifacts.py:148–155` возвращает `None` и `False`. `orchestration.py:137–138` и `run_state.py:752–759` блокируют supervised agent, в том числе при самодекларации полномочий. Unrestricted fallback из supervised advance не установлен. Самостоятельный `OpenCodeAdapter` по умолчанию использует обычный process runner (`opencode.py:264–268`). CLI создаёт именно такой adapter (`__main__.py:101–104`). В E2E тестовый код вручную формирует sandbox paths, связывает worker и adapter, вызывает приватный dispatch и seal и подменяет обе проверки (`test_fake_provider_e2e.py:107–180,205–211`). Обычный orchestration передаёт пути относительно корня проекта и вызывает `_seal_agent()` без worker (`orchestration.py:170–180,205–209,246–274`). Простое открытие допуска небезопасно.

## Остаток 2.1 и условия повторной приёмки

1. Исправить F1 и F7, проверить границу до readiness, после разрешения запуска и при отмене с реальным prompt и handoff. Повторить негативные пробы на том же профиле.
2. Подтвердить положительный и отрицательный путь реального writer на сохранённом SDLC-плане (F4). Связать способ передачи, идентичность запуска и capture с долговечным доказательством (F2). Проверить невозможность восстановления при потере любой обязательной части.
3. Зафиксировать воспроизводимый состав проверенного offline-профиля и входов. В тестах часть digest вычисляется из текущих fixture-файлов и временных путей (`test_restricted_worker.py:45–65`, `test_fake_provider_e2e.py:41–49`). Это пригодно для проверки дрейфа после подготовки. Доверенное происхождение production profile из этого не следует. Предпосылки OpenCode и provider capabilities документированы. Перепроверить независимым review исправленные 2.1–2.3 до смены статуса.
4. **Отдельно до live dispatch** нужны утверждение владельца credentials и архитектурное согласование точного профиля, проверка штатного маршрута CLI/Python через restricted runner, preflight и run под одной effective policy, scoped OpenAI OAuth с refresh/revocation и DeepSeek API, контролируемый egress, ограничения plugins и защита секретов. Нужен независимый verifier по доменам эффектов с сохранением hold при неопределённости. Семантика наблюдений и retry относится к 3.1–3.3. Подтверждение локальной остановки не устанавливает финальность удалённой операции.

## Повторённые проверки

**29/29** выбранных штатных тестов без skipped. Из них 10 проверок worker и fake-provider, 18 проверок artifacts, recovery, receipts и launcher, одна проверка effective reviewer permissions. Дополнительные пробы F1–F7 и отказ SQLite в этот счёт не входят. Результат 209/209 из ранее опубликованного отчёта не переизмерялся. Строгая проверка данного change через OpenSpec прошла. Общий `git diff --check` сообщает о CRLF в `.gitignore`, `AGENTS.md` и `harness/workflows/sdlc.md`. При сравнении без CR на концах строк в этих файлах содержательных изменений нет.

Команды для первых 28 тестов из корня на указанной WSL, без реальных credentials и внешнего provider.

```bash
export TMPDIR=/dev/shm
R=harness.tests.test_restricted_worker.RestrictedWorkerTest
F=harness.tests.test_fake_provider_e2e.FakeProviderE2ETest
A=harness.tests.test_approvals.ApprovalTests
O=harness.tests.test_orchestration.OrchestrationTests
python3.12 -B -m unittest -v \
  $R.test_read_only_inputs_and_protected_state_denials \
  $R.test_offline_network_and_alternate_socket_interfaces \
  $R.test_runner_sigkill_before_and_after_readiness \
  $R.test_runner_or_supervisor_sigkill_before_capture_preserves_quarantined_bytes \
  $R.test_real_workspace_group_publishes_and_recovers_only_from_the_existing_seal \
  $R.test_writer_delta_uses_retained_checkout_and_checks_all_paths \
  $R.test_partial_extra_link_alias_special_mode_and_sparse_outputs_do_not_publish \
  $F.test_native_opencode_output_group_seals_and_activates_atomically \
  $F.test_native_reviewer_permissions_and_test_token_refresh \
  $F.test_unknown_termination_refuses_import_and_success_recovery
python3.12 -B -m unittest -v \
  harness.tests.test_stage2 \
  $A.test_interrupted_receipt_publication_reuses_complete_receipts_and_preserves_conflicts \
  $A.test_failed_final_sqlite_commit_keeps_decision_pending_until_explicit_reconciliation \
  $O.test_recovery_requires_a_saved_trusted_gate_pass_and_rechecks_its_artifacts \
  $R.test_cgroup_task_memory_and_cpu_enforcement \
  $R.test_profile_runtime_and_input_mismatch_refuse_before_start \
  $R.test_workspace_byte_and_inode_exhaustion \
  $R.test_import_interruption_and_orphaned_capture_cannot_recover_without_seal
```

Для 29-й проверки `harness.tests.test_reviewer.ReviewerPermissionsTests` внутри одноразового процесса теста путь `shutil.which("opencode")` указывал на проверенный ELF из `test_restricted_worker.OPEN`. Перед командами `--version` и `agent list` добавлен `/usr/bin/unshare -Urn`. Сохранены изолированные HOME/XDG теста. Полный suite, live dispatch, real-provider E2E и архивирование не запускались.

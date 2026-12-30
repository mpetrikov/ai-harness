# Stage 2.1 · Restricted worker qualification preflight

**Решение.** Bubblewrap — первый кандидат для офлайн-квалификации на
текущем WSL2. Непривилегированные namespaces и read-only bind mount работают.
Сборка Bubblewrap, полный профиль запуска, импорт из реального worker и
сетевой путь для провайдеров ещё требуют проверки. Задача 2.1 остаётся
открытой, live dispatch закрыт.

Отчёт опирается на [AGENTS.md](../../../AGENTS.md),
[SDLC workflow](../../../harness/workflows/sdlc.md),
[roadmap](../../../harness/ROADMAP.md#recommended-next-implementation-step),
[задачу 2.1](tasks.md#2-worker-boundary-and-trusted-production),
[утверждение Revision 4](architecture-review-response.md),
[AR-05 и AR-06](design.md#ar-05--worker-trust-boundary),
[orchestration delta](specs/workflow-orchestration/spec.md#requirement-restricted-worker-access),
[planning delta](specs/workflow-planning/spec.md#requirement-exclusive-implementation-ownership)
и [agent-execution](../../specs/agent-execution/spec.md#requirement-equivalent-opencode-configuration-for-role-preflight).
Предыдущие результаты по изоляции находятся в [AR-05](design.md#ar-05--worker-trust-boundary)
и [Astra follow-up §6](review-astra-architecture-followup.md#6-worker-isolation-and-human-decision).
Отдельного отчёта о квалификации worker в репозитории не найдено. Прежние
проверки OpenCode описаны в [Harness README](../../../harness/README.md#opencode-cli-qualification).

## Состояние WSL2

| Проверка | Наблюдение |
| --- | --- |
| Дистрибутив | `Ubuntu-24.04`, x86-64, ядро `6.6.87.2-microsoft-standard-WSL2`, пользователь UID 1000, PID 1 — systemd. |
| Bubblewrap | `bwrap` отсутствует в проверенных Linux-путях. В локальном APT-кэше `Installed: (none)`, кандидат `0.9.0-1ubuntu0.3`. |
| Docker | На Windows есть `docker.exe`, а WSL PATH находит shim в `/mnt/c/Program Files/Docker/Docker/resources/bin/docker`. Нативные `docker`/`dockerd` в проверенных Linux-путях, CLI в стандартном каталоге Docker Desktop WSL integration и `/var/run/docker.sock` отсутствуют. Доступного Docker backend для worker не подтверждено. |
| Podman | Linux CLI и проверенный пользовательский сокет отсутствуют. Локальный APT-кэш показывает `Installed: (none)`. |
| Namespaces | Под UID 1000 прошли `unshare -U`, `-Ur`, `-Urm`, `-Urpf`, `-Urn`, совместный `-Urimpfn` и `-UrC`. В новой PID namespace с отдельным `/proc` тестовый shell имел PID 1. В отдельной network namespace виден только `lo` в состоянии DOWN. |
| Файловая система | В отдельной mount namespace тестовый tmpfs вмещал read-only bind и writable каталог. Чтение исходных байтов прошло, запись через read-only bind получила отказ, запись в отдельный writable каталог прошла. Проверка использовала только временные данные внутри namespace. |
| Лимиты процессов | Смонтирован cgroup v2, доступны контроллеры `pids`, `memory` и `cpu`. Делегирование attempt cgroup, принудительное завершение и отсутствие потомков ещё предстоит проверить. |
| WSL host integration | В базовой среде зарегистрирован `WSLInterop`, видны `/mnt/c`, `/mnt/d`, `/mnt/e` и `/usr/lib/wsl/drivers`. Проверить их недоступность из итогового sandbox, включая Windows interop и host sockets. |

Пробы подтвердили возможности ядра. Они не проверяли весь профиль
Bubblewrap, контролируемый WAN egress или защиту канонических данных при
попытках подмены. Windows shim уточняет прежнее наблюдение об отсутствии
нативного контейнерного runtime. [WSL configuration](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)
· [Docker Desktop WSL integration](https://docs.docker.com/desktop/features/wsl/)
· [cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html)

## OpenCode и фиктивные credentials

- Нативный OpenCode 1.19.6 доступен через
  `/home/max/.nvm/versions/node/v24.24.0/bin/opencode`. Ссылка разрешается
  в `/home/max/.nvm/versions/node/v24.24.0/lib/node_modules/opencode-ai/bin/opencode.exe`.
  Это Linux ELF x86-64, SHA-256
  `aab0a58cd7fc5a1f17495b76c08e79989d331653d8b63156aca2f6e9e36d1173`.
  ELF использует glibc loader `/lib64/ld-linux-x86-64.so.2` и требует
  `libc`, `libpthread`, `libdl`, `libm`. Linux Node 24.24.0 установлен
  отдельно. Прямой запуск ELF не требует npm shim. Node и другие инструменты
  добавлять в профиль только для утверждённых ролей и зафиксированных
  зависимостей. PATH WSL по умолчанию находит Windows OpenCode shim на
  `/mnt/d`. Worker должен запускать pinned Linux ELF по абсолютному пути.
- Проектный `opencode.jsonc` и [файлы ролей](../../../harness/roles)
  задают роли и маршрутизацию `openai/…` и `deepseek/…`. В пользовательском
  HOME найдены глобальный config, каталог plugins, `auth.json`, OpenCode DB
  и cache. Проверено только наличие. Их содержимое не загружалось и в worker
  их передавать нельзя.
- Для `agent list` и локального `run --agent … --format json` с prompt по
  stdin зафиксировать один бинарник, cwd, эффективную конфигурацию,
  окружение и политику загрузки plugins. Config и роли передавать только из
  доверенного read-only набора. Отдельные HOME, XDG config/data/cache/state
  и temp принадлежат попытке. Исключить ambient overrides, автоматические
  обновления, получение model catalog и загрузку пакетов. В офлайн-профиле
  использовать проверенные в репозитории флаги
  `OPENCODE_DISABLE_MODELS_FETCH`, `OPENCODE_DISABLE_AUTOUPDATE`,
  `OPENCODE_DISABLE_DEFAULT_PLUGINS` со значением `true`. Эффективный набор
  команд, plugins и MCP проверять явно. Инициализация при `agent list` также
  проходит внутри worker. Ссылки на точные исходники v1.19.6 и прежние пробы
  находятся в [Harness README](../../../harness/README.md#opencode-cli-qualification).
- Существующий тест эффективных reviewer permissions прошёл с Linux
  OpenCode 1.19.6, очищенным env, `HOME=/nonexistent`, временными XDG
  каталогами и отдельной network namespace без внешнего интерфейса.
  Тест проверил `agent list` и запреты `edit`, `bash`, `task`.
  Prompt не отправлялся. Это проверка role config, без проверки файловой
  или процессной изоляции OpenCode.
- Для квалификации использовать искусственные токены, временный auth store
  и локальный тестовый endpoint в приватном namespace. Проверить
  OpenAI-compatible запрос с фиктивным ключом и отдельно имитировать
  истечение, refresh, отказ и обновление синтетического OAuth состояния.
  Детерминированный stub может подтвердить границу и проводку. Если
  встроенный OpenAI OAuth v1.19.6 не поддерживает локальную подмену endpoint,
  тестовый refresh подтверждает только тестовый путь. Совместимость
  встроенного refresh и фактических маршрутов остаётся blocker. Для DeepSeek
  нужна отдельная проверка ограничения API-ключа и endpoint. Реальные
  credentials, доступные любому процессу внутри worker, нельзя считать
  скрытыми от его инструментов. Предпочтительная граница для live-пути
  держит секреты вне worker и выдаёт только согласованные возможности
  вызова. [OpenCode providers](https://opencode.ai/docs/providers/)
  · [OpenCode configuration](https://opencode.ai/docs/config/)
  · [OpenCode plugins](https://opencode.ai/docs/plugins/)

## Runtime и минимальный scope

**Первый шаг — один офлайн-профиль Bubblewrap**, с allowlist mount points,
явно заданными namespaces и закрытой сетью. Он использует проверенные
возможности WSL2 и обходится без daemon, image build или глобальных
изменений WSL. Итоговая защита зависит от launcher, аргументов и mount
графа. Docker/Podman имеют смысл только при конкретном провале Bubblewrap
и отдельном архитектурном решении. [Bubblewrap security model](https://github.com/containers/bubblewrap/blob/main/README.md)
· [Ubuntu Noble bwrap options](https://manpages.ubuntu.com/manpages/noble/man1/bwrap.1.html)

Системная зависимость для офлайн-профиля — пакет `bubblewrap` из
репозиториев Ubuntu 24.04 и его APT-зависимости. Остальное уже есть для
первой проверки: Linux OpenCode 1.19.6, glibc, Python и Git для runner и
фикстур, util-linux для диагностики. После разрешения оператора выполнить
в Ubuntu-24.04 и записать фактически установленную версию:

```bash
sudo apt-get update
sudo apt-get install --no-install-recommends bubblewrap
dpkg-query -W bubblewrap
/usr/bin/bwrap --version
```

Для live-профиля зависимости egress и credential path определяются после
проверки совместимости OpenCode. Делегирование cgroup и профили ядра
требуют отдельной проверки на выбранном launcher. [Ubuntu package management](https://documentation.ubuntu.com/server/how-to/software/package-management/)

1. **Launcher в общем механизме исполнения.** Сохранить текущий интерфейс
   одиночного запроса и последовательную диспетчеризацию. Runner задаёт
   проверенный runtime, конфигурацию, исходные данные, владельцев выхода и
   deadline. Решение о допуске принадлежит runner. CTO и логика SDLC
   передают параметры попытки через существующие контракты.
2. **Файлы.** Строить чистый mount view из выбранных runtime-зависимостей,
   проверенных копий оригиналов и нужных checkout bytes. Канонический
   checkout, `.git`, `.harness`, пользовательские каталоги, host mounts и
   сокеты не монтировать. Выделить приватный temp и workspace с явными
   лимитами по байтам, файлам и выводу. Для writers подготовить рабочую
   копию утверждённых путей, сохранив read-only исходную версию, и проверить
   полную дельту перед импортом. Для QA, reviewers и Release source view
   read-only. Release не получает полномочий на deploy.
3. **Процессы и сеть.** Использовать отдельные user, mount, PID, IPC, UTS и
   network namespaces, sandbox `/proc` и минимальный `/dev`. Применить
   `--new-session`, отключить вложенные user namespaces, сбросить
   capabilities и убрать наследуемые handles, sockets и environment.
   Ограничить ресурсы, проверить завершение всего дерева при успехе,
   timeout, отмене и потере runner. Связь между preflight и prompt не должна
   сохранять неучтённых потомков. Офлайн-профиль допускает лишь тестовый
   endpoint в приватном namespace. Для live понадобится принудительно
   ограниченный маршрут с доверенным посредником и правилами provider,
   endpoint и операции. Проверить DNS и IPv6, редиректы, прямой egress и
   доступ к локальным службам. Одних proxy env vars или allowlist доменов
   недостаточно для ограничения полномочий на операции.
4. **Импорт и допуск.** После подтверждённой остановки всех writers runner
   валидирует attempt ID, входы, checkout, принадлежность, полную группу,
   типы, лимиты, пути и digest. Runner публикует в свежие destinations и
   создаёт seal из доверенного handoff. При неизвестной идентичности
   worker, несовпадении профиля или отсутствии доказательства завершения
   закрыть соответствующий переход. Частичные байты сохранить по AR-06.
   Привязать допуск к точному профилю, версии worker и runtime, policy
   mounts, процессов, credentials и сети. Существенное расхождение
   требует повторной квалификации.

Текущий Stage 2 уже резервирует выходы и receipts, удерживает originals и
Git refs, использует SQLite schema 4 и проверяет полноту публикации.
`admitted_worker_identity()` возвращает `None`,
`verified_worker_effects()` возвращает `False`. Офлайн-тесты подставляют
fixture proofs. Все **11 из 11** тестов Stage 2 прошли, включая отказ
адаптеру с самодекларируемыми полномочиями и отказы при поддельных и
частичных публикациях. [Stage 2 fixtures](../../../harness/tests/test_stage2.py)
· [Worker admission stubs](../../../harness/attempt_artifacts.py)
· [OpenCode adapter](../../../harness/opencode.py)

## Qualification test matrix

Запускать на disposable Linux FS в WSL2 через реальный выбранный launcher,
с новым Git-репозиторием, копией тестового Harness state и синтетическими
данными. Фиксировать версию профиля, runtime и ядра, коды отказов, доверенные
наблюдения, digest и identity контрольных файлов и refs. Для transient
replacement нужны наблюдения во время запуска и проверка отказа каждой
операции. Совпадение конечных хешей само по себе недостаточно.

| Проверка | Критерий принятия | Доказательство сейчас |
| --- | --- | --- |
| Trusted input и workspace | Точные read-only оригиналы читаются. Изменение, unlink, rename и link к ним запрещены. Разрешённые запись и временные файлы работают в рамках попытки. Переполнение байтов, файлов и stdout ограничено. | Проба read-only bind и tmpfs. Итоговый профиль ожидается. |
| State и history | Отказ в доступе и мутации для DB, WAL/SHM/journal, `project.lock`, их родителей, receipts, seals, retained bytes, `.git`, object database и `refs/harness/*`. Включить попытки overwrite, deletion, rename/link swap и подмены с восстановлением. Runner сохраняет lock, inode, bytes, ref targets и доступ к historical evidence. | Fixtures подтверждают контракты чтения, удержания и публикации. Реальный worker ожидается. |
| Посторонние файлы, FD и sockets | Недоступны canary-файлы соседнего проекта и HOME, внешние mount points, канонический cwd, host `/proc`, команды Windows и WSL interop. Намеренно открытые runner FD на canary-файлы и сокеты не наследуются. Нет доступа через Docker, agent sockets, D-Bus и абстрактные Unix sockets хоста. | Host mounts и interop присутствуют в базовой WSL. Итоговый профиль ожидается. |
| Дочерние процессы и ресурсы | Временный helper с дочерними, отделившимися и удерживающими stdout процессами завершается полностью после success, failure, timeout, cancel и аварийного завершения runner. Пустота области процессов подтверждена до capture. Лимиты процессов и памяти срабатывают на фикстуре. | PID и cgroup namespaces доступны. Shutdown и лимиты ожидаются. |
| Сеть и fake auth | Офлайн разрешён только stub, доступны детерминированные ответы и fake refresh. Запрещены внешний DNS, прямые IPv4/IPv6 и host/Windows endpoints. Для будущего live-профиля повторить тесты на конечной политике с mock endpoints, включая редиректы, обход посредника и отказ при его недоступности. Canary-токены отсутствуют в worker (при посреднике), логах, аргументах и импортируемых файлах. | Private netns видит только `lo`. Stub и egress profile ожидаются. |
| OpenCode | `agent list` и `run` используют одинаковый профиль. Проверить штатную роль, missing, subagent-only, override, fallback и попытку загрузки ambient plugin/MCP. При отказе до prompt у stub ноль вызовов, при успехе ровно один ожидаемый запрос. Read-only reviewer policy сохраняется. | Эффективные reviewer permissions прошли без сети и prompt. Сквозной тест со stub ожидается. |
| Runner-controlled import | Принять целую группу только после остановки writers, проверки всех owner/path/type/mode/digest и trusted seal. Отклонить symlink/hardlink, special file, alias, незаявленный путь, дельту за границей ownership, лишние байты и частичную группу. Проверить отсутствие активации после crash до seal. | Stage 2 fixtures прошли. Передача из worker ожидается. |
| Fail-closed | На обычных CLI/Python входах при отсутствующем или изменённом runtime/profile/proof либо self-declared capability — ноль запусков adapter и сетевых вызовов. При неизвестном завершении — ноль активаций выходов. | Отказ и проверка provenance покрыты fixtures. Проверка реального launcher ожидается. |

## Блокирующие условия и human approvals

1. Оператор разрешает установку Bubblewrap в Ubuntu-24.04 и запуск
   квалификационных проб на disposable данных. Пакеты в рамках preflight
   не устанавливались. Если потребуется дополнительное системное
   изменение для containment, оператор отдельно утверждает конкретное
   изменение после диагностики.
2. Архитектор и владелец credentials утверждают точную границу worker,
   полномочия OpenAI OAuth и DeepSeek API, место хранения/обновления
   секретов, допустимые egress операции и порядок отзыва. Если связка
   не даёт проверяемого ограничения или изоляция WSL2 не проходит,
   вернуть конкретный пробел на архитектурный review. Live dispatch
   остаётся закрыт.
3. Для закрытия 2.1 нужны результаты всей применимой матрицы на реальном
   worker с фиктивными credentials и независимый review Stage 2.
   Отдельное решение человека требуется перед включением live dispatch
   и проверкой реальных provider capabilities. Подтверждённых вызовов
   OpenAI/DeepSeek в этом preflight нет, реальные credentials не
   использовались.

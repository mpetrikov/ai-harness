# Stage 2 · Независимое follow-up ревью Block D

**PASS — Stage 2 offline acceptance.** N1 закрыт; F6 и R3 закрыты полностью
в пределах утверждённого offline-контракта Revision 4. Новых блокирующих
замечаний в проверенном срезе нет. Tasks 2.1 (offline qualification), 2.2
и 2.3 принимаются. Stage 3 готов к следующей отдельной offline-операции;
в данной операции его реализация не начата. Production worker admission и
live dispatch остаются **BLOCKED**.

## Срез проверки

Сопоставлены [handoff](handoff.md), [утверждение Revision 4](architecture-review-response.md),
[AR-05](design.md#ar-05--worker-trust-boundary), [AR-06](design.md#ar-06--one-proof-of-production-and-recovery),
[delta spec](specs/workflow-orchestration/spec.md), [предыдущее независимое ревью](review-stage-2-final.md)
и [Block D](review-stage-2-fixes-d.md). Проверен текущий незакоммиченный
срез поверх `1678157a1d2cd604e2fe224c47cd06bac9405d26`, а не только отчёт
реализации. Staged diff пуст. Прежде чем обновлять tracking, совпали
fingerprint шести файлов Block D и fingerprint 45 изменённых/новых файлов
рабочего дерева:

```text
Block D: 289dbee9faece1b3981dd7bce583739a9e288c9e5bb4f1fd7c2ef89a03c409d3
Tree:    0b6d658beeb76122f4227a7fbe4f015ebe20d83f85596c57fdbdf5964c62f0ce
```

Утверждённые proposal, design, architecture approval и specs не менялись.

## Вердикты

| Пункт | Verdict | Независимое основание |
| --- | --- | --- |
| N1 | RESOLVED | Nested Git index выявляется до записи, активации, recovery и нового использования. Нет новой активации при конфликте. |
| F6 | RESOLVED | Логические templates проверяются при reservation, физическое пространство при каждой публикации и текущем использовании. |
| R3 | RESOLVED | Общий publisher не допускает indexed intent, blob и capture manifest; ранее записанное сохраняется, новая активация и recovery блокируются. |
| F1–F5, F7, R1, R2 | RESOLVED (retained) | Основания предыдущего независимого ревью сохраняются; повторный полный offline suite прошёл. |
| Task 2.1 · offline implementation and qualification | PASS | Реальные restricted worker, WSL2 containment, offline native OpenCode и fake-provider E2E проверены; production admission отдельно закрыт. |
| Task 2.2 | PASS | Проверено соблюдение reservation, originals/retention, отсутствия alias/index collision, historical reads и сохранения частичных байтов. |
| Task 2.3 | PASS | Повторно проверены seal, status/effect proof, полная публикация, refusal и recovery без replay. |
| Stage 2 overall offline acceptance | PASS | Все три offline задачи приняты. |
| Production worker admission / live dispatch | BLOCKED | По-прежнему необходимы отдельные live profile, credentials, egress, эффекты и разрешения владельца. |
| Readiness for Stage 3 offline | READY | Зависимости Stages 1–2 приняты; Stage 3 не начат. |

## N1 · Проверка единого контракта

- [Destination check](../../../harness/artifacts.py) ищет ближайшую
  `.git` запись вверх от корня проекта, подтверждает checkout Git и
  обращается к его индексу с literal checkout-relative pathspec. Отказ
  покрывает совпадение, tracked ancestor и tracked descendant. Ошибка
  чтения metadata/index не трактуется как отсутствие Git; настоящий
  non-Git root допускается.
- [Stage evidence](../../../harness/stage_evidence.py) и
  [approval evidence](../../../harness/approval_evidence.py) используют
  общий destination check при reservation; физические paths проверяются
  дополнительно при publication. Проверка всей `.harness/artifacts`
  области сохраняет ранее принятый контракт. Логический template не
  переоценивается при reuse уже правомерно committed writer source.
- [Restricted launcher](../../../harness/restricted_worker.py) и
  [holder](../../../harness/worker_supervisor.py) используют общий publisher
  для intent и каждого файла capture. Проверка quarantine identity
  сохраняется. Тесты вводят index-only коллизии перед write в standalone
  и nested Git, подтверждают отсутствующий конфликтующий лист, сохранённые
  предыдущие байты, отсутствие producer и сохранённый hold.
- [Run state](../../../harness/run_state.py) проверяет physical namespace
  при completion, recovery и receipt reconciliation. Проверка saved
  production/approval вновь блокирует актуальное использование. Повторный
  тест collision after seal подтвердил refusal на finish и recovery,
  сохранённый hold, отсутствие producer, recovery после удаления index
  entry, refusal при повторном добавлении entry и доступные historical
  inspect и original output read.

В дополнение к штатным тестам выполнены 10 отдельностоящих disposable
проб, не включённых в счётчик unittest. В восьми пробах проверены
generic direct publication без Git, nested exact/ancestor/descendant
index-only collisions, literal wildcard в имени каталога и unrelated
sibling, linked worktree с `.git`-файлом, недействительный Git marker,
отказ logical direct publisher с сохранением соседних данных. Для
nested index-only cases байты индекса до и после совпали. Ещё две пробы
создали реальные generic run с успешной approval receipt либо
deterministic gate, добавили родительскую index-only запись для уже
выданного evidence, затем вызвали advance зависимой стадии: BLOCKED,
0 calls dependent handler и adapter, сохранённый успешный исторический
record и байты. Никакая новая активация не произошла.

Ограничение остаётся тем же, что в Block D: проектный lock сериализует
Harness, а не произвольный внешний Git процесс с полномочиями runner.
Проверка Git index и file install не составляют общей атомарной
транзакции. Поздняя коллизия до completion/recovery/reuse блокирует
актуальную активацию, не уничтожая доказательства. Это не доказательство
изоляции от иных same-user runner processes.

## Независимая верификация

WSL2, Python 3.12, Bubblewrap и user systemd; pinned OpenCode 1.19.6 Linux
ELF с SHA-256 `aab0a58cd7fc5a1f17495b76c08e79989d331653d8b63156aca2f6e9e36d1173`.
Реальный бинарник скопирован в одноразовый HOME с временными XDG
config/data/cache/state, очищенным окружением и `TMPDIR=/dev/shm`.
Standalone effective permissions проверены через `unshare -Urn`.
Все provider requests внутри native E2E направлялись только на fixture
endpoint с синтетическими credentials; реальные provider credentials,
live endpoints и внешние calls не использовались. Cleanup ограничен
одноразовыми allocations и предусмотренными launcher safeguards.

| Проверка | Наблюдаемый результат |
| --- | --- |
| Stage 2 tests, два N1 worker tests и effective reviewer permissions | 20 passed, 0 skips, 7.925 s |
| Независимые disposable probes | 10/10 PASS, включая linked checkout и current-use refusal |
| Полный offline unittest discovery | 229 passed, 0 skips, 383.559 s |
| Native fake-provider E2E (в полном suite) | 8/8 PASS |
| Stage 2 и restricted worker (в полном suite) | 17 и 31 PASS соответственно |
| OpenSpec strict all | 5/5 PASS |
| Scoped tracked/untracked whitespace checks | PASS |
| Approved artifacts diff, staged diff | Empty |

Общий `git diff --check` выявил уже существующие CRLF-only изменения
в `.gitignore` и `harness/workflows/sdlc.md`; сравнение с
`--ignore-space-at-eol` не показало содержательных изменений этих файлов.
Они не исправлялись в review-only операции.

## Следующий шаг и границы

Обновлены [tasks](tasks.md), [handoff](handoff.md) и [ROADMAP](../../../harness/ROADMAP.md).
Изменены только tracking и этот независимый отчёт, не исходный код,
тесты или нормативные артефакты. 5/18 задач приняты; Stage 2 offline 3/3.
Task 3.1 — следующий отдельный implementation блок. Live qualification
не завершена: [admission и effect verifier](../../../harness/attempt_artifacts.py)
по-прежнему `None` и `False`. Никаких commits, push, archive, Stage 3
implementation или real provider dispatch.

# Stage 2.1.E · Runner-controlled artifact import

The offline restricted worker can hand a completed output group to the
runner. The runner uses the Stage 2.2 attempt reservation and the Stage 2.3
publication record and outcome transaction. Task 2.1 remains open.
Production admission and live dispatch are closed.

## Capture and publication

1. Under the project lock, the runner reserves a fresh attempt and binds the
   handoff to that attempt, the admitted profile, verified input bytes and
   the recorded checkout. It reads retained original bytes through the
   existing originals index. For a writer it materializes the owned subset
   of the verified Git tree. The worker writes to `/work/output` and, for a
   writer, `/work/source`. Canonical paths remain outside its mount view.
2. The trusted supervisor hands a descriptor for the bounded workspace tmpfs
   to a trusted holder outside the worker cgroup. This happens before it
   accepts launch authorization. The holder retains the mount across
   supervisor or runner death and waits for the unique unit's cgroup to
   empty before reading output. The socket and descriptor are absent from
   the worker view. The worker receives a fresh workspace and an explicit
   umask.
3. The holder opens entries relative to directory descriptors. It checks
   types, mount identity, ownership, link count, modes, aliases, inode count,
   logical size and file identity across reads. It copies bounded bytes to
   fresh, read-only blob names in runner-owned attempt quarantine. Invalid
   entries leave diagnostics and any safely captured partial bytes. An
   interrupted attempt can leave an intent, a partial quarantine, or a
   complete quarantine. Each remains available for reconciliation.
4. The live launcher accepts a capture only after it verifies worker
   completion and cgroup closure. The runner checks that completion against
   the prepared handoff, rechecks the original inputs and checkout, checks
   the complete declared file group and compares the source tree against the
   owned start tree. It checks each add, edit, delete and mode and rejects
   an unowned change even beside a valid change.
5. The runner imports verified bytes to fresh attempt staging and uses the
   existing publisher. The SQLite publication record binds the capture and
   source delta alongside the existing attempt, original, checkout and output
   digests. The outcome transaction activates the group. A quarantine or
   loose staging file grants no recovery authority. Recovery of a sealed
   ordinary agent attempt still checks the existing effect gate and verifies
   the sealed capture and all published outputs.

The source delta remains attempt evidence. Canonical source application,
operator commit boundaries and writer recovery require the existing writer
authority work. A controlled review still publishes its structured response
through its existing runner-only path.

The detached holder protects against either runner or worker supervisor
death. If the host or the holder itself fails before the copy, the remaining
tmpfs bytes can be lost. Any bytes already written to the quarantine stay
available. When the kernel cannot establish cgroup closure, the holder keeps
the mount and the runner keeps the attempt unresolved. A later independent
review must qualify the retained-mount handoff and the disposable E2E route.

## Verification and regression blockers

The focused suite passed 30 tests across the real launcher and Stage 2
fixtures. The integration tests use the existing offline gate fixture with
a real native worker. The tests cover a complete group, unowned source changes, partial
groups, unexpected paths, aliases, symlinks, hardlinks, FIFO files, invalid
modes, sparse logical size, lost termination proof, capture tampering,
attempt and profile mismatch, and changed original inputs. Real SIGKILL
tests prove that the holder retains disposable bytes after runner or
supervisor loss during execution. Injected interruptions cover import,
publication before seal and outcome after seal. Recovery refuses an
unsealed attempt and a sealed attempt with altered capture bytes.

The final full suite ran 201 tests with pinned Linux OpenCode and
`TMPDIR=/dev/shm`. The three reviewer subtests below were the only
failures. The Stage 1 SQLite test passed in that run. Strict OpenSpec
validation passed all five items. The scoped diff review, whitespace check
for all ten changed files and static parsing of nine Python files passed.

The first focused import-interruption test failed because its injection
assumed a fixed artifact order. The injection now interrupts the second
write and checks the actual first file. An earlier full run overlapped with
edits to the import interface and loaded mixed module versions. It ran 200
tests, reported 14 missing-`expected_capture` errors and the three
reviewer failures. The final full run used stable implementation files.

Reproduce from the repository root in the qualified WSL2 environment with
the pinned Linux tools on `PATH`.

```bash
python3.12 -B -m unittest harness.tests.test_restricted_worker harness.tests.test_stage2 -v
TMPDIR=/dev/shm python3.12 -B -m unittest discover
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
```

### Reviewer permissions

The existing test looks for `(all)` for each reviewer and later expects a
blanket bash denial. Pinned Linux OpenCode 1.19.6 listed the working
configuration's three reviewers as `primary`. The test failed at the mode
assertion for all three. The working configuration also allows selected Git
commands. With the `HEAD` config in a separate disposable fixture, the same
binary listed all three as `all` and the assertions passed. This is a
configuration and test-contract disagreement outside this change.
[Reviewer test](../../../harness/tests/test_reviewer.py)
· [Working configuration](../../../opencode.jsonc)

### Stage 1 SQLite file-set assertion

The test reads the saved plan with a SQLite connection context manager.
That context commits or rolls back. It leaves the connection open. The test
later rebinds the connection variable. In a diagnostic run, forcing
`gc.collect()` between the test's file-set snapshot and `advance()` removed
`runs.sqlite3-wal` and `runs.sqlite3-shm` and reproduced the assertion.
The observed file set changed before `advance()` entered. A disposable
control closed the initial connection explicitly and passed at the same
boundary. The test's connection lifetime is an independent test-fixture
blocker. The original test and assertions were used for the full suite.
[Stage 1 test](../../../harness/tests/test_stage1.py)

## Changed files

- Workspace retention and capture in [restricted_worker.py](../../../harness/restricted_worker.py)
  and [worker_supervisor.py](../../../harness/worker_supervisor.py).
- Import and bounded reads in [trusted_import.py](../../../harness/trusted_import.py)
  and [attempt_artifacts.py](../../../harness/attempt_artifacts.py).
- Publication, seal and recovery checks in [run_state.py](../../../harness/run_state.py),
  [lifecycle.py](../../../harness/lifecycle.py) and [stage_evidence.py](../../../harness/stage_evidence.py).
- Disposable tests in [test_restricted_worker.py](../../../harness/tests/test_restricted_worker.py)
  and [restricted_worker_probe.py](../../../harness/tests/fixtures/restricted_worker_probe.py).

## Fake-provider E2E readiness

The real offline launcher and attempt publisher have a verified file
handoff on disposable fixtures. Fake-provider E2E is pending. It needs an
explicit offline OpenCode dispatch route that supplies the prepared workspace
and maps the role's output paths, the approved fake-provider network profile,
and independent review of the capture and publication boundary. Reconcile
the reviewer policy and the Stage 1 fixture in their own scopes before
using a green full-suite result as acceptance evidence.

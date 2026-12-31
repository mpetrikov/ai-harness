# Task 3.3 implementation report

**Implemented, awaiting independent review.** Stage 3 has three implemented
tasks and zero independent acceptances. The accepted Stage 2 baseline is
`964d5f4e878ff73b48aa4efec9438274ec9a3c4c`.

The [Task 3.3 tracker](tasks.md#3-technical-retry-and-effect-clearance) follows
the approved [Revision 4](design.md), including
[ordered history](design.md#ar-02--derive-state-from-ordered-records) and
[technical retry and effect clearance](design.md#ar-04--technical-retry-and-effect-clearance).
Review it against the requirements for
[recovery](specs/workflow-orchestration/spec.md#requirement-recovery-without-replay),
[authorization](specs/workflow-orchestration/spec.md#requirement-atomic-supervised-authorizations),
[verified effects](specs/workflow-orchestration/spec.md#requirement-verified-execution-effects-and-project-holds),
and [retry safety](specs/workflow-orchestration/spec.md#requirement-supervised-technical-retry).

## Implementation

- The same-slot retry uses the saved authorization once, when the fresh start
  commits. Immediately before recording dispatch, the runner rechecks
  transitive gates, input bytes, producer links, retained originals, reused
  outputs, and the recorded checkout. A late refusal after the claim leaves
  the named start interrupted. A later advance cannot reclaim the receipt.
- `RunStore.resolve_interrupted` uses the existing sealed checkpoint
  verification for recovery. Recovery records the original outcome once.
  An operator can also stop the named attempt. A stop commits the outcome
  and any required hold together.
- `RunStore.resolve_effects` takes the run, stage, attempt, operation and
  operator. It appends an `effect_clearance` fact for a finished held attempt.
  For a start without dispatch, the operation reference is the attempt ID.
  For OpenCode, it is the saved worker completion operation ID. The runner
  relies on the required dispatch boundary or on the digests of the
  exact persisted preflight and prompt observations. The operator supplies
  references only. An exact repeat of a recorded clearance returns the
  current snapshot.
- Replay checks the scope and order of clearance, recomputes its proof,
  and derives the hold from the same journal. An unknown invocation
  refuses clearance. Unverified publication effects retain the project
  hold even when the worker operation is reconciled. The original
  outcome, partial bytes, retry eligibility evidence and allowance
  spend remain in history. There is no remote effect verifier in this
  checkpoint.
- SQLite schema 6 declares the new history record. The existing admission
  path refuses prior schema versions without changing the original files.
  Phase observations still use version 1. The API runs under the canonical
  project lock and does not introduce a second state store. Operator CLI
  wiring is tracked in Stage 6. Production admission and live dispatch
  remain closed.

## Regression evidence

| Boundary or condition | Expected evidence |
| --- | --- |
| Process exit after claiming and before dispatch | Reload finds an interrupted successor and one spend. A new run is held until the finished attempt is explicitly reconciled. No adapter call occurred. |
| Process exit after launch at the stage cap | Stop and restart preserve the hold across a root alias and new run. The receipt remains spent. The launch counter is one. |
| Process exit after trusted publication and before the outcome | Recovery uses the existing checkpoint and records success once. A wrong attempt and a second resolution are refused. The launch counter stays at one. |
| Clearance commit interrupted or acknowledgement lost | A hard process exit before commit leaves the hold and journal unchanged. Exit after commit recovers exactly one clearance and the original stopped outcome. |
| Source drift after claim | A check at the dispatch boundary refuses the changed binding. No dispatch record or adapter call occurs. |
| Forged or foreign references | Wrong operation and pre-outcome clearance are refused. A forged saved proof makes reload fail closed. |
| Restricted worker handoff and partial publication | Verified native offline invocations can settle the enclosing worker operation. Loose output cannot recover success. Partial publication preserves the published bytes and project hold. |

## Verification

| Check | Result |
| --- | --- |
| Targeted Stage 3 regressions and Stage 1 authority checks | 44 passed, 0 skipped, 6.212 s. |
| Native fake-provider E2E | 11 passed, 0 skipped, 123.378 s. |
| Full offline discovery | 255 passed, 0 skipped, 435.179 s. Includes the 11 native fake-provider cases. |
| Strict OpenSpec validation | 5 passed. OpenSpec Apply reports 5 of 18 accepted. |
| Scoped diff and static checks | Tracked diff and new-file whitespace passed. All 14 changed Python files parse. Local tracking links resolve. The staged diff is empty. Approved artifacts and existing CRLF-only changes are preserved. |

Use Python 3.12 on the [qualified WSL2 profile](worker-isolation-fake-provider-e2e.md#verification).
The suite uses `TMPDIR=/dev/shm`. The standalone configuration check uses
the pinned Linux OpenCode 1.19.6 binary behind the documented
`unshare -Urn` wrapper on `PATH`. Native fake-provider tests use private
loopback and synthetic credentials.

```sh
TMPDIR=/dev/shm python3.12 -B -m unittest -v \
  harness.tests.test_retry harness.tests.test_effect_evidence harness.tests.test_stage1
TMPDIR=/dev/shm python3.12 -B -m unittest -v harness.tests.test_fake_provider_e2e
TMPDIR=/dev/shm python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
git diff --check -- . ':!.gitignore' ':!harness/workflows/sdlc.md'
git diff --ignore-cr-at-eol --exit-code -- .gitignore harness/workflows/sdlc.md
```

The complete Stage 3 Python working tree fingerprint over the accepted
baseline is `f85f02e63cb919d5049c7a405d6a08a6adea11127217b071b97030883bffe981`.
It covers sorted paths and content hashes of changed tracked and new
Python files under `harness/`.

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
```

The [Task 3.1 report](implementation-task-3-1.md) and
[Task 3.2 report](implementation-task-3-2.md) describe the preceding
checkpoints. The [session handoff](handoff.md#review-checkpoint-and-next-operation)
lists the acceptance checks for the complete Stage 3 working tree.

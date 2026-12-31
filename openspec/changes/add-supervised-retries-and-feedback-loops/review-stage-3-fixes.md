# Stage 3 fixes

**S3-F1, S3-F2 and S3-F3 are Fixed, awaiting independent verification.**
Stage 3 has 0 of 3 independently accepted tasks. The change has 5 of 18.
Stage 4 is planned. Production admission and live dispatch remain closed.
See the [independent review](review-stage-3.md), [task tracker](tasks.md#3-technical-retry-and-effect-clearance),
and [Revision 4 approval](architecture-review-response.md).

## S3-F1 · Observed execution and outcome

`RunExecution.finish` compared the caller's result to the adapter result
only when the caller supplied `execution`. Replay used the same optional
field to decide whether to check the worker completion digest. Omitting
the field let a recorded launch failure close as an unrelated timeout.

`finish` now requires the exact observed result when one exists. Replay
requires the matching digest and full typed execution result for a normal
agent outcome once a worker completion is observed. It uses the existing
status and failure validators. The separate interruption stop retains
its empty outcome evidence, original phase facts and project hold.

**Closure evidence.** The regression dispatches the offline OpenCode
adapter with an `EAGAIN` before launch. The API refuses omitted execution
and an incompatible status without advancing journal state. A valid
`FAILED` reloads as eligible for retry. Reload refuses the altered
`TIMED_OUT` outcome with omitted execution. The normal stop reloads with
its hold. The runner mock receives zero invocations in both paths.
[Retry test](../../../harness/tests/test_retry.py)

## S3-F2 · Prompt timeout and retry authority

A `CLOSED_PREFLIGHT` digest could match a result that contradicted the
prompt phase. The phase and digest checks established ordering and
identity, but they lacked a check that the saved result could arise from
the pre-call observation.

Replay and the retry safety predicate use the same typed compatibility
check. An explicit pre-call timeout requires `TIMEOUT` and no exit code.
Preflight temporary and permanent rejections use the adapter's typed
status mapping. The check uses status and exit code independently of
diagnostics. Existing proof requirements still apply to unknown effects.

**Closure evidence.** The native fixture records a fake-provider
rejection with exit code 1. Replacing only the prompt and worker
observations with `PRECALL_TIMEOUT` and `CLOSED_PREFLIGHT` preserves a
matching execution digest. Clearance, read-only inspection,
authorization and advance all refuse the contradictory history. The
database bytes and invocation count stay unchanged across those refusals,
covering clearance, spend and start. The valid pre-prompt timeout still
authorizes and claims one retry. Cancellation after a local provider
connection still refuses clearance and retry.
[Native fake-provider tests](../../../harness/tests/test_fake_provider_e2e.py)

## S3-F3 · Publication seal and checkpoint

Replay checked the seal digest when it reached a publication checkpoint.
A lone `PUBLICATION_SEALED` observation could still mark local publication
effects settled and let worker clearance release the project hold.

The existing writer commits the seal and checkpoint as consecutive rows
in one transaction. Replay requires the next row after the seal to be
the matching checkpoint. The existing checkpoint validation checks
attempt binding, publication and execution digests, and worker evidence.
Replay refuses an unmatched seal before it can govern a transition or
clearance.

**Closure evidence.** In the partial-write fixture, stop preserves the
first published file. A substituted seal without a checkpoint blocks
clearance and advance in another run through a root alias. With the
original partial-publication fact restored in the fixture, worker
clearance succeeds while the project hold persists. A separate crash
fixture refuses the missing checkpoint at the end of the journal and a
restored checkpoint with a mismatched digest. Restoring the full valid
pair recovers the same attempt once without another launch.
[Native fake-provider tests](../../../harness/tests/test_fake_provider_e2e.py) · [Retry tests](../../../harness/tests/test_retry.py)

## Verification

The tests use Python 3.12 on the qualified WSL2 runtime and disposable
state. Native fake-provider tests use private loopback and synthetic
credentials. The standalone reviewer permissions test uses pinned Linux
OpenCode 1.19.6 through the documented `unshare -Urn` wrapper on `PATH`.
[Offline runtime and test setup](worker-isolation-fake-provider-e2e.md#verification)

| Check | Result |
| --- | --- |
| Targeted closure cases | 6 passed, 0 skipped. Covers the execution outcome, seal recovery and four native cases for rejected, timed-out, partially published and cancelled attempts. |
| Stage 3 and Stage 1–2 regression modules | 113 passed, 0 skipped in 154.555 s. |
| Native fake-provider E2E | 12 passed, 0 skipped in 144.342 s. |
| Full offline discovery | 257 passed, 0 skipped in 466.103 s. Includes the 12 native fake-provider cases. |
| Strict OpenSpec validation | 5 passed. Apply reports 5 of 18 tasks complete. |
| Scoped diff and static checks | Tracked and untracked whitespace checks passed. All 14 changed Python files parsed. Finding links and acceptance status agree. The staged diff is empty. Revision 4, normative requirements and the two existing CRLF-only diffs were preserved. |

```sh
TMPDIR=/dev/shm python3.12 -B -m unittest -v \
  harness.tests.test_retry harness.tests.test_effect_evidence harness.tests.test_stage1 \
  harness.tests.test_reviewer harness.tests.test_stage2 harness.tests.test_restricted_worker
TMPDIR=/dev/shm python3.12 -B -m unittest -v harness.tests.test_fake_provider_e2e
TMPDIR=/dev/shm python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
git diff --check -- . ':!.gitignore' ':!harness/workflows/sdlc.md'
git diff --ignore-cr-at-eol --exit-code -- .gitignore harness/workflows/sdlc.md
```

The 14-file Python fingerprint is
`bde14bdd4f869646249d839919a604b36dd880fd23cabcb27a6d7a6db0bd8833`
over the accepted Stage 2 baseline `964d5f4e878ff73b48aa4efec9438274ec9a3c4c`.
The journal uses schema 6 and version 1 phase and observation records.

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
```

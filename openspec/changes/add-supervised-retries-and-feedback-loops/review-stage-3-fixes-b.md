# Stage 3 fixes B

**S3-F4 and S3-F5 are Fixed, awaiting independent verification.** Stage 3
has 0 of 3 independently accepted tasks. The change has 5 of 18. Stage 4
is planned. Production admission and live dispatch remain closed.
The [independent follow-up](review-stage-3-followup.md) closed S3-F1–S3-F3
and recorded FAIL for Stage 3 on the previous slice.

## S3-F4 · Publication acquisition

Phase replay validated the shape and attempt binding of a publication
observation without checking the dispatch acquisition. A workspace import
could therefore claim `MALFORMED_REVIEW`, whose effect evidence excludes
local writes. Worker clearance could then drop the hold after only part of
the output group had been written.

The shared [phase validator](../../../harness/effect_evidence.py#L230) now
uses the saved dispatch, whose acquisition is already checked against the
planned stage. It accepts `MALFORMED_REVIEW` only for controlled review.
Replay rejects the incompatible fact during store admission, before
clearance or another run can use it.

The [native partial-publication regression](../../../harness/tests/test_fake_provider_e2e.py#L412)
publishes one file, fails the second write and records a stop. Replacing
only the publication observation blocks reload, clearance and another run's
advance through a root alias. The database and partial output bytes are
preserved. The adapter call log still contains only the original preflight
and prompt. With the genuine `PUBLICATION_FAILED` restored, worker clearance
can settle the worker operation and the project hold persists. The
[controlled-review regression](../../../harness/tests/test_reviewer.py#L159)
reloads genuine malformed responses for each reviewer role and confirms
that the publisher writes neither member of the pair.

## S3-F5 · Verified worker completion

Phase replay validated the expected invocation history for failure facts
but accepted `VERIFIED_COMPLETION` after a pre-call failure. A matching
digest also let that observation bind to a typed execution failure. The
store accepted the history and derived retry eligibility from it.

The same phase validator now requires the existing verified invocation
predicate before accepting `VERIFIED_COMPLETION`. Where OpenCode phase
evidence exists, both invocation phases must record restricted returns.
The existing bound worker verifier continues to apply for other qualified
backends. A shared [result validator](../../../harness/effect_evidence.py#L172)
checks the worker digest and typed result at publication, normal outcome
replay and retry evaluation. Verified worker completion requires a
successful execution. The attempt may still fail if publication fails.

The [EAGAIN regression](../../../harness/tests/test_retry.py#L217) replaces
only the worker observation and leaves the launch failure, its digest and
the pre-call history intact. Reload, retry inspection and authorization
reject the history with the database files and call count unchanged.
A [second regression](../../../harness/tests/test_retry.py#L240) keeps a
digest-matched failure from an offline qualified backend without OpenCode
phases. Replay rejects it when recorded as verified completion.

## Completion, publication and recovery

Recording and reload use the same phase rules. Checkpoint and outcome
replay use the same result binding when the typed execution is available.
A stop can record an empty outcome for an incomplete attempt and preserve
its hold. Existing publication seal and checkpoint pairing still applies.
The [recovery regression](../../../harness/tests/test_retry.py#L329) recovers
the complete pair once for the original attempt without a second launch.
The targeted cases also cover eligible EAGAIN, refusal of inconsistent
pre-call timeout evidence, and the hold after cancellation following a
local provider connection. The broader suite covers accepted Stage 1
store and plan invariants and Stage 2 worker and publication invariants.
See [Revision 4, AR-02–AR-06](design.md#ar-02--derive-state-from-ordered-records)
and the [recorded approval](architecture-review-response.md).

## Verification

Tests used Python 3.12 on the qualified WSL2 runtime and disposable state.
The standalone reviewer permissions test used the pinned OpenCode 1.19.6
Linux executable through the documented `unshare -Urn` wrapper. Provider
traffic was limited to the synthetic loopback fixture. See the
[offline runtime and setup](worker-isolation-fake-provider-e2e.md#verification).

| Check | Result |
| --- | --- |
| Before the fix | All three negative regressions exposed the missing replay refusal. |
| Targeted regression tests | 8 passed, 0 skipped in 46.081 s. |
| Stage 3 and Stage 1–2 regression modules | 115 passed, 0 skipped in 147.357 s. |
| Native fake-provider E2E | 12 passed, 0 skipped in 123.913 s. |
| Full offline discovery | 259 passed, 0 skipped in 430.956 s. Includes the native fake-provider tests. |
| Strict OpenSpec validation | 5 passed. Apply reports 5 of 18 tasks complete. |
| Scoped diff and static checks | Tracked and untracked whitespace checks passed. All 14 changed Python files parsed. Tracking links and acceptance counts agree. The staged diff is empty. Revision 4 and the normative requirements match the baseline. The two pre-existing CRLF-only diffs were preserved. |

```sh
TMPDIR=/dev/shm python3.12 -B -m unittest -v \
  harness.tests.test_retry harness.tests.test_fake_provider_e2e harness.tests.test_reviewer \
  -k verified_completion_rejects -k worker_clearance_preserves_partial_publication \
  -k malformed_or_foreign -k observed_launch_failure -k crash_after_seal \
  -k prompt_pre_call_timeout -k cancellation_after
TMPDIR=/dev/shm python3.12 -B -m unittest -v \
  harness.tests.test_retry harness.tests.test_effect_evidence harness.tests.test_stage1 \
  harness.tests.test_reviewer harness.tests.test_stage2 harness.tests.test_restricted_worker
TMPDIR=/dev/shm python3.12 -B -m unittest -v harness.tests.test_fake_provider_e2e
TMPDIR=/dev/shm python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
git diff --check -- . ':!.gitignore' ':!harness/workflows/sdlc.md'
git diff --ignore-cr-at-eol --exit-code -- .gitignore harness/workflows/sdlc.md
```

## Verified slice

The working tree is based on the accepted Stage 2 commit
`964d5f4e878ff73b48aa4efec9438274ec9a3c4c`. The journal uses schema 6
and version 1 phase and observation records. The SHA-256 fingerprint of
all 14 changed or new Python files is
`bffd664eede1f0f27e477490c10baa7a50272e478db6effc0d59567f7e312ac1`.

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
```

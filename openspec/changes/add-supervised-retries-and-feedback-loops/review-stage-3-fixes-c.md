# Stage 3 fixes C

**S3-F2 correction implemented. Independent review is pending.** The last
independent offline verdict was **FAIL** for Tasks 3.1–3.3 on fixes B.
S3-F1, S3-F3, S3-F4 and S3-F5 are closed. Acceptance remains 0/3 for Stage 3
and 5/18 for the change. Stage 4 is planned and unstarted. Production
admission and live dispatch remain closed. [Follow-up B](review-stage-3-followup-b.md) · [Task tracker](tasks.md#3-technical-retry-and-effect-clearance)

## Systemic correction

S3-F2 came from an incomplete check of the attempt as a whole. A matching
digest bound the saved result to a worker observation, but the old
pre-call check only compared status and exit code. A post-launch
`TIMEOUT/None` with prompt response data could therefore agree with a
digest and still contradict the invocation observations.
[Architecture analysis](stage-3-validation-architecture-analysis.md#systemic-cause-of-s3-f2)

The [shared compatibility check](../../../harness/effect_evidence.py)
combines the worker digest, completion fact and OpenCode invocation
path with the typed result. An explicit pre-call timeout requires
`TIMEOUT/None`, empty text and absent session, model, usage and cost.
Temporary failure and permanent rejection retain their status mappings.
A returned listing can contribute its own exit code. A deadline after
that listing and before prompt intent still has no prompt response.
Diagnostics and duration carry no phase authority. Genuine post-launch
timeouts can preserve partial data. An empty response leaves effect
finality to the trusted observations.
[Current OpenCode contract](../../specs/agent-execution/spec.md#requirement-bounded-opencode-execution)

The [runner](../../../harness/run_state.py) evaluates compatibility
before it commits the terminal worker observation or uses the result
for publication. Controlled review reads the text from that same
result. The [reducer](../../../harness/lifecycle.py) applies the same
check when the result is available at a checkpoint or normal outcome.
Digest-only crash prefixes and the explicit empty stop stay valid under
their existing hold rules. Clearance can still use independent evidence
bound to the held operation. Retry consumes the admitted attempt and
checks effect finality, safe repetition, bindings and budget at their
existing boundaries. Candidate journal replay remains inside the write
transaction. Canonical SQLite admission, the lock, publication pairing
and worker verification remain in their existing components.
[Revision 4](design.md#ar-02--derive-state-from-ordered-records) · [Approval](architecture-review-response.md)

## Acceptance and regression coverage

| Scope | Verified behavior |
| --- | --- |
| 3.1 | Genuine timeout before preflight, after a verified listing without prompt intent, and with a prompt intent but before its call. Temporary launch failure, permanent rejection, and listing outcomes with their own exit codes. Write and replay refusal for incompatible fields, including whitespace-only text, a session without text, both fields, prompt metadata, and mismatched status or exit code. The replay cases bind the modified result with a matching digest and vary diagnostics and duration. An empty post-launch timeout keeps the hold when effects are unknown. [Effect regressions](../../../harness/tests/test_effect_evidence.py) · [OpenCode tests](../../../harness/tests/test_opencode.py) |
| 3.2–3.3 | Three fresh native SQLite fixtures cover `EXECUTION_FAILURE/1`, `TIMEOUT/None` with text only, and `TIMEOUT/None` with session only. Each keeps a genuine post-launch result, then replaces the prompt and worker observations with a matching no-prompt claim. Reload, clearance, retry inspection, authorization and ordinary advance, including another run through a root alias, refuse invalid history before SQLite opens the original. Database directory entries, DB and sidecar bytes, journal rows and the staged partial report stay intact. The probes record zero additional clearance, authorization, spend, claim, start, activation or adapter calls. Genuine verified no-prompt cases charge once, claim one fresh attempt in the same slot and retain the old outcome. Stale bindings, exact duplicates, competing authorization and claim, and the 1/8 allowance tests also pass. [Native E2E](../../../harness/tests/test_fake_provider_e2e.py) · [Retry regressions](../../../harness/tests/test_retry.py) |
| 3.3 stop, effects and recovery | Crash before dispatch, after launch and after seal. Stop and exhaustion retain unresolved holds through reload and root aliases. An injected outcome write failure rolls back the hold and outcome together and leaves the open attempt held. Clearance rollback and exact replay of committed clearance preserve the prior outcome and spend. Worker clearance leaves partial publication held. Completed external Release and unrestored partial import refuse authorization and claim in synthetic states. [Retry regressions](../../../harness/tests/test_retry.py) · [Native E2E](../../../harness/tests/test_fake_provider_e2e.py) |
| Closed Stage 3 findings | F1 requires the bound result and compatible outcome while preserving stop. F3 refuses missing, nonadjacent or mismatched seal/checkpoint pairs and recovers a genuine pair once. F4 refuses workspace `MALFORMED_REVIEW`, preserves the partial publication and hold, and allows the genuine controlled-review rejection before writes. F5 refuses verified completion after launch failure or with a matching digest for a failed result from a qualified backend. Genuine qualified completion still activates a complete group. [Prior verdicts](review-stage-3-followup-b.md#проверка-критериев) |
| Accepted Stages 1–2 | Repeat plan admission and approval history, both WAL cases with missing SHM, the canonical lock and aliases, qualified worker isolation, protected originals and Git evidence, producer and original index verification, full-group activation and recovery, and partial publication and tracked-destination refusals. [Stage 1 acceptance](review-stage-1-followup.md) · [Stage 2 acceptance](review-stage-2-block-d-followup.md) |

## Verification

Python 3.12 on WSL2 with disposable fixtures. The native worker contacted
the synthetic provider on isolated loopback. The standalone reviewer
permissions check used pinned OpenCode 1.19.6 through an `unshare -Urn`
wrapper. [Runtime and setup](worker-isolation-fake-provider-e2e.md#verification)

| Check | Result |
| --- | --- |
| Targeted Stage 3 and Stages 1–2 regressions | 116 passed, 0 skipped in 66.695 s. |
| Native fake-provider E2E | 12 passed, 0 skipped in 151.105 s. |
| Full offline discovery | 264 passed, 0 skipped in 485.425 s. Includes native fake-provider E2E and the restricted worker suite. |
| Strict OpenSpec validation | 5 items passed. Apply reports 5 of 18 tasks complete. |
| Scoped diff and static checks | 14 changed or new Python files parsed. Scoped tracked and untracked whitespace, staged state, tracking links and counts, and the approved design and normative spec comparisons passed. The two pre-existing CRLF-only diffs were preserved. |

```sh
export TMPDIR=/dev/shm
python3.12 -B -m unittest -v harness.tests.test_effect_evidence \
  harness.tests.test_opencode harness.tests.test_retry harness.tests.test_reviewer \
  harness.tests.test_stage1 harness.tests.test_stage2
python3.12 -B -m unittest -v harness.tests.test_fake_provider_e2e
python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
git diff --check -- . ':!.gitignore' ':!harness/workflows/sdlc.md'
git diff --ignore-cr-at-eol --exit-code -- .gitignore harness/workflows/sdlc.md
```

## Coverage limits

The timeout probe injects late output after a synthetic prompt invocation.
The invalid-history probes edit only disposable journals. They test
admission and authority, with SQLite crash behavior covered separately
by the interruption and transaction tests. Completed external Release and
settled but unrestored partial import use synthetic states because v1
has no qualifying verifier for those full SQLite paths. Real-provider
finality and production qualification remain outside this offline evidence.

## Verified slice

The working tree is based on the accepted Stage 2 commit
`964d5f4e878ff73b48aa4efec9438274ec9a3c4c`. The journal uses SQLite
schema 6 and phase and observation version 1. The fingerprint covers all
14 changed or new Harness Python files, including the Stage 3 work under
review and the fixes C regressions.

```text
f4a09d7115ae2413d1baaea5e22ca664cea55e09504a2d1e09169d5fb1c86408
```

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
```

The next operation is independent verification of this fingerprint and a
verdict for each of Tasks 3.1–3.3. The acceptance checkboxes remain open.
[Acceptance criteria](stage-3-validation-architecture-analysis.md#acceptance-and-regression-coverage)

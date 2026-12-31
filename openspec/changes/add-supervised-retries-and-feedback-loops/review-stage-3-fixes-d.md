# Stage 3 fixes D

**S3-F6 and S3-F7 addressed in implementation. Independent verification is
pending.** The [final review of Fixes C](review-stage-3-final.md) closed
S3-F1–F5 and returned **FAIL** for Tasks 3.1–3.3 and Stage 3 overall.
Stage 3 remains at 0/3 accepted and the change at 5/18. Stage 4 is planned
and unstarted. Production admission and live dispatch remain closed.
[Task tracker](tasks.md#3-technical-retry-and-effect-clearance) · [Handoff](handoff.md)

## Corrections

- **S3-F6.** The common attempt validator checks the OpenCode prompt fact
  against status and exit code. Both return facts require a process exit
  code. An invocation exception has no exit code. A true late return
  retains the exit code and available response data. A timeout exception
  or process error can retain partial text and session evidence and still
  leave effects unknown. The existing pre-call rules and the bound
  verifier for other qualified backends continue to apply.
  [Attempt validator](../../../harness/effect_evidence.py#L177) · [OpenCode result contract](../../specs/agent-execution/spec.md#requirement-bounded-opencode-execution)
- **S3-F7.** The same validator checks a `MALFORMED_REVIEW` observation
  by running the publisher's parser on the bound execution text, stage,
  attempt and integrated revision. A valid response contradicts the claim
  of rejection before writes. An interrupted attempt with no durable
  response can still record independently verified worker clearance.
  Its publication hold persists in the current v1 recovery path.
  [Controlled-review parser](../../../harness/reviewer.py#L37) · [Hold and result checks](../../../harness/effect_evidence.py#L161)

The runner uses the shared validator before writing a terminal worker
observation or a malformed review observation with the result in hand.
The reducer uses it when a checkpoint or normal outcome supplies the
result during replay. The canonical SQLite store and project lock still
validate all runs on a private copy before original SQLite access. Write
transactions still verify the candidate history with the same reducer.
[Runner write boundary](../../../harness/run_state.py#L981) · [Reducer](../../../harness/lifecycle.py#L727) · [Revision 4](design.md#ar-02--derive-state-from-ordered-records) · [Approval](architecture-review-response.md) · [Validation plan](stage-3-validation-architecture-analysis.md#minimal-correction-plan)

## Contract Coverage Matrix

| Task and mandatory contract | Evidence on this slice |
| --- | --- |
| **3.1 · Bound typed intents, observations and outcomes.** Version, attempt, operation, order, verifier, result and status agree. A bad adapter object or missing observed result cannot close normally. An explicit stop stays legal. S3-F1 and F5. | Existing [effect binding and invalid-adapter tests](../../../harness/tests/test_effect_evidence.py#L310) and [missing result, status and verified completion tests](../../../harness/tests/test_retry.py#L175), including the qualified backend without OpenCode phases. |
| **3.1 · Verified pre-call and preflight.** Temporary failure, permanent rejection, deadline before either call, returned listing, and unverified preflight/plugin effects. S3-F2. | Existing [pre-call write and replay tables](../../../harness/tests/test_effect_evidence.py#L48) cover whitespace, session, metadata, status, exit code and diagnostics. Extended [SQLite table](../../../harness/tests/test_fake_provider_e2e.py#L398) covers nonzero failure and timeout with text, session or both. Existing [no-prompt control](../../../harness/tests/test_fake_provider_e2e.py#L309) spends and claims once in the same slot. |
| **3.1, 3.3 · Prompt return or exception matches the execution result.** Keep available late and partial responses and retain uncertainty when effects are unknown. S3-F6. | New [write-time table](../../../harness/tests/test_effect_evidence.py#L179), [native SQLite refusal and late return control](../../../harness/tests/test_fake_provider_e2e.py#L403). Existing [empty timeout, network and Release hold cases](../../../harness/tests/test_effect_evidence.py#L233) and [native cancellation](../../../harness/tests/test_fake_provider_e2e.py#L625) cover loss of response and uncertain delivery. |
| **3.1–3.3 · Controlled review fails before writes only when parsing rejects the bound response.** Workspace publication and partial writes retain their own evidence. S3-F4 and F7. | New [false observation, partial publication, and true malformed controls](../../../harness/tests/test_reviewer.py#L324), including an interrupted prefix without response bytes. Existing [workspace check and partial hold](../../../harness/tests/test_fake_provider_e2e.py#L504) and [review response validation across roles](../../../harness/tests/test_reviewer.py#L162). |
| **3.2, 3.3 · Contradictory history refuses project-wide authority.** Reload, retry inspection, authorization, clearance and advance through the canonical root and another run through an alias. S3-F2, F6 and F7. | [Shared SQLite assertion](../../../harness/tests/state_fixtures.py#L191) verifies original SQLite stays unopened, directory entries and bytes stay intact, and journal rows match. The [native cases](../../../harness/tests/test_fake_provider_e2e.py#L398) and [review case](../../../harness/tests/test_reviewer.py#L324) also assert preserved partial files, no activation and no extra adapter invocations. |
| **3.2 · One same-slot successor and claim.** Exact duplicate before staleness, conflicting keys, compare-and-set, rechecked bindings and gates, stage/run limits 1/8, atomic spend at authorization. | Existing [duplicate, stale binding and competing operations](../../../harness/tests/test_retry.py#L441), [caps and lost acknowledgment](../../../harness/tests/test_retry.py#L573), [single claim and corrupt claim refusal](../../../harness/tests/test_retry.py#L647), and [dispatch recheck](../../../harness/tests/test_retry.py#L407). |
| **3.2 · Effect finality and safe repetition.** Clearance is independent of eligibility. Refuse permanent failures, unknown effects, completed external Release actions and unrestored imports. | Existing [permanent and cross-run refusal](../../../harness/tests/test_retry.py#L607) and [settled hazard inspection, authorization and claim](../../../harness/tests/test_retry.py#L669). New [late return control](../../../harness/tests/test_fake_provider_e2e.py#L406) clears an attributable hold and remains ineligible. See limits below. |
| **3.3 · Stop, holds and append-only clearance.** Crash before dispatch or after launch. Outcome and hold commit together. Exhaustion and aliases preserve unknown holds. Operation-bound clearance preserves outcome and spend across rollback and replay. A surviving child or arbitrary file supplies no clearance. | Existing [crash and clearance transaction tests](../../../harness/tests/test_retry.py#L259), [forged clearance refusal](../../../harness/tests/test_retry.py#L430), [surviving descendant checks](../../../harness/tests/test_restricted_worker.py#L1045), and [absent or forged production](../../../harness/tests/test_stage2.py#L350). |
| **3.3 · Verified recovery without replay.** A seal must pair with its adjacent matching checkpoint. The complete attributable group recovers the original attempt once. S3-F3. | Existing [missing, nonadjacent, mismatched and restored pair cases](../../../harness/tests/test_retry.py#L357), [partial publication check](../../../harness/tests/test_fake_provider_e2e.py#L504), and [originals revalidation](../../../harness/tests/test_stage2.py#L387). |
| **Stages 1–2 · Accepted invariants.** Plan and approval history, canonical lock and paired WAL cases without SHM. Qualified isolation, producer and Git binding, protected originals and verified complete publication. | Existing [Stage 1 regressions](../../../harness/tests/test_stage1.py), [Stage 2 regressions](../../../harness/tests/test_stage2.py), [real restricted worker suite](../../../harness/tests/test_restricted_worker.py) and [native fake-provider suite](../../../harness/tests/test_fake_provider_e2e.py). |

## Verification

Python 3.12 on WSL2 with disposable fixtures. Native OpenCode 1.19.6 and
the restricted worker used the isolated loopback fake provider. The
standalone reviewer permission check used the documented `unshare -Urn`
wrapper. [Offline setup](worker-isolation-fake-provider-e2e.md#verification)

| Check | Result |
| --- | --- |
| Targeted Stage 3 and Stages 1–2 modules | 121 passed, 0 skipped in 74.708 s. |
| Native fake-provider E2E | 14 passed, 0 skipped in 181.362 s. |
| Full offline discovery | 271 passed, 0 skipped in 513.905 s. Includes the native fake-provider and restricted worker suites. |
| Strict OpenSpec validation | 5 passed, 0 failed. List and apply report 5 of 18 tasks accepted. |
| Scoped diff and static checks | 15 Python files parsed. Tracked and scoped untracked whitespace checks passed. Checked local links, dependencies, acceptance counts, the empty index and the approved artifacts. Preserved the two existing CRLF-only diffs. |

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

## Limits

S3-F6 injects a timeout exception after a real restricted fixture prompt.
S3-F7 uses in-process measured-return fixtures and real publisher and
SQLite code. Both mutate disposable journal rows to test logical
admission. Crash and worker isolation run in separate tests. Completed
external Release and settled but unrestored partial import use synthetic
attempt states because v1 has no qualifying verifier for those full
SQLite paths. Real provider finality and production admission remain
outside this offline evidence.

## Verified slice

The base is the accepted Stage 2 commit
`964d5f4e878ff73b48aa4efec9438274ec9a3c4c`. SQLite schema 6 and phase
and observation version 1 apply. The fingerprint covers all 15 changed
or new Harness Python files.

```text
61f968b80367401e1e88278f76029f5d01c6cc8f6b9a858f1a0242c559ad2ffd
```

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
```

Independent review should match this fingerprint, repeat the final
review probes and controls, and record a verdict for 3.1–3.3 and Stage 3
overall. [Independent criteria](review-stage-3-final.md) · [Regression criteria](stage-3-validation-architecture-analysis.md#acceptance-and-regression-coverage)

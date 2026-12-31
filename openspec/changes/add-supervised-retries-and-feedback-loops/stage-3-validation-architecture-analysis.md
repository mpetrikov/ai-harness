# Stage 3 journal validation architecture analysis

**Stage 3 offline acceptance is FAIL.** S3-F2 remains open. Tasks 3.1–3.3
are implemented and 0/3 are independently accepted. The change remains at
5/18 accepted tasks. Stage 4 is planned and unstarted. Production admission
and live dispatch remain closed. [Task tracker](tasks.md#3-technical-retry-and-effect-clearance) · [Follow-up B](review-stage-3-followup-b.md)

## Conclusion

Revision 4 is sufficient. Its lifecycle requires the runner to reject a
contradictory history before it can clear a hold, grant a retry, or start
work. The implementation already has a shared replay boundary. Its phase
and result checks need a single, complete rule for the facts of an attempt.
Keep the canonical store and reducer. Simplify the validation inside that
boundary so decisions use the same validated evidence. [AR-02](design.md#ar-02--derive-state-from-ordered-records) · [AR-04](design.md#ar-04--technical-retry-and-effect-clearance)

## Evidence and scope

The working tree is based on the accepted Stage 2 commit
`964d5f4e878ff73b48aa4efec9438274ec9a3c4c`. The 14 changed or new Python
files match the fixes B and follow-up B fingerprint
`bffd664eede1f0f27e477490c10baa7a50272e478db6effc0d59567f7e312ac1`.
The current format is SQLite schema 6 with phase and observation version 1.
This analysis uses a source read and recorded offline evidence. The
test results below are from the linked reports. [Fixes B](review-stage-3-fixes-b.md#verified-slice)

| Checkpoint | Evidence and result |
| --- | --- |
| Implementation | 3.1 records phase facts and holds (239 full offline tests). 3.2 adds inspection, authorization and claim (248). 3.3 adds closed-attempt clearance and dispatch rechecks (255). [3.1](implementation-task-3-1.md) · [3.2](implementation-task-3-2.md) · [3.3](implementation-task-3-3.md) |
| Initial review and correction | The 123 targeted tests passed. Separate probes found missing execution binding (F1), a contradictory retry predecessor (F2) and an unpaired seal (F3). Fixes added the outcome binding, the status/exit-code comparison and the seal/checkpoint pairing. The fixes report records 257 full offline tests passed. [Review](review-stage-3.md) · [Fixes](review-stage-3-fixes.md) |
| Follow-up and fixes B | The 45 targeted tests passed and the three original cases closed on that slice. New probes found a publication fact incompatible with its acquisition (F4) and a worker-completion fact incompatible with invocation history or execution status (F5). Fixes B added both checks and recorded 259 full offline tests passed. [Follow-up](review-stage-3-followup.md) · [Fixes B](review-stage-3-fixes-b.md) |
| Follow-up B | The 40 targeted tests passed. An additional probe reopened F2 on the same compatibility criterion. F1, F3, F4 and F5 are closed. The probe used a disposable inconsistent journal and stopped at the new start. It establishes a validation failure and a new retry claim. SQLite crash behavior, worker write access and a second provider call were outside what the probe demonstrated. [Follow-up B](review-stage-3-followup-b.md) |

The governing sources are the [approval](architecture-review-response.md),
the [Revision 4 design](design.md), the [orchestration delta](specs/workflow-orchestration/spec.md),
the [planning delta](specs/workflow-planning/spec.md) and the base rules for
[execution results and timeout](../../specs/agent-execution/spec.md#requirement-bounded-opencode-execution),
[consistent outcomes](../../specs/workflow-orchestration/spec.md#requirement-consistent-execution-outcomes)
and [bound task evidence](../../specs/workflow-orchestration/spec.md#requirement-immutable-implementation-task-evidence).
Status and approval boundaries follow [AGENTS.md](../../../AGENTS.md), the
[SDLC](../../../harness/workflows/sdlc.md), the [handoff](handoff.md), the
[task tracker](tasks.md) and the [roadmap](../../../harness/ROADMAP.md).

## Systemic cause of S3-F2

1. An OpenCode deadline before prompt launch can return `TIMEOUT` with
   `exit_code=None`, empty text and no session ID. A timeout during the
   prompt invocation can return the same status and exit code and preserve
   attributable text or a session ID. Both results fit the common result
   shape. The adapter must preserve available late or partial response
   evidence. [OpenCode deadline](../../../harness/opencode.py#L331) · [Timeout handling](../../../harness/opencode.py#L398) · [Result contract](../../../harness/execution.py#L65)
2. Phase replay validates names, ordering, operation links, verifier and
   domain claims. `validate_completion_result` checks the worker digest,
   success for `VERIFIED_COMPLETION` and `_matches_precall_result`. The
   last check uses status and exit code alone. A matching digest binds
   the saved result to the worker claim. The claim still needs to agree
   with what that result can contain. The first correction covered
   `EXECUTION_FAILURE/1`. It left `TIMEOUT/None` with response data in
   the accepted set. [Phase validation](../../../harness/effect_evidence.py#L230) · [Result validation](../../../harness/effect_evidence.py#L166)
3. Follow-up B kept the genuine timeout result, outcome and hold. It
   replaced the prompt `INVOCATION_ERROR` with `PRECALL_TIMEOUT` and the
   worker `ADAPTER_RESULT` with `CLOSED_PREFLIGHT` bound to the same result
   digest. The common replay check accepted the two incompatible accounts.
   `clearance` then read the apparent closure of the invocations. With no
   publication to keep the hold, it allowed clearance. The retry decision
   used the same incomplete result check and accepted the apparent safe
   predecessor. A new authorization spent one retry and `start` claimed
   it once. [Probe](review-stage-3-followup-b.md#s3-f2--high--повторно-открыт) · [Clearance and retry](../../../harness/effect_evidence.py#L139) · [Replay clearance](../../../harness/lifecycle.py#L482)

**Systemic cause.** The implementation validates individual records and
some links, but lacks a complete compatibility rule for all evidence
available at each state of the attempt. The earlier fixes guarded specific
combinations. F1 and F5 join worker completion to result and outcome. F2
joins invocation and worker facts to the result. F3 joins a publication
observation to its checkpoint. F4 joins that observation to saved
acquisition. These are all constraints on a single ordered history. The
project lock, digest and allowance rules operated on evidence that had
already passed an incomplete check. Tightening only `permits_retry` would
still leave clearance and reload exposed to the bad history.

## Lifecycle and authority

| Dimension | Required invariant and assessment |
| --- | --- |
| Attempt state | A saved contract selects one slot and an exact `START`. Agent dispatch and intents precede the relevant work. A legal interrupted history can end with an unresolved start or intent. It derives a hold and grants no success or retry. A normal outcome closes once with consistent execution evidence. A stop can close with empty result evidence and retains a hold until qualified evidence settles it. [AR-02](design.md#ar-02--derive-state-from-ordered-records) · [Outcome replay](../../../harness/lifecycle.py#L730) |
| Typed facts | Each fact must agree with the plan acquisition, run, stage, iteration, attempt, operation, verifier, order and evidence already available. Check a worker result as soon as its bytes are available. A replay prefix with only an observation digest can be legal. When a checkpoint or normal outcome supplies the result bytes, validate the full conjunction before deriving authority. The S3-F2 history fails this last check. [Phase rules](../../../harness/effect_evidence.py#L230) · [Checkpoint replay](../../../harness/lifecycle.py#L696) |
| Completion, finality and repetition | Worker outcome, per-domain effect finality and safe repetition are separate decisions. A worker operation may settle while partial publication still holds the root. A settled external Release action or unrestored partial import cannot earn retry. Missing proof leaves the relevant domain unknown. An empty timeout response gives no affirmative evidence of zero invocation. [AR-04](design.md#ar-04--technical-retry-and-effect-clearance) · [Technical retry](specs/workflow-orchestration/spec.md#requirement-supervised-technical-retry) |
| Production and recovery | Worker success can precede publication failure. Only a bound `PUBLICATION_SEALED` and its adjacent matching checkpoint, with fully verified outputs and a valid success outcome, grant active originals. Recovery uses current proof to close the named attempt once. Stop, partial bytes and a loose report give no success authority. [AR-06](design.md#ar-06--one-proof-of-production-and-recovery) · [Publication transaction](../../../harness/run_state.py#L1109) |
| Canonical state | The project lock, private DB/WAL admission and ordered replay of all runs are the right authority boundary. Candidate journal writes already use `_verified_transition` before commit. Keep the read-only inspection path, original-store revalidation, and hold checks across runs and root aliases. In-memory views, diagnostics and operator references alone grant no authority. [AR-03](design.md#ar-03--one-canonical-sqlite-store) · [Store admission](../../../harness/run_state.py#L396) · [Transition validation](../../../harness/run_state.py#L291) |
| Authorization | Only a validated technical predecessor can compete for one same-slot successor. Clearance appends a proof and preserves the original outcome and spend. Authorization spends under lock, exact request replay returns the original receipt on admitted history, and one fresh start claims it. Current inputs, producers, checkout and gates must still verify at the applicable boundaries. [Atomic authorization](specs/workflow-orchestration/spec.md#requirement-atomic-supervised-authorizations) · [Retry service](../../../harness/run_state.py#L544) |

## Minimal correction plan

1. **Define the attempt compatibility rules in the existing validation
   path.** Keep the common `ExecutionResult` shape validator. In
   `effect_evidence.py`, define one relation between the saved invocation
   path, worker fact and available result, with the reducer still owning
   journal order, checkpoint pairing and outcome transitions. A trusted
   explicit OpenCode pre-call timeout requires `TIMEOUT`, `exit_code=None`,
   exactly empty response text and no session ID. A pre-call rejection or
   temporary failure keeps its allowed status mapping and has no prompt
   response or session. Include no prompt-derived metadata in these
   results. Current OpenCode leaves actual model, usage and cost absent.
   Treat duration and diagnostics as independent of this rule. Cover a
   completed preflight with no prompt intent, where the listing may have
   its own exit code, and the explicit pre-prompt deadline path separately.
   Keep genuine post-launch results and their partial output. Only trusted
   observations can prove exclusion when a timeout result has no output.
   Scope the OpenCode rules to its invocation facts. Preserve the bound
   verifier for other qualified backends. [OpenCode paths](../../../harness/opencode.py#L291) · [OpenCode metadata](../../specs/agent-execution/spec.md#requirement-opencode-1196-metadata-evidence)
2. **Apply each rule at the earliest boundary with the evidence.** Use
   the same compatibility rule when the runner writes a terminal worker
   observation with the result in hand, and when replay sees the result
   in a normal outcome or publication checkpoint. Validate before using
   that evidence for a committed transition or runner publication. Keep
   incomplete crash prefixes and the explicit empty stop legal under
   their existing hold rules. A clearance without result bytes can rely
   only on the existing independent, operation-bound proof, such as
   start without dispatch or settled invocation facts. An observation
   digest without its result grants neither an outcome nor a retry.
   Clearance, recovery and retry consume the admitted attempt view.
   Keep any checks needed for raw inputs on the same rule. Remove
   duplicate or weaker compatibility interpretations once all callers
   use it. Retain the candidate journal replay in the write transaction
   and all independent effect, binding, budget and publication checks.
   [Record path](../../../harness/run_state.py#L926) · [Recovery rules](specs/workflow-orchestration/spec.md#requirement-recovery-without-replay)
3. **Verify and submit the corrected slice.** Add the regressions below,
   run targeted and full offline suites, static checks and strict OpenSpec
   validation, and record the exact source fingerprint and scope. An
   independent reviewer checks the corrected slice and records a verdict
   for each of 3.1–3.3. Reconcile task and roadmap status from that verdict.
   [SDLC approval gates](../../../harness/workflows/sdlc.md#approval-gates)

A status-and-field patch alone could close the two new examples, while
leaving the same rule split between producers and consumers. A new store,
another lifecycle model or an event-sourcing framework would exceed the
problem. The proposed scope is the validation of the current records.
Use schema 6 and phase/observation v1 if they carry the required evidence,
as they do for S3-F2. If implementation establishes a need for a changed
record layout, use one current version and the existing read-only refusal
for unsupported versions. The pre-release policy allows fresh disposable
runs and removal of superseded formats. Keep historical evidence and user
data. Compatibility readers, migrations and dual-write paths are outside
the proposed scope. [Pre-release policy](../../../AGENTS.md#pre-release-development-policy) · [Approved scope](architecture-review-response.md#scope-and-task-changes)

## Acceptance and regression coverage

| Tasks | Required evidence on the corrected slice |
| --- | --- |
| 3.1 · Result compatibility | Cover genuine pre-call timeout (before preflight and after a closed preflight, including the deadline before prompt intent), temporary failure, and permanent rejection. Check status and exit-code mismatches, text alone (including non-empty whitespace), session ID alone, both together, and pre-call prompt-derived metadata. Use matching digests for the incompatible variants. Vary diagnostics while holding typed evidence fixed. Keep genuine post-launch timeout with partial output and a post-launch timeout without response data held whenever effects are unknown. Cover rejection at write time and replay time. [Effect tests](../../../harness/tests/test_effect_evidence.py) · [OpenCode tests](../../../harness/tests/test_opencode.py) |
| 3.2–3.3 · Full authority path | Use fresh disposable SQLite fixtures for the original `EXECUTION_FAILURE/1` variant and both independent `TIMEOUT/None` variants. Reload and recheck `resolve_effects`, `inspect_retry`, `authorize_retry` and ordinary advance, including another run via a root alias. Require refusal as invalid history before opening the original for mutation, independent of request keys or tokens. Compare DB and sidecar names and bytes, partial files and journal rows. Require zero clearance, authorization, spend, claim, start, output activation and new adapter calls. On genuine verified no-prompt evidence, authorize once, charge once, claim a fresh same-slot attempt once and retain the predecessor. Repeat the existing stale binding, duplicate, race and 1/8 allowance tests. [Retry tests](../../../harness/tests/test_retry.py) · [Native fixture](../../../harness/tests/test_fake_provider_e2e.py) |
| 3.3 · Stop, effects and recovery | Cover interrupted prefixes before dispatch, after launch and after seal. Keep holds on unresolved effects after stop, restart and exhaustion. Check rollback of hold/outcome and clearance, and exact replay of committed clearance. Worker clearance leaves an unresolved publication held. Use full SQLite paths for journal combinations that v1 can represent. For completed external Release and settled partial import without exact restoration, retain authorization and claim refusals using the existing synthetic states where v1 has no qualifying verifier. Report that coverage limit explicitly. [Task 3.3 evidence](implementation-task-3-3.md) · [Existing coverage limit](review-stage-3-followup-b.md#проверки-и-совокупное-покрытие) |
| Closed Stage 3 findings | F1 requires the observed execution and compatible status at normal close while preserving legal stop. F3 rejects a missing, nonadjacent or mismatched seal pair and recovers a genuine pair once without replay. F4 rejects workspace `MALFORMED_REVIEW`, preserves partial bytes and the hold after worker clearance, and accepts genuine before-write controlled-review rejection. F5 rejects verified completion after a launch failure or with a digest-matched failed result, including the qualified backend case without OpenCode phases. Preserve success of valid qualified completion. [Follow-up B verdicts](review-stage-3-followup-b.md#проверка-критериев) |
| Accepted Stages 1–2 | Repeat plan admission and approval history tests, the paired WAL cases with missing SHM and the canonical lock/alias checks. Repeat qualified worker isolation, protected originals and Git evidence, verified producer and index checks, full-group activation and recovery, and partial publication and tracked-destination refusals. Preserve the original acceptance records. [Stage 1 acceptance](review-stage-1-followup.md) · [Stage 2 acceptance](review-stage-2-block-d-followup.md) |

## Owner decision boundary

This report recommends a correction within Revision 4. It records no new
architecture approval or acceptance. If implementation shows that the
fix requires changing the canonical store or lock, the trust or effect
model, or the approved retry and recovery rules, bring that change to the
owner as a separate architecture decision before implementation. The
current Stage 3 acceptance and live gates continue to apply. [Approval record](architecture-review-response.md) · [SDLC](../../../harness/workflows/sdlc.md#approval-gates)

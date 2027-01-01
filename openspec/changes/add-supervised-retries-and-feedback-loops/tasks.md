# Tasks

Human architecture approval for Revision 4 is recorded in the [review response](architecture-review-response.md). Use only disposable data and offline fixtures for these tasks. Preserve all bound run evidence. Reconcile this tracker after supervised implementation closes.

## 1. Plan admission and current state

Dependency is architecture approval. Accept when the same validated current contract governs create and reload. Review malformed-plan refusals, SQLite admission, and history derivation before enabling lifecycle mutation.

- [x] 1.1 Validate effective scope, exact stage and role kinds, unique producers, approvals, artifact edges, controlled reviews, trusted check identities, ordering, routes and persisted limits at shared create and reload. Exercise both scope matrices, generic control tests, direct early Release before Testing, a cleared reviewer contract, substituted checks, skipped applicable review and reserved-marker relabeling. Exercise standalone Release with an explicit generic declaration and missing dependencies at create and reload. Vary the Release stage ID, role and authority artifacts independently and include skipped stages and conditional inputs. Verify baseline and ownership authority are retained in the plan. Verify zero writes and adapter calls on refusal.
- [x] 1.2 Replace current state with one explicit schema at the canonical path and derive authority from fixed plan and typed records. Exercise version refusal with unchanged DB and sidecars, missing and ambiguous state, lock aliases, crash reload, linear iterations, one slot, illegal predecessors and claims, overlapping attempts, foreign or future records, incompatible outcomes and post-terminal starts. Compare exact file names and bytes for an unsupported WAL-mode database with absent sidecars and with existing recovery files. Include ambiguous effective version refusal and verify both paths leave the originals untouched. Verify holds and whole-history approval use.
  - Recover a current store after a process exits abruptly following a committed hold with no checkpoint. Require a nonempty WAL and absent SHM at admission. Verify reload succeeds, the hold is recovered, and the hold itself blocks dispatch.
  - Checkpoint a supported main header, then commit an unsupported `user_version` only to WAL and leave SHM absent. Verify admission reports the WAL version before any SQLite open on the original. Compare directory entries and file bytes and verify zero dispatch.
  - Verify uninterrupted exclusive lock coverage across preflight and original recovery. Exercise competing access through a root alias and refusal on source replacement or an unverifiable recovery set.
  - After Stage 1 implementation, independently review the WAL preflight and recovery code and both paired acceptance results. The independent review passed the WAL checkpoint and requested three fixes before Stage 1 acceptance.

Stage 1 implementation uses SQLite schema 3 at the canonical project path.
The offline acceptance tests recovered an uncheckpointed hold without SHM
and refused a WAL-only unsupported version with the original files intact.
The [independent follow-up](review-stage-1-followup.md) passed and accepted
tasks 1.1 and 1.2. It closed [F1-F3](review-stage-1.md#findings) and confirmed
the WAL checkpoint PASS. The focused follow-up passed 10 of 10 tests.
The review accepted the full offline suite result of 171 of 171 tests and
strict OpenSpec validation of 5 of 5 items.

## 2. Worker boundary and trusted production

Depends on 1. Accept when only a qualified worker can dispatch and only complete verified outputs activate. Review denied access and provenance before using any agent stage with real credentials.

- [x] 2.1 Qualify the approved restricted-worker design on disposable WSL data. With a real local restricted worker and fake credentials, test denial of protected writes, rename or link swaps, transient replacement, deletion, inherited handle and socket access, WSL host paths and surviving descendants. Verify read-only originals, owned output transfer, protected Git metadata and runner state. Record OpenCode preflight, credential and provider capability prerequisites. Keep live dispatch gated until qualified. Offline work on the other stage 2 tasks and fixture-based verification can proceed while qualification is pending.
- [x] 2.2 Reserve fresh attempt and receipt paths, implement the verified originals index, and retain source snapshots and Git objects. Test path aliases and collisions, stale ambient and embedded paths, attempt-local staging, historical reads after source changes and Git collection, and retention of partial bytes.
- [x] 2.3 Implement one attributable completion and sealed publication contract for all agent outputs and trusted check checkpoints. Test no-dispatch crashes, forged post-crash QA files, genuine sealed execution before SQLite outcome commit, partial pair publication and missing inputs. Ensure only a complete checkpoint plus verified effects can recover.

Stage 2 uses SQLite schema 4. The verified originals index, retained Git
commits and sealed publication checkpoints are implemented. The
[Block D implementation](review-stage-2-fixes-d.md) corrected N1, the
remaining issue under F6 and R3. The
[independent Block D follow-up](review-stage-2-block-d-followup.md)
resolved N1, F6 and R3 and returned **PASS** for Stage 2 offline
acceptance. Tasks 2.1 (offline qualification), 2.2 and 2.3 are accepted.
The independent run passed 20 targeted tests, 10 additional disposable
probes, 229 full offline tests with zero skips, and all 5 strict
OpenSpec items. See the [session handoff](handoff.md).

Task 2.1 acceptance covers the approved disposable WSL offline contract:
[WSL2 Bubblewrap qualification](worker-isolation-runtime-qualification.md),
[offline launcher](worker-isolation-launcher-implementation.md),
[runner-controlled import](worker-isolation-trusted-import.md), and
[native OpenCode fake-provider E2E](worker-isolation-fake-provider-e2e.md).
Real-provider qualification still requires an approved live profile,
enforced provider-specific egress, scoped OpenAI OAuth and DeepSeek
credentials, equivalent preflight and execution controls, and attributable
effect verification. Production worker admission and live dispatch remain
blocked. The Stage 3 offline work is tracked below.

## 3. Technical retry and effect clearance

Depends on 1 and 2. Accept when verified safe technical failures can earn fresh attempts while uncertain effects hold the project. Review the OpenCode eligibility and observation matrix before enabling retry.

**Owner accepted Tasks 3.1–3.3 and Stage 3 overall offline.**
[Independent follow-up D](review-stage-3-followup-d.md) returned PASS on
the [Fixes D slice](review-stage-3-fixes-d.md#verified-slice). S3-F1–F7 are
closed. Stage 3 has 3/3 accepted. Production admission and live dispatch stay closed.

- [x] 3.1 Add versioned phase intents and effect observations around preflight, prompt, worker completion and publication. Test verified pre-call failure, preflight/plugin effects, network failure, malformed reviewer output, invalid adapter object, late timeout, surviving child, partial local effects and uncertain Release delivery. Confirm a CLI exit, flag or arbitrary file cannot clear a domain.
  - **Independent PASS. Owner accepted offline.** Fixes D joins prompt and publication observations with the bound result when it becomes available. [Task 3.1 report](implementation-task-3-1.md) · [Fixes D](review-stage-3-fixes-d.md#contract-coverage-matrix).
- [x] 3.2 Implement same-slot retry authorization with exact duplicate lookup before stale-token checks, compare-and-set for new requests, one eligible successor and one claim. Test conflicting keys, duplicate after progress, competing advances, both retry caps, and stale inputs. Verify no extra spend or dispatch. At authorization and claim, refuse a completed external Release action followed by a local output failure and a terminal partial import without exact restoration. Test hold clearance independently of retry eligibility.
  - **Independent PASS. Owner accepted offline.** Fixes D exercises refusal before retry inspection, authorization, spend and claim on contradictory history. [Task 3.2 report](implementation-task-3-2.md) · [Fixes D](review-stage-3-fixes-d.md#contract-coverage-matrix).
- [x] 3.3 Implement attempt-specific resolution and append-only clearance facts for finished attempts. Inject crashes before dispatch, after launch and after completion handoff. Verify stop and exhaustion preserve unknown holds across runs and restarts. Recover no execution by replay.
  - **Independent PASS. Owner accepted offline.** Fixes D exercises refusal before clearance and cross-run start. An interrupted review with missing response evidence keeps its publication hold. [Task 3.3 report](implementation-task-3-3.md) · [Fixes D](review-stage-3-fixes-d.md#contract-coverage-matrix).

## 4. Verified feedback and read-only eligibility

Depends on 1 and 2. Accept when a complete report set yields an unambiguous gate verdict and an original feedback context. Review report authority and target intersection. Read-only eligibility is the only remediation entry point at this checkpoint.

**Owner accepted Tasks 4.1–4.2 and Stage 4 overall offline.** The
[independent follow-up](review-stage-4-followup.md) returned PASS and closed
S4-F1 and S4-F2 on the [verified slice](review-stage-4-fixes.md#verified-slice).
Stage 4 has 2/2 accepted and the change has 10/18. Stage 5 is GO for offline
implementation and has yet to start. Production admission and live dispatch stay closed.

- [x] 4.1 Use one strict versioned schema across QA and controlled reviews. Validate all applicable pairs before a typed Quality Gate decision. Cover both duplicate-key orders, wrong identities, false with missing findings, blocked or unrun checks, negative QA with malformed Security Review, a missing last pair, and recovery of a verified negative as failure only.
  - **Implemented. Independent offline PASS. Owner accepted offline.** [Task 4.1 report](implementation-task-4-1.md) · [Stage 4 review](review-stage-4.md) · [Follow-up](review-stage-4-followup.md).

- [x] 4.2 Add read-only route and budget inspection and the verified original request context for Backend and Frontend. Exercise incompatible target sets, no applicable writer, UI approval, security feedback, original result and findings delivery, and attempts to substitute scope, permissions or paths through feedback. Verify original plan, diff, approval and role bindings. Expose no Python or CLI remediation mutation here.
  - **Implemented. Independent offline PASS. Owner accepted offline.** [Task 4.2 report](implementation-task-4-2.md) · [Initial findings](review-stage-4.md) · [Fixes and verified slice](review-stage-4-fixes.md). The [independent follow-up](review-stage-4-followup.md) closed S4-F1 and S4-F2. Stage 4 overall passed offline review.

## 5. Atomic remediation and candidate verification

Depends on 3 and 4. Build 5.1 behind the shared admission gate until the checks from 5.2 and 5.3 are in place. Accept when no stale authority survives correction and the new candidate earns all its evidence. Review the transaction, complete source delta and independent Release check.

- [ ] 5.1 Implement the single remediation transaction for authorization, budget, child iteration, revised schedule and dependency and approval invalidation. Enable its service and CLI mutation only with the complete transaction and prerequisites. Test crash before and after commit, duplicate and stale requests, competing targets, interrupted remediation and preservation of the same original context by a technical retry.
- [ ] 5.2 Enforce exclusive ownership and a clean operator commit between writers and before Integration. Test additions, deletion, rename endpoints, extra unmapped or shared changes, links and modes, unchanged sibling files, reversion to baseline, alternating targets, wrong ancestry, and interrupted import or restoration of HEAD, index, tracked and untracked state. Test a clean unrelated commit before the first writer and a forged initial candidate with a gap in the writer commit sequence. Verify authority, HEAD, index and working tree at admission, reload and Integration as applicable. Independently compare the original-baseline-to-candidate diff.
- [ ] 5.3 Require fresh QA, applicable reviews, gate evidence, Release outputs and approval for every new candidate. Apply the independent candidate check at dispatch, recovery, final decision and completion. Test stale positive files, restored old receipts, wrong producers, direct early Release, a Release authority marker in a generic plan with a plausible candidate file and no trusted Quality Gate, missing applicable check, and transitive checkout drift. Confirm no Release call and no accepted final decision on refusal.

## 6. Operator CLI and guide

Depends on 1 to 5. Accept when the ordinary CLI and Python entry points enforce the same authority. Review reason codes, stable inspection output, one-stage advance, and documented recovery and commit boundaries.

- [ ] 6.1 Wire read-only eligibility and history views, including current iteration, ignored stale references, blocked effects, budgets and invalidated decisions. Test across processes and on refused state. Assert no inspection writes, reconciles or dispatches.
- [ ] 6.2 Wire authorization and resolution to the validated transactions and update the operator guide. Exercise request IDs, sealed proof and effect references, exact commit preconditions, approval receipt reconciliation, unsupported schema diagnostics and normal advance outcomes. Confirm the exposed remediation mutation has all prerequisites from 5.

## 7. Offline integration and independent verification

Depends on 1 to 6. Accept when ordinary entry points pass the full current-contract workflow and adversarial suite. Review deterministic run evidence before any fresh live E2E.

- [ ] 7.1 Run a disposable Backend fixture through safe technical retry, negative gate, Backend correction, distinct candidate, fresh QA and review, passing gate, Release and new approval. Reload across advances and verify both diffs, original approvals and history, output digests and adapter counts.
- [ ] 7.2 Run scoped Frontend and full-stack fixtures with UI, security, alternating owners and interrupted second correction. Verify holds, stale evidence refusals, no-writer behavior, exhausted allowances, one-stage progression, immutable history and no fail-open Release.
- [ ] 7.3 Run the offline Harness suite, static checks, both planning scope matrices and strict OpenSpec validation. Record fixture scope, observed outcomes and security qualification evidence for independent review.

## Workflow follow-up

- Run a fresh real-provider E2E after the lifecycle and worker qualification are approved and verified. Preserve the recorded Todo E2E database and artifacts as historical evidence.

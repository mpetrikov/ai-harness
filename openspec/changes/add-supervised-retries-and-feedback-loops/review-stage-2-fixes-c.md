# Stage 2 contract corrections · Block C

`add-supervised-retries-and-feedback-loops` · Revision 4

R1–R3 are implemented and await independent follow-up. Task 2.1 is open.
Production worker admission and live dispatch are closed.

Review basis includes [Revision 4](design.md), [Stage 2 review](review-stage-2.md),
[Block A and the cleanup incident](review-stage-2-fixes-a.md),
[Block B](review-stage-2-fixes-b.md), and the [follow-up findings](review-stage-2-followup.md).

## R1 · Controlled review response and published bytes

**Root cause.** The publisher validated and serialized the controlled
response, but later checks could accept a valid report and matching seal
without checking that either file came from the saved execution text.

**Corrected contract.** The same response parser and serializer derive both
files at publication and seal verification. The verifier matches the computed
digests to the exact reserved paths. Normal completion and interrupted recovery
verify the files against the seal. Reload verifies the link from the response
to the seal. Reuse also verifies the retained files. The saved stage and
dispatch still determine the acquisition method.

**Changed files.** [Reviewer](../../../harness/reviewer.py),
[stage evidence](../../../harness/stage_evidence.py),
[run state](../../../harness/run_state.py), and
[reviewer tests](../../../harness/tests/test_reviewer.py).

**Regression.** `test_review_recovery_rejects_matching_seal_and_files_that_contradict_execution`
covers both verdict changes and a findings substitution. The fixture matches
the complete original execution in its effects verifier. Recovery refused
the changed file and matching seal digest, kept the hold, and activated no
review producer. Restoring the original pair allowed recovery. After success,
a matching change to the file, seal and outcome was refused on reopen.

**Remaining limits.** Controlled response provenance relies on the trusted
execution record and worker effects verifier. This test qualifies that
relationship with a fixture verifier. Production effects verification remains
pending.

## R2 · Current checkpoint version

**Root cause.** Complete claims were mandatory for new deterministic
passes, but the saved record still used version 1. Replay could therefore
accept a structurally complete pass from before the claim check.

**Corrected contract.** The shared checkpoint contract supports version 2
only. The existing lifecycle reducer rejects former versions before
they can authorize recovery or reuse. The SQLite schema remains version 4.
The current checkpoint contract uses the same table, history and outcome
transaction.

**Changed files.** [Lifecycle](../../../harness/lifecycle.py),
[orchestration tests](../../../harness/tests/test_orchestration.py), and
[Stage 1 history fixtures](../../../harness/tests/test_stage1.py).

**Regression.** `test_legacy_gate_pass_with_matching_files_cannot_reload_or_recover`
uses a complete two-file checkpoint with matching bytes and the old version.
Reload and interrupted recovery both refused it. The existing current-pass
test recovered the same interrupted attempt once the exact sealed files
verified again.

**Remaining limits.** Stores containing superseded checkpoint records
require a fresh test run under the pre-release policy. Their saved files
remain available for forensic inspection outside current artifact authority.

## R3 · Physical storage checks for trusted handoff

**Root cause.** Intent and capture writes used a direct helper that bypassed
the physical Git index check in the shared publisher.

**Corrected contract.** Trusted handoff preparation and intent reservation
check the physical storage. The launcher writes the intent through the
existing fresh-file publisher. After cgroup drain, the holder uses a
profile-bound copy of that same publisher for every blob and the capture
manifest. Each write checks the Git index and the original quarantine
directory before installing a fresh file. The holder keeps the existing
mount and drain behavior after runner loss. Quarantine remains evidence
for reconciliation and requires a trusted seal for activation.

**Changed files.** [Trusted import](../../../harness/trusted_import.py),
[restricted worker](../../../harness/restricted_worker.py),
[worker supervisor](../../../harness/worker_supervisor.py), and
[restricted worker tests](../../../harness/tests/test_restricted_worker.py).

**Regression.** `test_late_tracked_handoff_paths_remain_absent` covers
index-only entries for the intent, first blob and capture manifest. The
tracked leaves stayed absent, any existing intent kept its original bytes,
and the attempt remained held without activation.
`test_holder_does_not_recreate_a_removed_quarantine` covers a disposable
directory move, retained intent, and refusal to recreate the old path.
Crash, cancellation and valid workspace tests cover the intact quarantine.

**Remaining limits.** The project lock coordinates Harness operations.
A separate Git process with runner permissions can change the index outside
that lock. A storage conflict stops further capture writes. Evidence already
on disk remains available, while uncaptured tmpfs bytes can be lost when
containment ends.

## Verification

- Six targeted tests on the final tree passed in 24.266 s. Earlier runs
  started before the last supervisor edit finished and hit the expected
  profile identity refusal. The final runs used a stable source digest.
- The full offline suite on the final tree passed all 227 tests in 342.702 s
  with zero skips. This includes 54 cases across Stage 2, restricted worker
  and fake-provider E2E, plus the working OpenCode reviewer configuration
  check. The suite exercised F1–F7 and all four new regression tests.
- A disposable SQLite trigger aborted `run_completed` after a complete v2
  seal. Reopen preserved the hold and showed zero active producers. Recovery
  accepted the original proof after the trigger connection closed.
- Strict OpenSpec validation passed for all five current items.
- Syntax compilation passed for all 11 edited Python files without writing
  bytecode. Scoped diff and whitespace checks included tracked and untracked
  files. The approved specification and design paths had no diff.

Verification used disposable WSL projects for Git, SQLite and capture data,
plus disposable HOME and XDG directories. The native fake-provider E2E used
the pinned OpenCode 1.19.6 Linux ELF and synthetic credentials in the local
sandbox. The working reviewer configuration check used `unshare -Urn`.
Cleanup was limited to test or launcher allocations. The regression for a
missing quarantine moved only a child of its own disposable attempt.

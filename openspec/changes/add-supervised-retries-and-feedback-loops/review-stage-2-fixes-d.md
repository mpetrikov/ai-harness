# Stage 2 contract correction · Block D

`add-supervised-retries-and-feedback-loops` · Revision 4

Block D implements the correction for N1. The finding and the Stage 2
offline acceptance decision await independent review. Stage 2 has 0 of 3
accepted tasks. Task 2.1 remains open, and tasks 2.2 and 2.3 await
acceptance. Stage 3, production worker admission, and live dispatch remain
closed.

The correction follows [AR-06](design.md#ar-06--one-proof-of-production-and-recovery),
the [recorded architecture approval](architecture-review-response.md), and
the [complete attempt publication requirement](specs/workflow-orchestration/spec.md#requirement-complete-attempt-publication-and-original-bindings).
The [independent review](review-stage-2-final.md) raised N1 as the remaining
issue under F6 and R3.

## N1 · Destination checks in enclosing Git worktrees

The former check used `.git` at the project root to decide whether to
read the index. This missed the enclosing index for a generic project in a
subdirectory. A path could be absent from disk and still have an index
entry. Saved agent production also lacked a current destination check.

One Git destination check now locates the nearest enclosing checkout and
verifies its root with Git. The check uses a checkout-relative, literal
path and detects tracked entries at the destination, above it, or beneath
it. An absent `.git` marker at every ancestor permits a non-Git project.
An error inspecting the metadata, verifying the checkout, or reading the
index blocks the operation. The existing rule that the entire
`.harness/artifacts` namespace must stay free of tracked entries applies to
the enclosing index. Revision and source ownership checks keep their
existing exact-root contract. [Shared destination check](../../../harness/artifacts.py)

- Stage and receipt reservations check logical destinations and the
  physical storage namespace. The launcher and holder use the same
  publisher for the intent, quarantine blobs and manifest. Each write
  checks storage before it installs a file. [Stage evidence](../../../harness/stage_evidence.py) · [Approval evidence](../../../harness/approval_evidence.py) · [Holder](../../../harness/worker_supervisor.py)
- Completion and interrupted recovery check destinations again before
  activating a group. Receipt reconciliation checks destinations before
  completing the pending decision. The same checks apply when current
  execution relies on saved outputs or receipts. Historical inspection and
  reads still use the saved identities and bytes. [Run state](../../../harness/run_state.py)
- The project lock covers Harness operations. A separate Git process with
  runner permissions can still change the index between a check and file
  installation. A later check catches a conflict that is present before
  activation, recovery or reuse. A refusal preserves the bytes already
  written and leaves any unresolved attempt held.

## Regression evidence

| Case | Observed result |
| --- | --- |
| Intent, first blob and capture manifest indexed during dispatch | The indexed leaf stayed absent in both standalone and nested projects. Any existing intent kept its exact bytes. The attempt remained held without a producer. |
| Physical stage output indexed before reservation or at publication | Both project layouts refused the write. The early check blocked the handler, the late check left the published path absent, and neither case activated a gate producer. |
| Physical receipt indexed before reservation or during reconciliation | Both layouts refused publication and activation. The pending decision stayed available after interruption, and reconciliation succeeded after the index entry was removed. |
| Nested logical output and receipt paths, and an unreadable index format | Index-only logical collisions blocked work before reservation. A corrupt index caused the publisher to refuse the write. |
| Nested capture indexed after seal and again after success | Finish and recovery refused the sealed attempt. Captured bytes and the hold stayed intact, with no active producer. Removing the index entry allowed recovery of the same attempt. Adding it again blocked current production verification while historical inspection and original output reads still worked. |

[Artifact regressions](../../../harness/tests/test_stage2.py) ·
[Restricted worker regressions](../../../harness/tests/test_restricted_worker.py)

## Verification

The verified working tree is based on
`1678157a1d2cd604e2fe224c47cd06bac9405d26`. The six Python files touched
by Block D have this combined fingerprint.

```sh
sha256sum harness/artifacts.py harness/approval_evidence.py \
  harness/stage_evidence.py harness/run_state.py \
  harness/tests/test_stage2.py harness/tests/test_restricted_worker.py | sha256sum
# 289dbee9faece1b3981dd7bce583739a9e288c9e5bb4f1fd7c2ef89a03c409d3
```

The test runs used WSL2, Bubblewrap, a running user systemd instance, and
disposable Git, SQLite, HOME and XDG fixtures. Native OpenCode 1.19.6 ran
under the offline restricted profile. The separate effective reviewer
configuration check used `unshare -Urn`. The first Stage 2 invocation
used a symlink for the pinned ELF in the test HOME. Runtime verification
refused that path. The rerun used a direct copy of the pinned ELF.

The first full run exposed an Integration regression. A check of logical
templates during reuse refused paths that a writer had legitimately
committed. The final correction checks logical templates at reservation
and rechecks physical destinations during publication, completion,
recovery, and reuse. The focused reruns covered both scopes, missing tests,
changed source, unrelated ancestry, and the complete committed review diff.

| Check | Result |
| --- | --- |
| Targeted N1 and Integration regressions | 9 passed, zero skips, 11.428 s |
| Full committed review diff regression | 1 passed, zero skips, 2.693 s |
| Stage 2 and restricted worker suites | 17 Stage 2 and 31 restricted worker tests passed in the final offline run |
| Native fake-provider E2E | 8 passed in the final offline run |
| Full offline suite | 229 passed, zero skips, 372.676 s |
| Strict OpenSpec validation | 5 of 5 passed |
| Scoped checks | Whitespace checks passed for tracked and new files. All six touched Python files compiled. The approved proposal, design, architecture approval, and specs had empty diffs. The Git index had no staged diff. |

## Acceptance checkpoint

The next operation is independent verification of the N1 correction and
the Stage 2 offline acceptance decision. The task tracker records
implementation separately from acceptance. Production still requires the
approved live profile, scoped credentials and egress, equivalent preflight
and execution controls, attributable effects, and owner authorization.
[Task tracker](tasks.md) · [Session handoff](handoff.md) · [Roadmap](../../../harness/ROADMAP.md)

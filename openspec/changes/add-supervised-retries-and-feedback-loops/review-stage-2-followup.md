# Stage 2 independent follow-up · F1–F7

**CHANGES REQUIRED.** Two recovery cases can activate evidence that does
not meet the current production contract. A third case writes a tracked
handoff file before refusing publication. Stage 3 stays closed pending
offline acceptance.

## Decision

| Scope | Verdict | Basis |
| --- | --- | --- |
| F1 | RESOLVED | Sealed stdin withstands direct and reopened access. |
| F2 | PARTIALLY RESOLVED | Workspace dispatch is bound. Controlled review recovery can contradict the verified response (R1). |
| F3 | PARTIALLY RESOLVED | Fresh passes require complete claims. Earlier weak passes remain admissible (R2). |
| F4 | RESOLVED | The saved Backend plan imports owned source and test evidence from the verified tree. |
| F5 | RESOLVED | The returned retention name, commit and direct target must all match. |
| F6 | PARTIALLY RESOLVED | Final outputs and receipts are covered. Late tracked handoff writes remain possible (R3). |
| F7 | RESOLVED | Holder setup observes owner death, cancellation and the setup deadline. |
| Task 2.1, offline implementation and qualification | CHANGES REQUIRED | Local isolation and writer tests passed. The launcher still needs the R3 storage check. Keep 2.1 open. |
| Task 2.2 | CHANGES REQUIRED | R3 affects fresh physical attempt storage. |
| Task 2.3 | CHANGES REQUIRED | R1 and R2 affect the proof accepted before activation. |
| Stage 2 overall offline acceptance | CHANGES REQUIRED | Repeat the three refusal cases after correction. |
| Production worker admission | BLOCKED | The verifier and approved live profile are pending. Admission and live dispatch remain closed. |
| Readiness for Stage 3 | BLOCKED | The offline findings are the blockers. Revision 4 allows offline Stage 3 after independent Stage 2 acceptance with live dispatch closed. |

## Reviewed state and method

Reviewed the uncommitted tree over `1678157a1d2cd604e2fe224c47cd06bac9405d26`.
Before and after the probes, the 40 modified and untracked files had the
same aggregate SHA-256, excluding this new report.

```text
git ls-files -m -o --exclude-standard -z | sort -z | xargs -0 sha256sum | sha256sum
a7789a6ea84ba79b90ef2c398ccc2585b04c7cbe90ef28a3e0448fde27037a86
```

The review used the [original findings](review-stage-2.md#findings),
[Block A and incident review](review-stage-2-fixes-a.md),
[Block B](review-stage-2-fixes-b.md), [Revision 4](design.md),
[approval response](architecture-review-response.md), [tasks](tasks.md)
and [orchestration delta](specs/workflow-orchestration/spec.md).
The same agent that implemented Block B performed this fresh review.
The additional probes are independent of the reported pass counts.
Separate reviewer sign-off remains pending.

**21 targeted unittest cases passed in 36.216 s, zero skips.** Strict
OpenSpec validation passed for this change. The earlier 223-test result
is from Block B. This review did not repeat the full suite.

The WSL runs used Python 3.12 with bytecode writes disabled, fresh HOME,
XDG and test directories, disposable Git and SQLite projects, and the
pinned native OpenCode binary copied into the temporary HOME. The native
E2E used the local fake endpoint and synthetic tokens. Admission and
effects substitutions were limited to test processes. Additional probes
ran in memory. No real provider or credential was used.

## New findings and required corrections

### R1 · HIGH · Recovered review verdict can contradict the verified response

**Contract.** AR-06 and orchestration lines 44–66 and 123–135 require
the same attributable result at publication, recovery and reuse. The
controlled response is the source of both review files.

**Evidence.** The [controlled publisher](../../../harness/reviewer.py#L33)
derives exact bytes from the execution text. The
[sealed capture check](../../../harness/trusted_import.py#L254) returns
immediately for controlled review without a handoff. The
[report check](../../../harness/stage_evidence.py#L145) validates identity
and a Boolean. It does not compare that Boolean or the findings with the
response recorded in the execution.

In a disposable ReviewerPublicationTests component plan, Integration
passed and Code Review returned a valid negative response. Interrupt
`RunExecution.finish` after the genuine seal. Require the effects verifier
to match the original worker, run, stage, attempt and complete execution.
Changing only the published result from false to true blocked recovery.
Using the test history helper to update only that file's digest in
`artifact_publication` then allowed recovery and reopen. The execution
still said false, the published report said true, the producer sequence
was 7 and holds were empty. This models inconsistent protected evidence.
It does not establish worker access to SQLite or a Release dispatch.

**Minimum fix.** Reuse the existing pure response parser and serializer.
Compare both derived byte digests with their exact reserved bindings and
verified files before success, on recovery and on reuse. Preserve the
workspace prohibition for reviews. Test changed findings and both verdict
directions with unchanged verified execution, plus an intact control.

### R2 · HIGH · Earlier incomplete-claim passes retain current authority

**Contract.** AR-06 and orchestration lines 137–149 require a current
typed checkpoint for the exact group. Earlier unsupported proofs must
fail closed. The pre-release policy permits rejecting them.

**Evidence.** [New publication](../../../harness/stage_evidence.py#L254)
checks all claims. [Replay](../../../harness/lifecycle.py#L231) still
accepts gate pass version 1 in SQLite schema 4. The recorded pass has the
same fields as the pre-fix pass. The old publisher could supply a digest
for an unclaimed member, as demonstrated in the original F3 review.

A synthetic history probe used a generic two-file check, a real start,
a claim for a only, and fresh files a and b. It constructed the pre-fix
v1 manifest with both observed digests and inserted it through the private
checkpoint writer. Reopening showed one hold and zero producers.
Ordinary interrupted recovery completed the run, cleared the hold and
returned b as an output original. This probe models an existing checkpoint.
It deliberately skips the new claim validator when building the fixture.
The current handler path refused missing claims in the targeted suite.

**Minimum fix.** Advance the existing checkpoint version or store version
and refuse the former proof at admission. Keep one supported contract.
Test an old, structurally complete v1 pass with matching files at reload
and recovery, then an interrupted current pass with exact claims. No
second authority record or migration is needed.

### R3 · MEDIUM · Handoff writes can materialize a tracked path

**Contract.** AR-06 requires fresh, untracked physical destinations.
F6 specifically requires coverage of index changes after reservation.

**Evidence.** The [shared publisher](../../../harness/artifacts.py#L67)
checks the storage prefix. The [launcher](../../../harness/restricted_worker.py#L427)
uses a separate fresh write for the intent. The
[holder](../../../harness/worker_supervisor.py#L207) also writes blobs and
capture metadata directly.

In a fresh ignored Git project, the real Python worker fixture paused
after dispatch and before launch. The fixture added an index-only entry
for the reserved `workspace-handoff/intent.json` using the HEAD .gitignore
blob. The file was absent on disk. After worker completion, Git still
listed that path and the intent existed on disk. Seal refused the tracked
storage, one hold remained and the producer map was empty. The observed
write was the intent. Blob and capture paths were inspected in code only.

**Minimum fix.** Apply the existing physical storage check at the trusted
handoff write boundary under the project lock. Cover capture writes while
preserving the holder's ability to retain evidence after runner loss.
Keep Git authority outside the worker. Test late index collisions for the
intent and capture with absent leaves, preserved evidence and zero activation.

## Targeted findings and interaction checks

- **F1, AR-05.** The [supervisor](../../../harness/worker_supervisor.py#L356)
  applies write, grow, shrink and seal locks before opening the read-only
  view and removing the prompt snapshot. The real stdin test checked
  inherited and reopened handles, writable mappings, child access and
  exact bytes. Cancellation before reading and native fake E2E passed.
- **F2, AR-06.** The [dispatch record](../../../harness/run_state.py#L757)
  saves the acquisition method, profile and workspace identity before
  adapter execution. The fixed stage contract requires a handoff even
  when the seal omits it. Tests refused a missing reservation, removal
  after blob corruption and a substituted unused unit at seal, finish,
  recovery and successful-state reload. Exact restoration recovered the
  original attempt. The three-role interrupted review test passed. R1
  covers a mismatch outside those tests.
- **F3, AR-06.** The two-file regression injected the unclaimed member
  after handler return. Missing, extra, wrong-path and wrong-digest claims
  all failed before the first final file. Revisions and reused originals
  have separate checks. R2 concerns already recorded passes.
- **F4, AR-05/06/09.** [Trusted import](../../../harness/trusted_import.py#L161)
  recomputes the owned delta and selects changed bytes from source and
  unchanged bytes from retained Git. The saved SDLC Backend test used a
  real restricted Python writer after fixture approvals. Tracked edit,
  mode change, unchanged test and fresh report passed. Duplicate output
  bytes, empty delta, unowned edits and wrong category failed. The
  separate delta test covered add, edit and delete. Canonical checkout
  restoration, operator commit chains and full Integration reconciliation
  remain task 5.2. Writer success recovery remains gated.
- **F5, AR-05/09.** The [retention check](../../../harness/artifacts.py#L195)
  compares the returned name, object ID and empty symbolic target together.
  The exact packed ref passed. A sole packed child at the same commit and
  a symbolic ref failed.
- **F6, AR-06.** The physical output and receipt regressions passed at
  reservation, late write and pending reconciliation. The receipt could
  reconcile after the test removed its own index collision. R3 concerns
  earlier writes in the same physical storage.
- **F7, AR-05.** The [holder](../../../harness/worker_supervisor.py#L255)
  observes runner identity, pidfd, cancellation and deadline during both
  setup waits. Tests covered a silent peer, runner death before service
  with a duplicate lease, cancellation around transfer, runner death
  around readiness and runner or supervisor death before capture. After
  transfer the holder waits for cgroup drain. Quarantine alone granted
  no authority. Loss of the holder or host remains outside this proof.

**Atomic activation.** The two-member publication substitution test and
sealed crash recovery test passed. An additional positive control used
complete claims and a temporary SQLite trigger aborting insertion of
`run_completed`. After failed finish and reopen the attempt retained its
hold, with zero producers and incomplete status. Recovery after closing
the trigger connection completed the same attempt and cleared the hold.
R1 and R2 concern the proof entering this transaction. The rollback itself
worked.

## Cleanup incident follow-up

Reviewed the [limited incident record](review-stage-2-fixes-a.md#limited-incident-review--test-cleanup-in-wsl),
[staging guards](../../../harness/tests/test_restricted_worker.py#L78),
the two SIGKILL fixtures, holder cleanup, disposable fixture file removal
and the sandbox probe. The former parent-derived recursive callback is
absent. The no-handoff test allocates staging in the parent and checks the
exact resolved path before supervisor use. The pre-service test observes
the reported path. The holder checks the private prefix, owner, mode and
original inode before removal. Other no-handoff supervisor removal sites
rely on the launcher-supplied directory.

Both guard tests passed. Refusal checks used path comparisons and disposable
sentinels, including a symlink replacement. No system directory was supplied
to a deletion operation. In the reviewed runs, host teardown was scoped to
explicit test or launcher allocations. Probe file removal took place in
isolated scratch storage. The original incident's per-entry impact remains
unknown. These checks cannot reconstruct the former contents of /tmp.

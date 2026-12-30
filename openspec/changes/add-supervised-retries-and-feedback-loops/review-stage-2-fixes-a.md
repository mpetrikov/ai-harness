# Stage 2 review fixes · Block A

`add-supervised-retries-and-feedback-loops` · Revision 4 · [Stage 2 review](review-stage-2.md)

Block A implements F1 and F7 for the offline restricted worker. Both findings
await independent follow-up review. Task 2.1 remains open. Production
admission and live dispatch remain gated. F2–F6 remain outside this block.

## F1 · Read-only prompt input

**Root cause.** Bubblewrap inherited FD 0 from a host staging file opened for
reading. The descriptor mode limited operations through that handle only.
The same backing file could be reopened through sandbox procfs. Its bytes and
size were mutable on a host filesystem outside the attempt workspace quota.

**Fix.** The supervisor copies the bounded prompt to a `memfd` and installs
`F_SEAL_WRITE`, `F_SEAL_GROW`, `F_SEAL_SHRINK`, and `F_SEAL_SEAL` before
starting Bubblewrap. It unlinks the private prompt snapshot and supplies a
read-only view of the sealed inode on stdin. The request records whether a
prompt is expected. Prompt-free invocations keep `/dev/null` on stdin. The
launch and cancellation pipe stays separate. The existing 2 MiB admission
limit still applies.

**Changed files.** The launcher records prompt presence in
[`restricted_worker.py`](../../../harness/restricted_worker.py). The
supervisor seals and opens the input in
[`worker_supervisor.py`](../../../harness/worker_supervisor.py). The real
worker test and its probe are in
[`test_restricted_worker.py`](../../../harness/tests/test_restricted_worker.py)
and [`restricted_worker_probe.py`](../../../harness/tests/fixtures/restricted_worker_probe.py).

**Evidence.** `test_prompt_is_immutable_through_inherited_and_reopened_stdin`
checks the read-only handle, duplicate handles, both `/proc/self/fd/0` and
`/dev/stdin`, and a forked child. When an alias can be opened, the probe checks
that it refers to the same sealed inode and rejects overwrite, shrink, grow,
truncate-on-open, and shared writable mapping. The child and parent see the
same size and bytes. The parent also consumes the exact prompt to EOF. Native
OpenCode tests cover version and role preflight and prompt submission to the
in-sandbox fake endpoint. The Python worker exercises cancellation before
reading the prompt.

**Remaining limits.** The prompt remains readable by the worker and its
descendants by design. A private host snapshot exists until the supervisor
seals the prompt or staging is cleaned. These checks apply to the pinned
Linux profile and synthetic inputs.

## F7 · Holder ownership before workspace transfer

**Root cause.** The detached holder waited for a socket connection or a
descriptor until the full invocation deadline. Before the transient service
started, no helper checked runner liveness. A runner killed in this window
could leave the holder waiting and skip deletion of private staging.

**Fix.** The holder checks the recorded runner PID and process start time and
watches its `pidfd` and cancellation pipe during both accept and descriptor
receipt. This setup phase expires at the earlier of five seconds and the
invocation deadline. On the handoff path, the launcher starts the holder
before writing the prompt, verified input bytes, and writer source bytes to
staging. If setup ends before transfer, the holder can clean only the original
private `/tmp/harness-worker-*` directory. It checks the directory owner,
mode, and inode before removal. A successful transfer shifts the holder to
the existing cgroup drain and capture path. Loss of the runner or of the
acknowledgment leaves the mount pinned through verified writer termination.
Quarantine and run evidence remain available for reconciliation. Cleanup and
capture alone grant no recovery authority.

**Changed files.** [`restricted_worker.py`](../../../harness/restricted_worker.py)
starts the holder, provisions the cancellation pipe, and orders snapshot
writes. [`worker_supervisor.py`](../../../harness/worker_supervisor.py)
enforces the setup deadline, watches the runner, and limits staging cleanup.
[`test_restricted_worker.py`](../../../harness/tests/test_restricted_worker.py)
covers the crash and cancellation boundaries.

**Evidence.**

- `test_runner_sigkill_before_service_reaps_holder_and_removes_only_staging`
  observes the real holder and the staged prompt and original before stopping
  the runner with `SIGKILL`. A duplicate write end of the cancellation pipe
  stays open. The holder
  exits within the two-second observation window, staging disappears, and no
  service cgroup appears. The saved intent, original input, and active hold
  survive. Recovery refuses success.
- `test_holder_setup_is_bounded_when_peer_connects_without_sending_mount`
  uses an actual holder and a silent socket peer. The shortened test setup
  deadline expires while the runner is alive. The socket and staging go
  away, and the intent and hold remain.
- `test_cancelling_handoff_before_offer_and_before_prompt_read_preserves_attempt`
  checks EOF-driven holder exit before transfer. After transfer, it cancels
  an actual worker that has produced output and is waiting before reading
  stdin. The cgroup drains and the holder preserves the report bytes without
  a successful handoff. Both paths keep the hold.
- `test_runner_or_supervisor_sigkill_before_capture_preserves_quarantined_bytes`
  covers runner loss after workspace transfer and before launch approval,
  and runner or supervisor loss with an actual writer running. The holder
  captures after cgroup drain. Capture without the existing trusted seal
  remains insufficient for recovery. The normal handoff test also confirms
  publication and recovery from an intact seal.

**Remaining limits.** The pre-service holder covers invocations with a
workspace handoff. A crash before that helper starts can leave runtime copies
and launch metadata. Invocations without a handoff still rely on normal
runner cleanup before supervisor start. Loss of the holder or host can lose
uncaptured tmpfs data. Unknown termination can keep a transferred mount held
for reconciliation. Local process exit supplies no proof of remote finality.

## Verification

The runs used Ubuntu 24.04 on WSL2 kernel
`6.6.87.2-microsoft-standard-WSL2`, Bubblewrap `0.9.0-1ubuntu0.3`, systemd
`255.4-1ubuntu8.18`, and Python 3.12. The local OpenCode 1.19.6 Linux ELF
matched `aab0a58cd7fc5a1f17495b76c08e79989d331653d8b63156aca2f6e9e36d1173`.
All four host executable hashes matched the existing pins. Provider traffic
in the E2E suite used only the local fake endpoint and synthetic tokens.
Fixture-only verifier substitutions stayed inside the tests.

- Focused F1/F7 regression selection. **5 passed**, including the expanded
  pre-launch and post-launch `SIGKILL` cases.
- `TMPDIR=/dev/shm python3.12 -B -m unittest -v harness.tests.test_restricted_worker harness.tests.test_fake_provider_e2e harness.tests.test_stage2`.
  **42 passed** with no skips. This includes 23 restricted worker tests,
  8 fake-provider E2E tests, and 11 Stage 2 admission and recovery tests.
- `openspec validate add-supervised-retries-and-feedback-loops --strict`.
  **Passed.**
- Scoped diff review covered the four implementation and test files above
  and this report. The files were untracked, so whitespace checks included
  `git diff --no-index --check -- /dev/null <file>` for each, with no
  whitespace diagnostics. The review
  checked that cgroup quotas, namespace and seccomp restrictions, the launch
  gate, capture checks, the trusted publication seal, and persisted holds
  still govern their respective boundaries.

## Limited incident review · test cleanup in WSL

**Root cause.** The Block A fixture intercepted `Popen(systemd-run)` before
launch. The service command ended with the supervisor script, its staging
directory, and the unit name. `command[-2]` was already the directory
`/tmp/harness-worker-…`. The fixture took `.parent`, registered `/tmp` as a
recursive `shutil.rmtree` target with `ignore_errors=True`, and then failed
to read `/tmp/prompt`. The registered callback ran while unwinding the test.
It relied on an inferred path and had no check against a directory allocated
to that test.

**Confirmed impact and uncertainty.** The first focused run logged the
missing `/tmp/prompt`. Later tests in that process failed to locate the
previously created class runtime at `/tmp/tmpu50nb_ji`, which contained the
disposable Python fixture archive. This confirms loss of at least that
directory. The logs contain no per-entry deletion record or pre-incident
inventory of `/tmp`. They cannot establish what else was removed. The
directory `/tmp` itself was present with owner `root` and mode `1777` after
the run and during this review. System files were left alone during this
review. There was no global cleanup or automatic restoration.

**Repository and runtime.** `HEAD` is still
`1678157a1d2cd604e2fe224c47cd06bac9405d26`. The recorded Git path status
before and after the incident showed the same existing working-tree changes.
The current status still contains those changes and the Block A report.
These status checks establish path-level continuity. They do not supply
a byte-for-byte pre-incident snapshot of the dirty working tree. The WSL
kernel, Bubblewrap and systemd versions match the Block A environment. The
systemd user manager is running and `/run/user/1000/bus` is a socket owned by
the runner. The four host binaries and the native OpenCode ELF match their
pins. The real worker and native OpenCode version and role preflight passed
again using fresh disposable fixtures. [Block A verification](#verification)

**Fixture audit and guard.** The audit covered the restricted worker,
fake-provider E2E and Stage 2 test modules and both Stage 2 probe scripts.
`test_runner_sigkill_before_and_after_readiness` had a second direct
`rmtree` fallback using a directory received from the child over IPC. The
parent now allocates staging as an explicit child of its own
`TemporaryDirectory`, before forking. The no-handoff test validates the exact
allocated path and its resolved location before passing it to the real
supervisor. The parent's saved context owns teardown even after `SIGKILL`.
The child reports only the unit name. Existing test and class temporary
contexts clean their own allocations. The probe's other deletions are
isolated filesystem checks inside Bubblewrap or edits to disposable workspace
files. No other host-side recursive cleanup of a reported path was found in
the audited fixtures. The earlier broken cleanup callback remains removed.
[`test_restricted_worker.py`](../../../harness/tests/test_restricted_worker.py)

**Regression evidence.** Five tests passed without skips. Two guard tests
accepted the exact staging directory and rejected `/`, `/tmp`, the owning
directory, a separate disposable directory, a sibling, a descendant, a
path containing `..`, and a symlink replacement. The rejection cases called
only the guard and verified that the separate disposable sentinel survived.
The other three tests exercised actual runner SIGKILL before and after launch
authorisation, holder cleanup before service start, and native OpenCode
version and role preflight. The incident review made no provider requests.
Production code, the OpenSpec task tracker and F2–F6 are outside this review.

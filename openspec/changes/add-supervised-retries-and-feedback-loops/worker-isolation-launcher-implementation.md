# Stage 2.1.B/C · Offline restricted worker launcher

The launcher runs pinned Linux OpenCode 1.19.6 in Bubblewrap on the qualified
Ubuntu 24.04 WSL2 runtime. It uses the socket filter and systemd user cgroup
mechanisms from the [runtime qualification](worker-isolation-runtime-qualification.md).
Task 2.1 stays open. The supervised CLI and Python service keep the existing
closed worker admission and effect verification gates.

## Execution boundary

- The runner passes a `RestrictedWorker` callable as the existing
  `OpenCodeAdapter(..., runner=...)` process runner. The adapter retains its
  request, result, role validation and total timeout contracts. Each subprocess
  invocation gets a fresh service and workspace. A launcher instance allows one
  invocation at a time. An unknown cgroup state blocks later calls on that
  instance.
- Trusted runner configuration supplies the expected profile and verified
  input digests. The profile identity covers the launcher, supervisor, runtime
  pins, limits, namespace flags, environment and seccomp program. The reference
  profile pins the qualified kernel, Bubblewrap, systemd clients, Python,
  native OpenCode ELF and its loader and libraries. The runner verifies the
  identities and copies the worker runtime and inputs into a private staging
  directory. It constructs the mount list from that staged material. It
  refuses mismatches before the worker can start.
- OpenCode reads an explicit, trusted `opencode.json` with a limited role schema.
  It starts in `/inputs/project` with read-only inputs and a fresh HOME, XDG
  directories and temp directory. Project config discovery, default plugins,
  model fetches and auto-update are disabled. The config rejects plugin,
  provider and MCP settings. The service receives no worker config or
  credentials from the caller's environment. The canonical checkout, Git,
  SQLite, lock, history, receipts, host sockets and Windows mounts are outside
  the mount view. The worker receives only controlled stdio.
- The launcher uses explicit namespaces, a sandbox procfs, a read-only root
  and minimal read-only device mount. The private network namespace has no
  provider route. x86-64 seccomp restricts both socket creation syscalls to
  Unix, IPv4 and IPv6, blocking AF_VSOCK, AF_PACKET and AF_NETLINK. It also
  blocks all three io_uring syscalls and rejects alternate syscall ABIs.
- The transient systemd user service mounts a fresh tmpfs with
  `size` and `nr_inodes` and binds it as `/work`. The service and controller
  both verify cgroup limits before release. The supervisor verifies the tmpfs
  size, inode count and mount flags. HOME, caches and temp share the same
  block and inode budget. The combined stdout and stderr cap is enforced
  while the worker runs.
- The supervisor checks its unit membership and opens a pidfd for the verified
  runner process before waiting for a launch byte. It monitors both the runner
  pidfd and the control pipe during Bubblewrap setup and execution. The PID
  namespace and `--die-with-parent` control detached descendants. Systemd
  provides a service start and runtime deadline and control-group cleanup.
  The supervisor checks that it is the only remaining cgroup member before
  writing captured streams. The controller checks for an empty cgroup before
  reading them. Any unverified completion prevents stream capture by the
  controller and supplies no artifact or effect authority.

| Limit | Reference offline profile | Resource test profile |
| --- | ---: | ---: |
| Workspace blocks | 8 MiB | 2 MiB |
| Workspace inodes, including infrastructure directories | 512 | 64 |
| Combined stdout and stderr | 128 KiB | 32 KiB |
| Cgroup tasks, including launcher processes and threads | 64 | 14 |
| Cgroup memory | 512 MiB | 96 MiB |
| Cgroup swap | 0 | 0 |
| CPU quota per 100 ms period | 100 ms | 50 ms |

The caller's existing deadline also covers runtime staging and role preflight.
The runner limits input snapshots to 1,024 entries and 32 MiB and stdin to 2 MiB.

## Verification

All probes used disposable Linux data. The canonical state fixture was a new
Git repository with a retention ref, a SQLite WAL database, a held file lock,
historical evidence and receipts. The tests asserted errno values during the
worker's attempted operations and confirmed the original ref, lock and bytes
afterward.

| Area | Observed result |
| --- | --- |
| Runtime, profile, input and cgroup mismatch | Refused before worker release. An injected loss of cgroup verification suppressed capture and blocked reuse. |
| Reads and writes | Trusted bytes were readable. Attempts to overwrite, delete, chmod, rename or link them failed. Protected state, host paths, WSL interop paths and inherited FD canaries were inaccessible. |
| Offline isolation | Host Unix sockets, direct IPv4 and IPv6 connections and a UDP DNS attempt failed. AF_VSOCK, AF_PACKET, AF_NETLINK and io_uring entry points returned EAFNOSUPPORT. Nested user namespaces were refused. |
| Workspace and output exhaustion | Tmpfs block and inode exhaustion returned ENOSPC and released capacity after deletion. Two streams of 24 KiB each exceeded a 32 KiB combined cap and produced no accepted output. |
| Task, memory and CPU limits | Fork returned EAGAIN, the memory canary received SIGKILL, and the kernel counters showed task refusal, an OOM kill and CPU throttling. |
| Success, failure, timeout and cancellation | A setsid and double-fork descendant died in each case. The test observed exited pidfds and an empty or collected cgroup. It also checked partial timeout output with both worker streams closed. |
| Runner SIGKILL | Before launch release, only the supervisor was present. After worker startup, both fixture processes were present. In both cases the observed pidfds exited and the cgroup drained, even with a duplicate control FD held open by the test. |
| OpenCode | The real ELF reported 1.19.6 and listed the trusted primary role. The adapter refused an ambient-only role before prompt launch. The project plugin canary and ambient config had no effect. |

Reproduce on the qualified WSL2 runtime with the existing systemd user manager
and pinned packages. Put the verified Linux OpenCode on `PATH` for the
existing reviewer permission test.

```bash
python3.12 -B -m unittest harness.tests.test_restricted_worker -v
python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
git diff --check
```

The 13 launcher tests passed. Strict OpenSpec validation passed all five
items. Static parsing passed for all four new Python files. The scoped
whitespace check reported no errors in the five new files. The workspace-wide
`git diff --check` reported pre-existing CRLF changes in `.gitignore`,
`AGENTS.md` and `harness/workflows/sdlc.md`. The workspace-wide check passed
with `git -c core.whitespace=cr-at-eol diff --check`.

The full discovery run completed 195 tests and reported three subtest
failures in the existing effective reviewer permissions test. The working
`opencode.jsonc` config declares those reviewers as `primary` and grants
selected Git commands. The test expects `all` and a blanket bash denial.
The same test failed with the pinned Linux executable and the working config.
It passed with the HEAD config in a disposable fixture.

A second full run with the pinned Linux executable and `TMPDIR=/dev/shm`
also had one SQLite file-set assertion fail in
`test_rejects_weakened_sdlc_before_create_and_on_reload`. That test passed
in the default full run and in isolated reruns with both temp locations.

## Scope review and remaining work

The code review covered the mount allowlist, runtime pins, offline filter,
control FD and pidfd lifetime, kernel quotas and fail-closed capture. The
implementation adds the launcher, its supervisor, tests and their probe.
Lifecycle, artifact publication and effect reconciliation continue to use
the Stage 1 and Stage 2 authority checks in the approved design.
[Reused contracts](../../specs/agent-execution/spec.md)
· [Worker boundary and publication](design.md#ar-05--worker-trust-boundary)

The tmpfs is scratch space. It disappears with the unit's mount namespace.
Its byte cap covers allocated blocks. Future file handoff must check logical
file sizes and the complete output group. A hard kill outside the supervisor's
lifetime can leave a private staging directory under `/tmp`. Such a directory
carries no publication authority. The scope here covers the offline launcher
and OpenCode startup and role listing. The OpenCode `run` command, provider
requests, OAuth refresh and worker-file import are outside this verification.

The next step is to review the offline launcher and qualify a bounded,
runner-owned output handoff on disposable data. Verify ownership, full-group
validation and sealing after writer shutdown, including interruption before
the seal. Keep production dispatch closed through independent Stage 2
acceptance and the remaining task 2.1 qualification.

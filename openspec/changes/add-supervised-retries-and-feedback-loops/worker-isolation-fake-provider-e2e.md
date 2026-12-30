# Stage 2.1.D · Restricted OpenCode and fake provider

The offline path passed from the trusted runner through native OpenCode
and a local fake provider to a sealed output group and a committed SQLite
outcome. The evidence is ready for independent Stage 2 review. Task 2.1
remains open. Production worker admission and live dispatch are closed.
[Revision 4](architecture-review-response.md) · [Task 2.1](tasks.md#2-worker-boundary-and-trusted-production)

## Profile and execution path

- Ubuntu 24.04 x86-64 on WSL2 kernel `6.6.87.2-microsoft-standard-WSL2`.
  Bubblewrap `0.9.0-1ubuntu0.3`, systemd `255.4-1ubuntu8.18`, Python 3.12.3,
  and native Linux OpenCode 1.19.6 were already installed. The OpenCode ELF
  pin was `aab0a58cd7fc5a1f17495b76c08e79989d331653d8b63156aca2f6e9e36d1173`.
  No packages or system settings changed. [Runtime qualification](worker-isolation-runtime-qualification.md)
- The test profile binds the fake-provider script by digest. It accepts only
  the fixed OpenAI-compatible configuration at `127.0.0.1:18439/v1` and
  the synthetic author and title models. The test server and OpenCode run in
  the existing Bubblewrap network namespace and cgroup v2 service under
  the existing seccomp filter. The service uses private HOME, XDG and
  temporary directories, a fixed environment, read-only inputs and bounded
  writable workspace. Project config discovery, ambient plugins, MCP,
  model catalog fetch and auto-update are excluded.
  [Launcher](../../../harness/restricted_worker.py) · [Launcher verification](worker-isolation-launcher-implementation.md)
- `RunExecution` reserved the attempt and prepared the workspace. The
  existing `OpenCodeAdapter` called `RestrictedWorker` for preflight and
  execution. Native OpenCode performed the writes returned as tool calls
  by the fixture. The existing workspace holder captured after the cgroup
  drained. The trusted importer checked the complete group and the runner
  wrote the existing seal. Tests grant admission and verify effects only
  for the disposable attempt. The fixture request trace grants no
  production authority. [Fake fixture](../../../harness/tests/fixtures/fake_provider.py)
  · [E2E tests](../../../harness/tests/test_fake_provider_e2e.py)
  · [Trusted import](worker-isolation-trusted-import.md)

## Confirmed guarantees

| Area | Evidence |
| --- | --- |
| Role and model | The exact primary role and its system prompt reached the fixture. Preflight and execution loaded the same trusted role and model configuration. Preflight sent zero provider requests. The three authenticated requests in the successful execution were the title, the author's two writes, and the author's follow-up. The adapter continues to leave actual model metadata unset as specified for this OpenCode stream. |
| Fail-closed selection | Missing, subagent-only and ambient-only roles stopped in preflight with zero requests. A model override stopped after preflight and before prompt launch. Endpoint, MCP, fixture, runtime and profile mismatches stopped before worker start. The full suite also verified rejection when OpenCode reports a role fallback. |
| Network | The active profile had only private loopback and no external route. IPv4 and IPv6 attempts to reserved test addresses, a UDP DNS probe and a probe to the WSL host gateway received `ENETUNREACH`. The worker's connection to the host loopback listener received `ECONNREFUSED`. The Windows mount and WSL driver paths were absent. Socket and socketpair creation for `AF_VSOCK`, `AF_PACKET` and `AF_NETLINK` and the three io_uring syscalls returned `EAFNOSUPPORT`. The existing launcher adversarial tests also passed for host Unix sockets, inherited handles and detached descendants. |
| Credentials | Synthetic access tokens succeeded at the allowed endpoint. A wrong token produced HTTP 401. The isolated driver exchanged a synthetic refresh token for its replacement access token before execution. That test saw one local refresh and two authenticated model requests. Canary values stayed within the disposable trusted inputs and sandbox credential path. Checks found no raw canary in the captured CLI streams, project files, SQLite state, quarantine or published artifacts. |
| Reviewer permissions | The restricted synthetic reviewer ran as a primary role. The effective rules denied edit, bash and delegation. Its provider request advertised none of the corresponding tools. |
| Import and activation | Both invocation cgroups drained, the worker read the retained original, and the runner imported two output files with the expected bytes. The sealed attempt was still in progress with no active files before the outcome transaction. A reload after commit showed both active files together. |

## Failure and recovery evidence

| Scenario | Result |
| --- | --- |
| Provider unavailable | With no fixture listener, the native execution reached its shared deadline and the attempt closed as timed out with a hold. |
| Authentication rejection or malformed SSE | Each failed execution retained its hold and activated no output. |
| Timeout, cancellation or native crash | A stalled stream reached the deadline. A separate cancellation occurred after a connection to the endpoint was established. The crash fixture killed the native child and reported exit 137. The cgroups drained, and the attempts kept their holds. |
| Unknown termination | With the runner's cgroup confirmation withheld, the worker exposed no completed handoff, blocked reuse, and the attempt stayed unresolved. Success recovery refused operator-only stop evidence. |
| Partial, undeclared or unverified group | The runner refused a one-file group, a complete group with an extra file, and a valid group without a verified effect record. Quarantined bytes were retained. None supplied an active artifact or a recoverable success. Existing sealed recovery and interruption tests passed. |

The first native timeout run found a WSL cleanup race. The systemd stop
job completed while `cgroup.events` still reported `populated 1` and
`cgroup.procs` was already empty. The launcher now waits up to three
additional seconds for the kernel to confirm the cgroup is empty.
If proof stays unavailable, it still refuses capture and treats the
invocation as unknown. [Cleanup check](../../../harness/restricted_worker.py#L523)

## Regression checks

The normative reviewer requirement denies editing, shell execution and
delegation. The execution requirement permits a named role that can run
as a primary agent. The native listing confirmed `primary` for all
three working reviewers. Their effective edit and delegation rules were
denials. In the initial run, later bash rules allowed selected Git
commands, including `git status`. All three working-config subtests
failed on bash permissions. The [working config](../../../opencode.jsonc)
now uses `"bash": "deny"` for each reviewer. The scoped comparison found
exactly three changes to the earlier working config, one bash rule per
reviewer. Models, reasoning variants, modes and all other permissions
retain their previous values.

The existing regression test accepts both runnable modes, `primary` and
`all`. It requires blanket denials for `edit`, `bash` and `task` and
rejects any later rule that would override them. Pinned OpenCode
1.19.6 confirmed that the three `primary` reviewers pass this check
with the corrected working configuration.
[Review permission requirement](../../specs/workflow-orchestration/spec.md#requirement-scoped-independent-review-report-publication)
· [Role requirement](../../specs/agent-execution/spec.md#requirement-opencode-role-and-model-selection)
· [Reviewer test](../../../harness/tests/test_reviewer.py#L508)

The Stage 1 test now closes its initial SQLite reader before taking the
file-set snapshot. The previous context manager left the connection
open, so collection could remove WAL and SHM after the snapshot.
The original crash scenarios and assertions ran in both suites. The
affected test also passed three times with forced collection just before
`advance()`. [Stage 1 fixture](../../../harness/tests/test_stage1.py#L132)

## Verification

- Focused integration, adversarial and WAL tests passed **59/59**, including
  all eight new fake-provider tests.
- The initial full offline discovery passed **209/209** with `TMPDIR=/dev/shm`. The
  disposable copy used the committed `opencode.jsonc` blob
  `a049aa1c941d43cbf04e8359103d66c43f2985c3` with agent modes set to
  `primary` and the normative reviewer denials intact. The standalone
  reviewer probe ran the pinned executable via `unshare -Urn`. A separate
  run against the working configuration produced the three expected
  reviewer subtest failures.
- After the reviewer correction, the focused reviewer suite passed
  **20/20**. It covered the effective rules from the actual working
  configuration and the restricted reviewer request to the fake provider.
  Full offline discovery then passed **209/209** from the working tree
  with corrected `opencode.jsonc` blob
  `a52d87e84c8cc2d888b32b668c95215059def084` and `TMPDIR=/dev/shm`.
  Strict OpenSpec validation passed **5/5**. Scoped diff review and
  whitespace checks passed for the working config and this report.
- Strict OpenSpec validation passed **5/5**. Scoped diff review,
  whitespace checks and static parsing of the six scoped Python files passed.

Run the checks from the repository root on the pinned WSL profile.
Use an `opencode` wrapper on PATH that starts the pinned Linux ELF via
`unshare -Urn` for the standalone effective permissions check.

```bash
TMPDIR=/dev/shm python3.12 -B -m unittest \
  harness.tests.test_reviewer \
  harness.tests.test_fake_provider_e2e.FakeProviderE2ETest.test_native_reviewer_permissions_and_test_token_refresh -v
TMPDIR=/dev/shm python3.12 -B -m unittest \
  harness.tests.test_fake_provider_e2e harness.tests.test_restricted_worker \
  harness.tests.test_stage2 harness.tests.test_stage1 -v
TMPDIR=/dev/shm python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
```

## Unverified guarantees and remaining gates

- Built-in OpenAI OAuth compatibility, real OAuth refresh and revocation,
  and DeepSeek API key scope and endpoint compatibility remain unverified.
  The synthetic refresh exercises only the local driver and fake service.
  The canary checks cover the tested fixture boundary. They give no
  general secrecy guarantee for a credential exposed to arbitrary
  processes in the same worker.
- A live profile needs separately approved, enforced egress and credential
  controls. Bind them to the provider, endpoint, model and permitted
  operation. Cover IPv4 and IPv6, DNS, redirects, local and Windows services,
  plugin loading, token scope, refresh and revocation, and access to stored
  credentials. Verify the same effective profile during role preflight and
  execution. Keep broad secrets out of the worker and obtain attributable
  provider finality before clearing an uncertain external effect.
- Production admission needs a trusted profile and
  effect verifier at the ordinary runner boundary. The synthetic test
  gate and fake-service trace carry no such authority.
- Independent Stage 2 review can evaluate the offline profile, the
  cgroup cleanup change, the retained workspace and the seal now.
  Acceptance and production dispatch remain gated on that review and
  the open live qualification work. [Preflight matrix](worker-isolation-preflight.md#qualification-test-matrix)
  · [Worker boundary](design.md#ar-05--worker-trust-boundary)

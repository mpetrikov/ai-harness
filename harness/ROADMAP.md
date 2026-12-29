# ai-harness development roadmap

Harness provides infrastructure for controlled AI execution in one codebase.
SDLC Harness is the first specialized workflow and currently supports
supervised software development.

## Platform vision

The platform will support five domains as their workflows are validated:

- **SDLC Harness** for software engineering from requirements to release preparation.
- **AI Agent Harness** for agent development, evaluation, and optimization.
- **Content Harness** for text, audio, and video production.
- **Product Management and Experimentation** for hypotheses, metrics, experiments, and analysis.
- **Marketing and Growth** for marketing workflows and product growth.

The first priority is the **Autonomous SDLC Loop**. Practical work on EN Study
through OpenCode exposed the need to drive a complete OpenSpec lifecycle in
one controlled run. The second priority is the **Management Agent Runtime
and CTO MVP**, an interactive development lead for a specific project.

## Completed

1. WSL2 development environment.
2. OpenSpec initialization.
3. Shared [AGENTS.md](../AGENTS.md) instructions.
4. OpenAI and DeepSeek provider configuration.
5. [SDLC workflow](workflows/sdlc.md) design.
6. Reusable [agent roles](roles/).
7. Herdr integration and smoke testing. [Herdr adapter task 3.2](../openspec/changes/add-herdr-execution-adapter/tasks.md#3-integration-verification) tracks documentation of the original smoke test (foundation review L3).

The independent foundational review passed on revision `f3cd79e` for the implemented scope of milestones 1–7. All mandatory findings are closed, including M1 and M4. L3 remains tracked in Herdr adapter task 3.2. See the [Stage 5 review](../openspec/changes/archive/2026-12-23-fix-foundational-workflow-contracts/review-astra-stage5.md).

## In progress

### 8. SDLC orchestration

- [x] [Workflow planning engine](../openspec/specs/workflow-planning/spec.md). OpenCode and Herdr plans include stage dependencies, artifact handoffs, and approval gates.
- [x] OpenCode execution adapter.

#### Minimal supervised OpenCode orchestration

Implemented and independently reviewed. [Astra Stage 9](../openspec/changes/archive/2026-12-23-add-supervised-opencode-orchestration/review-astra-stage9.md) passed on revision `d301609` with all findings resolved. See the [workflow orchestration specification](../openspec/specs/workflow-orchestration/spec.md).

- [x] Persistent execution state.
- [x] Sequential SDLC orchestrator. Each explicit advance runs at most one stage and verifies original artifact evidence before continuing.
- [x] Runtime approval gates. Operators review original evidence and record a decision before dependent stages can run.
- [x] [Recovery and state consistency](../openspec/changes/archive/2026-12-23-add-supervised-opencode-orchestration/tasks.md#4-recovery--state-consistency). SQLite format 2 validates stage history and verifies interrupted attempts before recording completion.
- [x] [Artifact provenance and deterministic gates](../openspec/changes/archive/2026-12-23-add-supervised-opencode-orchestration/tasks.md#5-artifact-provenance--deterministic-gates). Integration verifies committed implementation evidence. Independent reports carry attempt identity, and stale gate evidence blocks dependent work.
- [x] [Approval lifecycle and release integrity](../openspec/changes/archive/2026-12-23-add-supervised-opencode-orchestration/tasks.md#6-approval-lifecycle--release-integrity). Release approval covers the integrated commit and quality evidence. SQLite preserves decisions and invalidations and supports explicit receipt reconciliation.
- [x] [Operator and agent contracts](../openspec/changes/archive/2026-12-23-add-supervised-opencode-orchestration/tasks.md#7-operator--agent-contracts). OpenCode validates timeouts before recording an attempt. QA and review requests include the JSON report contract for the current attempt and revision.
- [x] [Execution invariant hardening](../openspec/changes/archive/2026-12-23-add-supervised-opencode-orchestration/tasks.md#8-execution-invariant-hardening). The runner validates saved outcomes and agent production evidence, checks the integrated revision for indirect dependents, and requires typed check and approval decisions. All 123 offline tests and strict OpenSpec validation passed.
- [x] [Gate evidence compatibility](../openspec/changes/archive/2026-12-23-add-supervised-opencode-orchestration/tasks.md#9-gate-evidence-compatibility). Versioned deterministic gate passes support supervised recovery. Older passes remain inspectable and cannot authorize work. All 127 offline tests and strict OpenSpec validation passed.
- [x] [Reviewer permissions and report publication](../openspec/changes/archive/2026-12-23-fix-foundational-workflow-contracts/tasks.md#1-reviewer-permissions-h1). Code, design, and security reviewers keep read-only permissions. Harness validates both outputs from the current attempt and publishes them at the stage's mapped paths. All 140 offline tests and strict OpenSpec validation passed.
- [x] [Original artifact handoffs](../openspec/changes/archive/2026-12-23-fix-foundational-workflow-contracts/tasks.md#2-original-artifact-handoffs-m1-and-m2). Code review receives the committed baseline-to-candidate diff, and the planner receives the original design system when UX/UI design applies. All 146 offline tests, all 16 scope combinations in each planning mode, and strict OpenSpec validation passed.
- [x] [Documentation and lifecycle contracts](../openspec/changes/archive/2026-12-23-fix-foundational-workflow-contracts/tasks.md#3-documentation-and-lifecycle-contracts-m3-l1-l2). The operator guide covers immutable implementation task evidence, post-run OpenSpec reconciliation, environment setup, and current role-based model selection. An offline supervised fixture verified the documented mapping, stale evidence blocking, and reconciliation. The full 146-test suite, both scope matrices, effective OpenCode 1.19.6 configuration checks, and strict OpenSpec validation passed.

- [x] [SDLC plan contract enforcement](../openspec/changes/archive/2026-12-23-fix-foundational-workflow-contracts/tasks.md#4-sdlc-plan-contract-enforcement-m4). The [follow-up review](../openspec/changes/archive/2026-12-23-fix-foundational-workflow-contracts/review-astra-foundation-followup.md) confirmed M4 at `412c5b6`. New supervised SDLC runs must carry the original diff and integrated revision from Integration to Code Reviewer. Previously saved plans retain their original contracts. All 149 offline tests, all 32 scope and planning mode combinations, strict OpenSpec validation, and Git diff checks passed.

- [x] [Fail-closed workflow classification](../openspec/changes/archive/2026-12-23-fix-foundational-workflow-contracts/tasks.md#5-fail-closed-workflow-classification-m4). The [Stage 4 review](../openspec/changes/archive/2026-12-23-fix-foundational-workflow-contracts/review-astra-stage4.md) reproduced both reviewer identity bypasses at `1af3764`. New runs reject missing or inconsistent Code Review stages and conflicting workflow declarations before persistence. Independent probes rejected both bypasses, the original M4 variants, and generic relabeling. A run created with `412c5b6` completed revision-only Integration and direct-file review without rewriting its persisted plan. All 155 offline tests, all 32 planning combinations, strict OpenSpec validation, and the scoped Git diff checks passed.

#### Follow-up work

- [ ] Run an end-to-end supervised OpenCode workflow with a real LLM provider (milestone 8).
  - [x] E2E preflight and implementation readiness.
  - [x] Isolated test repository and environment preparation.
  - [ ] Live supervised SDLC execution.
  - [x] Cross-process resume verification of persisted state and Backend readiness.
  - [ ] Final product and execution integrity verification.
  - [ ] E2E report and identified limitations.

  Stage 1 and Stage 2 reached **READY WITH LIMITATIONS**. The original run
  `0ea8e7be64d84bb086e7f9c9bccc461c` recorded Requirements attempt
  `51229d47cade4b7fa591cd70c58fcb3c` as failed. In the live
  environment, `OPENCODE_DISABLE_DEFAULT_PLUGINS=true` prevented OpenAI
  registration and caused model lookup to fail. The live resume script now
  unsets the flag, including when inherited. A direct OpenCode diagnostic
  returned `OK` on `openai/gpt-6.2-sol` with variant `medium`.

  Replacement run `3a9d015ba762468c86561f2320d6f844` started with
  12 pending stages and five skipped stages. Requirements attempt
  `7762cb5a212e4c57a137615206692678` succeeded on
  `openai/gpt-6.2-sol` with variant `medium`. The three published
  Requirements artifacts matched their saved paths and hashes.

  The independent resume check verified persisted state and Backend readiness.
  A later Backend advance verified cross-process execution continuation.
  Live OpenAI execution with OAuth configured and live DeepSeek execution
  were verified. Backend Implementation and Testing succeeded. Integration
  published the authoritative diff, which matched the independent Git diff.
  The live controlled publisher validated the OpenAI reviewer response and
  published both original review artifacts.

  Product Code Review failed with two blocking P2 findings covering SQLite
  schema compatibility and handling of deeply nested JSON. The deterministic
  Quality Gate ran and recorded a failed attempt with CLI exit code 1 because
  the review result was false. It published no positive evidence. Release and
  Release Approval remain pending. The E2E is blocked by the product result.

  The recorded run remains historical test evidence. After the supervised
  lifecycle and worker boundary are verified, run a fresh real-provider E2E
  from Requirements with new approvals and artifacts.

  F-E2E-01 (approval feedback propagation) and F-E2E-02 (planner handoff
  ownership) remain deferred. Canonical OpenSpec lifecycle integration
  remains unverified.

- [ ] [Supervised retries and feedback loops](../openspec/changes/add-supervised-retries-and-feedback-loops/proposal.md). Human architecture approval granted for Revision 4. Stage 1 passed independent acceptance with 2 of 18 tasks complete.
  - [x] [Independent Stage 1 acceptance](../openspec/changes/add-supervised-retries-and-feedback-loops/review-stage-1-followup.md). The review accepted tasks 1.1 and 1.2, closed F1-F3, and confirmed the WAL checkpoint PASS.
    Focused follow-up passed 10 of 10 tests. The review accepted the full offline suite result of 171 of 171 tests and strict OpenSpec validation of 5 of 5 items.
  - [ ] Qualify restricted workers and seal attempt-specific production evidence.
    Worker isolation qualification is mandatory before live dispatch.
  - [ ] Add effect holds, bounded technical retry and explicit recovery.
  - [ ] Validate complete QA and review results and expose read-only remediation eligibility.
  - [ ] Authorize remediation atomically, check the full owned delta, and require fresh candidate evidence through Release Approval.
  - [ ] Add operator CLI inspection, authorization and resolution.
  - [ ] Verify the current lifecycle with deterministic offline fixtures.

  The design addresses F-E2E-03 through trusted bindings and the original
  artifact index. Integration retains ownership of the authoritative diff.

## Delivery milestones

The current [Revision 4 design](../openspec/changes/add-supervised-retries-and-feedback-loops/design.md)
and its recorded [architecture approval](../openspec/changes/add-supervised-retries-and-feedback-loops/architecture-review-response.md)
govern the in-progress supervised change. The milestones below describe future
planning and acceptance.

### 1. Complete the supervised lifecycle

Finish the approved lifecycle in tested increments. The operator continues
to advance at most one stage per command and authorizes eligible retries and
remediation under the approved rules.

Accept after qualification of the restricted worker in disposable WSL,
independent Stage 2 acceptance, and independent verification of the offline
lifecycle fixtures. Exercise safe technical retry, project holds and recovery
without replay, complete typed QA and review results, atomic remediation,
source ownership, fresh candidate checks, and Release Approval. Preserve
original artifacts, decisions and task evidence. Record live qualification
and required human approvals before provider dispatch.

### 2. Real-provider end-to-end verification

After milestone 1 and live authorization for the worker, credentials,
network access and budget, start a fresh supervised OpenCode run from
Requirements in a disposable project. Retain the Todo run as historical
evidence.

Accept a reviewed report that traces a successful run through Release
Approval with real providers for the configured roles. Verify cross-process
resume, new approvals and original artifacts, and the exact reviewed
candidate. Record observed provider and adapter limits, including uncertain
effects. Exercise deliberate failures offline when they cannot safely be
induced live.

### 3. Priority 1 · Autonomous SDLC Loop

Begin implementation after milestone 1. Require milestone 2 and offline
acceptance of the autonomous controls before an authorized unattended
provider pilot.

- One invocation drives a saved workflow across all applicable stages:
  Requirements, UX/UI, Architecture, Planning, Implementation, Integration,
  QA, independent reviews, Quality Gate, and Release preparation and
  approval. Trace the OpenSpec change, approvals, original artifact
  handoffs, mapped implementation task snapshot, and final evidence through
  run closure and operator reconciliation.
- The deterministic runner advances only eligible transitions. Automatic
  technical retry requires verified retry safety. Automatic product
  remediation requires a complete typed negative gate, eligible owned
  scope, and original feedback. A corrected candidate earns fresh
  Integration, QA, applicable reviews, Quality Gate, Release evidence and
  approval. A new approved policy must authorize both automatic routes.
- Persist a stop reason for human approval, a blocking condition, budget
  exhaustion, or verified completion. Stop at operator commit and
  resolution checkpoints where the approved policy requires them.
  Automating a writer commit requires explicit approval and equivalent
  source verification. Release preparation has local authority and final
  Release Approval remains human.
- Verify restart and competing invocations against duplicate dispatch.
  Invalid or stale evidence, unknown effects, unqualified isolation,
  missing approvals and exhausted budgets all prevent the next dispatch.
  Recover using verified durable evidence and preserve the audit trail.

### 4. Priority 2 · Management Agent Runtime and CTO MVP

Depend on milestone 3 for starting and following autonomous runs through
stable operator interfaces. Read-only design can use stable supervised
status and blocker contracts.

- In OpenCode, the CTO can discuss a selected project's development, read
  its roadmap and OpenSpec, propose or create a change within its granted
  project permissions, and explain run status, evidence, budgets and blockers.
- An authorized start delegates to the deterministic runner. The same
  project, plan, budget, approval, isolation and effect checks apply at the
  tool boundary. Test refusals of out-of-scope access, unauthorized
  mutations and starts, and attempts to bypass a blocked transition.
- Define a project-scoped development role with domain context, permissions
  and explicit tool capabilities. New roles can supply their own definitions
  and tools. The runner retains authority over routing and gate decisions.

### 5. EN Study integration

After the verified autonomous loop and CTO MVP, run a bounded EN Study pilot
through project onboarding, an approved OpenSpec change, an authorized run,
and reviewed completion. Verify scoped state, permissions and credentials.
Record integration gaps before wider adoption.

### 6. Additional domains and Shared Core extraction

| Milestone | Dependency and outcome |
|---|---|
| AI Agent Harness and AI Engineering Lead | After the SDLC and CTO pilot, validate a second workflow with its own evaluation data, measures, evidence and permissions. Use it to test candidate shared boundaries. |
| Shared Core and domain contract extraction | Requires working SDLC and second-domain contracts. Extract mechanisms exercised by both and verify that SDLC admission, evidence and release guarantees hold. Repeat incrementally as later domains supply requirements. |
| Content Harness and Content Director | Requires a runtime that can host another scoped role and proven shared contracts for the workflow. Validate content-specific review and publication policies. |
| Product Management and Experimentation | Build on scoped roles and validated artifact and gate contracts. Add hypotheses, metric definitions, experiment review and result analysis. |
| Marketing and Growth | Build on product and experiment evidence where applicable. Add campaign workflows and scoped Marketing Lead / CMO and Growth and Experimentation Lead roles. |
| Cross-domain orchestration | Requires at least two independently verified domain workflows and explicit cross-domain contracts for handoffs, approvals, budgets and effects. |
| Executive management layer | After cross-domain orchestration, add executive roles with explicit decision rights, portfolio context and auditable delegation. |

## Architectural boundaries

These are logical responsibilities in one codebase. Keep the existing
module layout through the supervised work and initial autonomous SDLC
implementation. Establish shared interfaces incrementally from proven
requirements in the second and later workflows.

| Layer | Responsibility |
|---|---|
| Shared Harness Core | Candidate mechanisms for deterministic workflow execution, durable state and recovery, agent execution, artifact lifecycle, feedback and retry, quality gate evaluation, human approvals, context, model routing, budgets, policy enforcement, observability and tool permissions. |
| Management Agent Runtime | Interactive sessions, project and domain context, role definitions, permissions and tool capabilities. Delegate workflow actions to validated operator interfaces. |
| Domain-specific workflows, roles and policies | Define workflows, stage contracts, artifact meanings, evaluation criteria, gate and approval policies, remediation rules, management roles and tools. SDLC owns OpenSpec handoffs and source, candidate and Release invariants. |
| Execution adapters | Translate a scoped request into one attempt and return attributable results and supported effect observations. OpenCode is the initial execution path. Herdr has a separate supervised adapter milestone. |
| Target projects | Supply project-local requirements, artifacts, repository state, configuration and designated approvers. Bind access, decisions and evidence to the selected project and run. |

### Invariants and baseline controls

- Keep workflow definitions independent of coding agents and model providers.
  Use OpenSpec as the SDLC source of requirements and retain independent
  UX/UI design review wherever it applies.
- Keep strict, fail-closed SDLC classification and create/reload validation.
  Reserved stage, role, artifact, check and policy markers retain their SDLC
  meaning. Require trusted deterministic checks and independent verification
  of the active candidate at Release boundaries. Apply these guarantees at
  every new orchestration entry point and any future shared interface.
- Retain direct access to verified originals, independent QA and review
  evidence, and evidence-bound human decisions. Treat project files,
  feedback and model output as untrusted input. Enforce least privilege
  and the qualified restricted-worker boundary.
- Before unattended or concurrent execution, close execution hardening (M3). Bound
  subprocess output, resource use and execution time. Enforce persisted
  retry and remediation allowances and explicit run execution budgets.
  Check the remaining allowance before dispatch.
- Keep durable, sanitized audit evidence for transitions, decisions,
  artifact provenance, budget consumption, holds and stop reasons. Record
  role, model, duration and available usage and cost evidence. Preserve
  structured adapter errors, including error type and reference when supplied.

### Deferred work

- [Herdr execution adapter](../openspec/changes/add-herdr-execution-adapter/proposal.md).
  Verify the supervised single-prompt contract and document the earlier
  smoke test as a separate milestone. The OpenCode loop can ship independently.
  Unattended Herdr requires equivalent isolation, scoped credentials, effect
  evidence, bounded output and resource limits.
- Parallel scheduling and Git worktrees follow verified sequential
  execution. Before concurrent source writes, qualify isolated worktrees
  and verify non-overlapping ownership, aggregate budgets, effect handling
  and deterministic Integration. Apply the same approval and quality gates.
- Defer generalized approval feedback (F-E2E-01), planner prose validation,
  broader remediation routes and automatic model escalation until their
  policies and provenance are specified. Continue with the
  [documented role-based model selection](README.md#model-routing).
  Complexity-based selection remains future work.
- Add aggregate telemetry, dashboards, richer cost attribution and broader
  CI/CD integration after baseline controls and the initial live pilot.
  Trusted Quality Gate and Release Approval are part of the initial lifecycle.

See the separate [Learning Platform product roadmap](../docs/learning-platform-roadmap.md)
for the milestones carried forward to the future product repository.

## Recommended next implementation step

Resume task 2.1 of the approved supervised change. Qualify the restricted
worker on disposable WSL data with fake credentials. Record filesystem,
process and network containment evidence and OpenCode preflight prerequisites,
then obtain independent Stage 2 acceptance. The task tracker records that
Bubblewrap and a container runtime were absent from the checked environment.
Keep live dispatch blocked until qualification and required approvals are
recorded. Continue with effect holds, retries and feedback in the approved
dependency order after Stage 2 acceptance.

## Maintaining this roadmap

Implement milestones in tested increments and record significant architecture
decisions in OpenSpec before implementation. Update this roadmap as evidence
is verified. During supervised runs, record task-level progress in run state
and mapped verification reports. The operator reconciles the editable OpenSpec
task tracker after closure and preserves all bound evidence. After completing
a milestone, suggest a Conventional Commit message for the maintainer.

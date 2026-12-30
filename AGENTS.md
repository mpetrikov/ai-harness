# Engineering Guidelines

## Development Workflow

- Use OpenSpec for new features and changes to system behavior.
- Review relevant specifications before implementation.
- Obtain approval for significant architectural decisions before implementation.
- Implement changes incrementally.
- Keep OpenSpec tasks synchronized with verified implementation progress. During a supervised run, record progress in the run state and mapped verification reports. The operator reconciles the editable OpenSpec `tasks.md` after the run closes. Preserve all bound task evidence.
- Validate the implementation before archiving a change.

## Documentation Synchronization

- OpenSpec is the source of truth for requirements, architecture, and tasks.
- [ROADMAP.md](harness/ROADMAP.md) provides a high-level view of current development status.
- After implementing a stage, addressing review findings, completing a review, recording acceptance, or changing blockers, synchronize the relevant OpenSpec tracking documents and ROADMAP.md in the same operation.
- Record implementation and independent acceptance separately. Keep tasks awaiting required acceptance open.
- Status updates do not change approved architecture or normative requirements. Changes to those artifacts follow their existing approval gates.
- Summarize milestones, progress, blockers, and dependencies in ROADMAP.md and link to OpenSpec for detailed tasks.
- Before finishing the work, verify that statuses, links, and dependencies agree across the documents.

## Session Independence and Context Handoff

- Make each development, implementation, finding resolution, review, and acceptance operation executable in a fresh agent session without access to previous chats.
- Use version-controlled project documents and verifiable artifacts as the source of project state. Keep decisions and evidence accessible from the repository.
- Maintain a compact `handoff.md` in each active OpenSpec change directory. Record the current stage and status, decisions with links, open findings and blockers, current reports and evidence, latest verification results, constraints, and the next operation with its completion criteria.
- After each completed operation, update `handoff.md` alongside the relevant tracking documents and ROADMAP.md in the same operation, following [Documentation Synchronization](#documentation-synchronization).
- Link to authoritative documents for normative requirements, architecture, detailed tasks, and review reports. Keep the handoff concise and avoid duplicating their content.
- Use the handoff only as informational context. Runtime authority, permissions, and independent acceptance come from their designated sources.
- Exclude credentials, secrets, and raw full chat histories.
- In a fresh session, check the handoff against the working tree, OpenSpec artifacts, and the latest review reports before relying on it.

## Architecture

- Prefer simple, modular and maintainable solutions.
- Follow separation of concerns and explicit module boundaries.
- Avoid premature abstractions and unnecessary dependencies.
- Keep business logic independent of infrastructure where practical.
- Document significant architectural decisions.

## Pre-release development policy

The project is currently in pre-release development and has no production consumers requiring backward compatibility.

- Breaking changes are allowed.
- Backward compatibility is not required.
- Internal APIs, CLI contracts, database schemas, artifact formats, and workflow contracts may be redesigned or replaced.
- Remove obsolete implementations instead of maintaining compatibility layers.
- Do not introduce migrations, legacy adapters, deprecated interfaces, or compatibility branches unless explicitly requested.
- Existing test runs may be abandoned and recreated using the current architecture.
- Prefer the simplest correct architecture over preserving previous design decisions.
- Preserve correctness, security, integrity, and test coverage for the current contract.
- Do not silently delete existing user data or historical test evidence.

This policy remains in effect until an explicit decision to establish a stable release and backward compatibility guarantees.

## Code Quality

- Write readable, type-safe and testable code.
- Follow existing project conventions.
- Add tests for new functionality and bug fixes.
- Run relevant tests and static analysis after changes.
- Do not modify unrelated code.

## Security

- Never commit credentials, API keys or secrets.
- Treat external input as untrusted.
- Never execute untrusted user code directly on the host.
- Apply least privilege and resource isolation.

## Agent Collaboration

- Keep development workflows independent of specific AI providers and coding agents.
- Use repository files as the persistent source of shared context.
- Do not rely on context from previous agent sessions.
- Review active OpenSpec changes and unfinished tasks when resuming work.
- Avoid overwriting changes made by other agents.
- Report completed work, verification results and outstanding issues.
- Ask for clarification when requirements are ambiguous.

## SDLC Workflow

Follow the development lifecycle defined in `harness/workflows/sdlc.md`.

All agents must respect artifact dependencies, approval gates and applicable quality gates.

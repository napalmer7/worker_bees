# Implementation status

Python investigation, planning, and agent assistance, November 30, 2026.

## Implemented

- Package scaffold, lockfile, CLI entry point, and GitHub Actions configuration.
- Versioned snapshot, symbol, call, task, evidence, event, and policy-decision records.
- Transactional SQLite persistence, schema migrations, read-only query access, and guarded
  non-execution task transitions. Writes and corresponding events roll back together.
- Committed-tree discovery, source decoding, exclusions, byte limits, and partial-index reporting.
- Python definitions, signatures, docstrings, conservative lexical/import call candidates,
  and unresolved-call records.
- CLI status, symbol search, source context, potential callers, unresolved calls, and reverse
  call impact queries against a chosen snapshot.
- Curated Python fixture and regression tests covering the production CLI and persistence paths.
- Default local stdio MCP adapter with six investigation tools, one startup-pinned snapshot,
  explicit input/output limits, and no indexing, filesystem, or mutation tools.
- Repeatable CLI/MCP spot-check script and guides for testing a sample or an existing repository.
- Structured plan proposals with feasibility claims, code references, declared requirement coverage,
  dependency checks, acceptance criteria, validation needs, and unresolved decisions.
- Transactional draft-plan/task/event creation, idempotent retries, and indexed/spec freshness flags.
- Five opt-in MCP planning tools and equivalent CLI commands; the default six-tool server is read-only.
- Two planning/review MCP prompts and three read-only assistance tools for workflow guidance,
  source-block preparation, and advisory assessment of reported acceptance evidence.
- Bounded operator-only DOCX/text/Markdown intake, optional requirement source citations, and
  normalized legacy-plan retry compatibility without rewriting stored plan payloads.
- Operator-only task approval/revocation bound to reviewed plan/spec hashes, append-only decision
  generations, atomic task/event writes, and migration 4 preserving existing records.
- Read-only CLI/MCP assignment preparation checks with dependency, freshness, feasibility, decision,
  and approval blockers. Planning now exposes 18 tools; default discovery remains six tools.

- Opt-in fenced assignment reservations with atomic claims, bounded TTLs, client heartbeats,
  effective expiry, authenticated bearer renewal/release, and operator/lifecycle invalidation.
- Migration 5 preserving existing state; planning exposes 18 tools, coordination 21, default six.

- Lease-bound read-only task briefs with complete scope/acceptance/validation context, plus
  operator-only detached worktree preparation from committed regular files.
- Prepared/failed filesystem manifests, exact revision/tree checks, hook/filter bypass, source
  preservation, bounded copies, and post-copy lease validation. Existing workspace manifests remain compatible.

- Operator-configured foreground POSIX worker execution with exact workspace preflight, live
  lease checks/heartbeats, bounded logs, timeout, cancellation, and direct-child/group cleanup.
- Migration 6 durable process outcomes and active-run uniqueness; read-only MCP inspection with
  stale-supervision reporting. Process success never establishes task acceptance/completion.

- OpenAI Responses and Gemini generateContent one-shot proposal workers sharing strict local
  source/path/hash/coverage validation, bounded single requests, usage reporting, and private artifacts.
- Configurable models/credential environment variables, offline/dry-run preflight, and a full mocked
  dual-provider spot check. No live API call was made during implementation; no new migration/tool.

- Operator-attested stale-run recovery with supervisor lifetime locks, observation checks,
  matching-lease invalidation, atomic audit records, and one-successor controlled restart using
  a higher lease generation and fresh workspace. Legacy rows without locks fail closed.

## Next

1. Extend the curated evaluation set and measure results against text-search investigation.
2. Validate a selected desktop MCP host; the SDK-client stdio path is already tested.
3. Evaluate model/human-authored plan quality against representative feature requests.
4. Add isolated/cooperative capabilities, action policy, controlled patch application/validation,
   and unattended supervisor recovery/restart. The local bridge and two proposal providers are implemented.
   Assignment approval, leases, and operator per-run execution consent are implemented;
   general agent action policy and integration/release approval remain future work.

The foundation implements parts of WB-001 through WB-010 in the plan. It is not a completed
milestone-1 or v0.1 release: no general imports/non-call-reference API, broader resolver evaluation,
desktop MCP host certification, or public package publication exists. CI is configured; remote CI
results are separate from local checks. See architecture.md for coverage and authority boundaries.

## Local verification

The local suite includes investigation, CLI/MCP, and planning regression cases. Ruff lint/formatting,
strict mypy checks, and source/wheel builds pass. The tests include production CLI queries, alias/relative-import
resolution, uncertain scope handling, syntax/encoding/symlink failures, schema migration,
state/event rollback, and preservation of old source snapshots after files change or disappear.
Additional adapter tests cover real current/legacy stdio clients, parity with core queries,
read-only access, snapshot pinning, path boundaries, partial coverage, and result budgets.
Planning checks cover coverage, cycles, code references, concurrent retries/conflicts, transaction
rollback, database upgrades, freshness, and rejection of ownership/approval fields. Planning procedures
are stored as data, not executed. Feasibility and acceptance quality are not independently established.
Assistance tests cover document omissions/limits, malformed packages, source offsets/hashes,
prompt discovery, evidence revisions/methods, missing validation, conflicting results, and
advisory-only recommendations without task-state changes.
GitHub Actions tests Python 3.12/3.13/3.14; consult the current PR's checks for revision-bound results.

Approval tests cover concurrent decisions, stale replay/revocation, hash mismatches, source freshness,
operator CLI, real current/legacy MCP access, lifecycle bypass, migration, and atomic rollback.

Lease tests cover competing claims, expiry without writes, stale credentials, heartbeats, context
changes, atomic invalidation, rollback, migration, CLI, real MCP clients, and capability opt-in.

Workspace tests cover exact bytes/revisions, source preservation, hook/filter suppression, unsafe
entries/limits, stale credentials/expiry, retained failures, audit rollback, CLI, and real MCP briefs.

Worker tests cover execution/exit failures, heartbeat, cancellation/revocation, timeout, output caps,
startup audit rollback, interruption/termination, stale inspection, migration, CLI, and MCP boundaries.

Provider tests cover both REST shapes, strict/local proposal validation, usage mapping, refusals,
truncation, one-attempt failures, no redirects, context/hash/budget guards, dry runs, unchanged files,
and real supervisor runs against mock HTTP. Model output quality/live compatibility remain unverified.

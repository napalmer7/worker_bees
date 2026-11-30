"""Local CLI. JSON output is suitable for scripts and future adapter comparisons."""

import signal
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Annotated, cast

import typer
from pydantic import BaseModel

from worker_bees.ai_worker import run_provider
from worker_bees.analysis import build_index
from worker_bees.approval_models import ApprovalRequest
from worker_bees.approvals import Approvals
from worker_bees.assessment import AssessmentRequest
from worker_bees.assessment import assess_task as assess_report
from worker_bees.guidance import Workflow, get_guidance
from worker_bees.lease_models import ClaimRequest, LeaseContext, LeaseCredential, RenewRequest
from worker_bees.leases import Leases
from worker_bees.planning import MAX_PROPOSAL_BYTES, Planning
from worker_bees.planning_models import PlanProposal
from worker_bees.queries import Investigation
from worker_bees.specifications import read_specification
from worker_bees.storage import Store
from worker_bees.worker_models import RecoveryRequest
from worker_bees.workers import Workers, bounded_file
from worker_bees.workspaces import Workspaces

app = typer.Typer(no_args_is_help=True, help="Investigate committed Python code with evidence.")
DB = Annotated[Path, typer.Option("--db", help="Local state database.")]
SnapshotID = Annotated[
    str | None, typer.Option("--snapshot", help="Default: latest indexed snapshot.")
]
DEFAULT_DB = Path(".worker-bees/state.db")


@contextmanager
def errors() -> Iterator[None]:
    try:
        yield
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError) as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(1) from error


def output(model: BaseModel) -> None:
    typer.echo(model.model_dump_json(indent=2))


def investigation(db: Path, snapshot: str | None) -> Investigation:
    return Investigation(Store(db).load_index(snapshot))


@app.command()
def init(db: DB = DEFAULT_DB) -> None:
    """Create or migrate the local database."""
    with errors():
        store = Store(db, writable=True)
        typer.echo(f"Initialized {store.path}")


@app.command(name="index")
def index_repository(
    repository: Path,
    revision: str = "HEAD",
    db: DB = DEFAULT_DB,
) -> None:
    """Index committed Python blobs; working-tree edits are excluded."""
    with errors():
        store = Store(db, writable=True)
        index = build_index(repository, revision)
        store.save_index(index)
        output(Investigation(index).status())


@app.command()
def status(db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Show parser coverage, issues, revision, and call counts."""
    with errors():
        output(investigation(db, snapshot).status())


@app.command()
def find(query: str, db: DB = DEFAULT_DB, snapshot: SnapshotID = None, limit: int = 50) -> None:
    """Find symbols by literal qualified-name substring."""
    with errors():
        output(investigation(db, snapshot).find(query, limit))


@app.command()
def references(
    symbol: str,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
    limit: int = 50,
) -> None:
    """Show supported static potential callers (not every use of a symbol)."""
    with errors():
        output(investigation(db, snapshot).references(symbol, limit))


@app.command()
def unresolved(db: DB = DEFAULT_DB, snapshot: SnapshotID = None, limit: int = 50) -> None:
    """Inspect call sites that cannot be resolved safely."""
    with errors():
        output(investigation(db, snapshot).unresolved(limit))


@app.command()
def context(
    symbol: str,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
    max_lines: int = 80,
) -> None:
    """Read source from the persisted snapshot, never the current filesystem."""
    with errors():
        output(investigation(db, snapshot).context(symbol, max_lines))


@app.command()
def impact(
    symbol: str,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
    depth: int = 2,
    limit: int = 50,
) -> None:
    """Traverse supported potential callers to a bounded depth."""
    with errors():
        output(investigation(db, snapshot).impact(symbol, depth, limit))


@app.command()
def serve(
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
    enable_planning: bool = False,
    enable_coordination: bool = False,
) -> None:
    """Serve pinned MCP investigation; opt in to draft planning with --enable-planning."""
    from worker_bees.mcp_server import serve as serve_mcp

    with errors():
        serve_mcp(
            db, snapshot, enable_planning=enable_planning, enable_coordination=enable_coordination
        )


def read_proposal(path: Path) -> PlanProposal:
    with path.open("rb") as source:
        data = source.read(MAX_PROPOSAL_BYTES + 1)
    if len(data) > MAX_PROPOSAL_BYTES:
        raise ValueError("proposal file exceeds the 48 KiB input budget")
    return PlanProposal.model_validate_json(data)


def planning(db: Path, snapshot: str | None, *, writable: bool = False) -> Planning:
    # Loading through the read-only path first keeps migration an explicit operator action.
    store = Store(db)
    index = store.load_index(snapshot)
    return Planning(Store(db, writable=True) if writable else store, index)


@app.command()
def plan_schema() -> None:
    """Print the JSON schema for client/human-authored feature-plan proposals."""
    import json

    typer.echo(json.dumps(PlanProposal.model_json_schema(), indent=2))


@app.command()
def validate_plan(proposal: Path, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Validate a proposal without writing; a structurally invalid plan exits with code 2."""
    with errors():
        result = planning(db, snapshot).validate(read_proposal(proposal))
        output(result)
        if not result.valid:
            raise typer.Exit(2)


@app.command()
def submit_plan(proposal: Path, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Persist a valid, unapproved draft and its tasks; identical plan-ID retries are no-ops."""
    with errors():
        candidate = read_proposal(proposal)
        output(planning(db, snapshot, writable=True).submit(candidate, actor="local_cli"))


@app.command()
def get_plan(
    plan_id: str, db: DB = DEFAULT_DB, snapshot: SnapshotID = None, spec_file: Path | None = None
) -> None:
    """Read a draft and freshness flags; optionally compare a current specification file."""
    with errors():
        specification = None
        if spec_file is not None:
            with spec_file.open("rb") as source:
                raw = source.read(MAX_PROPOSAL_BYTES + 1)
            if len(raw) > MAX_PROPOSAL_BYTES:
                raise ValueError("specification file exceeds the input budget")
            specification = raw.decode("utf-8")
        output(planning(db, snapshot).get(plan_id, specification))


@app.command()
def list_tasks(
    plan_id: str,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
    limit: int = 20,
    offset: int = 0,
) -> None:
    """List the draft's tracked tasks, dependencies, acceptance, and validation requirements."""
    with errors():
        output(planning(db, snapshot).list_tasks(plan_id, limit, offset))


@app.command()
def get_task(plan_id: str, task_id: str, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Read one tracked task using its local task ID within a plan."""
    with errors():
        output(planning(db, snapshot).get_task(plan_id, task_id))


@app.command()
def prepare_spec(document: Path) -> None:
    """Extract a bounded DOCX/text/Markdown specification and source-block references."""
    with errors():
        output(read_specification(document))


@app.command()
def workflow_guidance(workflow: str, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Read the spec_to_plan or assess_task workflow without writing."""
    with errors():
        if workflow not in {"spec_to_plan", "assess_task"}:
            raise ValueError("workflow must be spec_to_plan or assess_task")
        output(get_guidance(cast(Workflow, workflow), Store(db).load_index(snapshot).snapshot))


@app.command()
def assess_task(report: Path, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Assess reported evidence and client reviews; never complete or approve work."""
    with errors():
        with report.open("rb") as source:
            data = source.read(MAX_PROPOSAL_BYTES + 1)
        if len(data) > MAX_PROPOSAL_BYTES:
            raise ValueError("assessment report exceeds the 48 KiB input budget")
        output(assess_report(planning(db, snapshot), AssessmentRequest.model_validate_json(data)))


@app.command()
def check_task_policy(
    plan_id: str,
    task_id: str,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
    specification_sha256: str | None = None,
) -> None:
    """Read task approval and assignment blockers. Exit 0 means the report was computed."""
    with errors():
        planner = planning(db, snapshot)
        output(
            Approvals(planner.store, planner.index).check(plan_id, task_id, specification_sha256)
        )


@app.command()
def decide_task(
    decision: Path,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
) -> None:
    """Operator-only approve/revoke from reviewed JSON; never authorize execution or release."""
    with errors():
        with decision.open("rb") as source:
            data = source.read(8193)
        if len(data) > 8192:
            raise ValueError("approval request exceeds the 8 KiB input budget")
        request = ApprovalRequest.model_validate_json(data)
        planner = planning(db, snapshot, writable=True)
        output(Approvals(planner.store, planner.index).decide(request))


def read_lease_request[T: BaseModel](path: Path, contract: type[T]) -> T:
    with path.open("rb") as source:
        data = source.read(8193)
    if len(data) > 8192:
        raise ValueError("lease request exceeds the 8 KiB input budget")
    return contract.model_validate_json(data)


@app.command()
def get_task_lease(
    plan_id: str,
    task_id: str,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
) -> None:
    """Read effective reservation state, including expiry; never print a bearer token."""
    with errors():
        planner = planning(db, snapshot)
        output(Leases(planner.store, planner.index).get(plan_id, task_id))


@app.command()
def claim_task(request: Path, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Reserve assignment only. Output includes a private bearer token; retain it securely."""
    with errors():
        candidate = read_lease_request(request, ClaimRequest)
        planner = planning(db, snapshot, writable=True)
        output(Leases(planner.store, planner.index).claim(candidate))


@app.command()
def renew_task_lease(request: Path, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Heartbeat an unexpired reservation; never start a bee or extend execution authority."""
    with errors():
        candidate = read_lease_request(request, RenewRequest)
        planner = planning(db, snapshot, writable=True)
        output(Leases(planner.store, planner.index).renew(candidate))


@app.command()
def release_task_lease(request: Path, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Release the matching lease even after expiry or context changes; task stays ready."""
    with errors():
        candidate = read_lease_request(request, LeaseCredential)
        planner = planning(db, snapshot, writable=True)
        output(Leases(planner.store, planner.index).release(candidate))


@app.command()
def get_task_brief(request: Path, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Export a lease-bound task brief without writes or bearer-token disclosure."""
    with errors():
        candidate = read_lease_request(request, LeaseContext)
        planner = planning(db, snapshot)
        output(Workspaces(planner.store, planner.index).brief(candidate))


@app.command()
def prepare_workspace(
    request: Path,
    destination: Path,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
) -> None:
    """Operator-only detached worktree and brief preparation; never execute target code."""
    with errors():
        candidate = read_lease_request(request, LeaseContext)
        planner = planning(db, snapshot, writable=True)
        output(Workspaces(planner.store, planner.index).prepare(candidate, destination))


@app.command()
def run_worker(
    request: Path,
    workspace: Path,
    profile: Path,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
) -> None:
    """Operator authorization to run a configured local worker under foreground supervision."""
    with errors():
        candidate = read_lease_request(request, LeaseContext)
        planner = planning(db, snapshot, writable=True)
        with worker_signals():
            result = Workers(planner.store, planner.index).run(
                candidate,
                workspace,
                profile,
                on_authorized=lambda run: typer.echo(f"Authorized worker run {run.id}", err=True),
            )
        output(result)
        if result.status != "exited" or result.exit_code != 0:
            raise typer.Exit(2)


@contextmanager
def worker_signals() -> Iterator[None]:
    """Let the foreground supervisor handle normal CLI termination as an interruption."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def interrupt(signum: int, frame: FrameType | None) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@app.command()
def get_worker_run(run_id: str, db: DB = DEFAULT_DB, snapshot: SnapshotID = None) -> None:
    """Read process outcomes; exit zero is never task acceptance or completion."""
    with errors():
        planner = planning(db, snapshot)
        output(Workers(planner.store, planner.index).inspect(run_id))


@app.command()
def cancel_worker_run(
    run_id: str,
    reason: str,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
) -> None:
    """Request a live supervisor to stop its worker; a request is not a stop acknowledgment."""
    with errors():
        planner = planning(db, snapshot, writable=True)
        output(Workers(planner.store, planner.index).cancel(run_id, reason))


@app.command()
def recover_worker_run(
    request: Path,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
) -> None:
    """Reconcile a stale run after the operator confirms all its processes have stopped."""
    with errors():
        candidate = RecoveryRequest.model_validate_json(bounded_file(request, 16_384))
        planner = planning(db, snapshot, writable=True)
        output(Workers(planner.store, planner.index).recover(candidate))


@app.command()
def restart_worker_run(
    run_id: str,
    request: Path,
    workspace: Path,
    profile: Path,
    db: DB = DEFAULT_DB,
    snapshot: SnapshotID = None,
) -> None:
    """Authorize a new attempt with a new lease, fresh workspace, and explicit profile."""
    with errors():
        candidate = read_lease_request(request, LeaseContext)
        planner = planning(db, snapshot, writable=True)
        with worker_signals():
            result = Workers(planner.store, planner.index).run(
                candidate,
                workspace,
                profile,
                restart_of=run_id,
                on_authorized=lambda run: typer.echo(f"Authorized worker run {run.id}", err=True),
            )
        output(result)
        if result.status != "exited" or result.exit_code != 0:
            raise typer.Exit(2)


@app.command()
def ai_worker(config: Path, dry_run: bool = False) -> None:
    """Supervised one-shot OpenAI/Gemini proposal adapter. Model output never applies changes."""
    with errors():
        report = run_provider(config, sys.stdin.buffer, Path.cwd(), dry_run=dry_run)
        output(report)
        if report.status == "failed":
            raise typer.Exit(2)

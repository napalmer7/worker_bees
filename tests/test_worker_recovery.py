"""Recovery is operator attestation; locks and SQLite keep authorization serialized."""

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from worker_bees.cli import app
from worker_bees.lease_models import ClaimRequest, LeaseContext
from worker_bees.storage import Store
from worker_bees.worker_models import RecoveryRequest, WorkerRun
from worker_bees.workers import Workers, supervision_guard


def recovery(record):
    return RecoveryRequest(
        run_id=record.id,
        expected_observed_at_ms=record.observed_at_ms,
        confirmed_processes_stopped=True,
        reason="Operator checked and stopped the supervisor and all worker descendants.",
    )


def stale(workers, record, **changes):
    record = record.model_copy(
        update={
            "active": True,
            "status": "running",
            "observed_at_ms": 0,
        }
        | changes
    )
    with workers.store.connect() as connection:
        workers._save(connection, record)
    return record


def new_attempt(workers, request, workspace):
    # Use the reviewed plan's hashes, not untrusted model-authored inputs.
    from worker_bees.planning import Planning

    plan = Planning(workers.store, workers.index).get(request.plan_id).plan
    grant = workers.leases.claim(
        ClaimRequest(
            plan_id=request.plan_id,
            task_id=request.task_id,
            owner=request.owner,
            submission_sha256=plan.submission_sha256,
            specification_sha256=plan.specification_sha256,
            expected_approval_generation=1,
            expected_lease_generation=request.generation,
            ttl_seconds=180,
        )
    )
    context = LeaseContext(
        **(
            request.model_dump()
            | {
                "lease_id": grant.lease.lease_id,
                "generation": grant.lease.generation,
                "token": grant.token,
            }
        )
    )
    workers.workspaces.prepare(context, workspace)
    return context


def test_recovery_preserves_outcome_uncertainty_and_invalidates_old_lease(runtime, monkeypatch):
    _, database, index, workers, workspace, request, _, profile = runtime
    record = stale(
        workers,
        workers.run(request, workspace, profile("print('ok')")),
        leader_reaped=False,
        exit_code=None,
    )

    def forbidden(*args):
        raise AssertionError("recovery must never signal a stored PID")

    monkeypatch.setattr(os, "kill", forbidden)
    monkeypatch.setattr(os, "killpg", forbidden)
    result = workers.recover(recovery(record))
    assert result.status == "reconciled" and not result.active
    assert not result.leader_reaped and result.exit_code is None
    assert result.recovery.previous_status == "running"
    assert result.recovery.request.reason == recovery(record).reason
    assert not result.acceptance_verified and not result.task_status_changed
    assert Store(database).get_task(f"{request.plan_id}:{request.task_id}").status == "ready"
    with pytest.raises(ValueError):
        workers.workspaces.brief(request)
    assert [e.kind for e in Store(database).events()][-2:] == [
        "worker_recovery_lease_invalidated",
        "worker_reconciled",
    ]
    assert not workers.inspect(record.id).needs_reconciliation
    with pytest.raises(ValueError, match="already inactive"):
        workers.recover(recovery(record))
    with pytest.raises(ValueError, match="write access"):
        Workers(Store(database), index).recover(recovery(record))


def test_recovery_refuses_live_supervisor_even_if_heartbeat_is_stale(runtime):
    _, _, _, workers, workspace, request, _, profile = runtime
    record = stale(workers, workers.run(request, workspace, profile("print('ok')")))
    with supervision_guard(workers.store.path, record.id):
        with pytest.raises(ValueError, match="lifetime lock"):
            workers.recover(recovery(record))
    assert workers.get(record.id).active


def test_recovery_request_freshness_legacy_and_missing_lock_fail_closed(runtime):
    _, _, _, workers, workspace, request, _, profile = runtime
    record = workers.run(request, workspace, profile("print('ok')"))
    for observed in [int(time.time() * 1000), int(time.time() * 1000) + 60_000]:
        recent = stale(workers, record, observed_at_ms=observed)
        with pytest.raises(ValueError, match="recent or clock"):
            workers.recover(recovery(recent))
    record = stale(workers, record)
    with pytest.raises(ValueError, match="observation changed"):
        workers.recover(recovery(record).model_copy(update={"expected_observed_at_ms": 1}))
    for value in [False, None]:
        with pytest.raises(ValidationError):
            RecoveryRequest.model_validate(
                recovery(record).model_dump()
                | {
                    "confirmed_processes_stopped": value,
                }
            )
    with pytest.raises(ValueError, match="blank"):
        workers.recover(recovery(record).model_copy(update={"reason": "  "}))
    stale(workers, record, supervision_lock=False)
    with pytest.raises(ValueError, match="legacy run"):
        workers.recover(recovery(record))
    # Old JSON records remain readable without migration.
    payload = record.model_dump()
    for key in ["supervision_lock", "restart_of", "recovery"]:
        payload.pop(key)
    assert not WorkerRun.model_validate(payload).supervision_lock
    stale(workers, record)
    for path in workers.store.path.with_name(workers.store.path.name + ".worker-locks").iterdir():
        path.unlink()
    with pytest.raises(FileNotFoundError):
        workers.recover(recovery(record))
    assert workers.get(record.id).active


def test_recovery_event_failure_rolls_back_run_and_lease(runtime):
    _, _, _, workers, workspace, request, _, profile = runtime
    record = stale(workers, workers.run(request, workspace, profile("print('ok')")))
    with workers.store.connect() as connection:
        connection.execute(
            "CREATE TRIGGER fail_recovery BEFORE INSERT ON events "
            "WHEN json_extract(NEW.payload, '$.kind') = 'worker_reconciled' "
            "BEGIN SELECT RAISE(ABORT, 'recovery audit failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        workers.recover(recovery(record))
    assert workers.get(record.id).active
    workers.workspaces.brief(request)


def test_concurrent_recovery_has_one_winner(runtime):
    _, _, _, workers, workspace, request, _, profile = runtime
    record = stale(workers, workers.run(request, workspace, profile("print('ok')")))

    def attempt():
        try:
            return workers.recover(recovery(record)).status
        except ValueError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: attempt(), range(2))) == ["reconciled", "rejected"]
    assert sum(e.kind == "worker_reconciled" for e in workers.store.events()) == 1


def test_restart_requires_new_lease_fresh_workspace_and_links_attempt(runtime, tmp_path):
    _, _, _, workers, workspace, request, _, profile = runtime
    path = profile("print('ok')")
    record = stale(workers, workers.run(request, workspace, path))
    with pytest.raises(ValueError, match="previous worker run is active"):
        workers.run(request, workspace, path, restart_of=record.id)
    workers.recover(recovery(record))
    with pytest.raises(ValueError, match="newly claimed lease"):
        workers.run(request, workspace, path, restart_of=record.id)
    destination = tmp_path / "second-workspace"
    context = new_attempt(workers, request, destination)
    with pytest.raises(ValueError, match="fresh workspace"):
        workers.run(context, workspace, path, restart_of=record.id)
    with pytest.raises(ValueError, match="same plan and task"):
        workers.run(
            context.model_copy(update={"task_id": "other"}), destination, path, restart_of=record.id
        )
    result = workers.run(context, destination, path, restart_of=record.id)
    assert result.status == "exited" and result.restart_of == record.id
    assert result.id != record.id and result.lease_generation == request.generation + 1
    with pytest.raises(ValueError, match="already has a restart"):
        workers.run(context, destination, path, restart_of=record.id)
    assert workers.get(record.id).status == "reconciled"
    assert "worker_restart_authorized" in [e.kind for e in workers.store.events()]


def test_recovery_never_revokes_a_newer_reservation(runtime, tmp_path):
    _, _, _, workers, workspace, request, _, profile = runtime
    record = stale(workers, workers.run(request, workspace, profile("print('ok')")))
    workers.leases.release(request)
    context = new_attempt(workers, request, tmp_path / "newer")
    workers.recover(recovery(record))
    workers.workspaces.brief(context)


def test_real_supervisor_sigkill_recovery_and_cli_restart(runtime, tmp_path):
    _, database, _, workers, workspace, request, _, profile = runtime
    context_file = tmp_path / "context.json"
    context_file.write_text(request.model_dump_json())
    path = profile("import time; time.sleep(60)", heartbeat_seconds=30, timeout_seconds=60)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "worker_bees",
            "run-worker",
            str(context_file),
            str(workspace),
            str(path),
            "--db",
            str(database),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    child_pid = None
    try:
        assert process.stderr is not None
        line = process.stderr.readline()
        run_id = line.split()[-1]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            record = workers.get(run_id)
            if record.child_pid:
                child_pid = record.child_pid
                break
            time.sleep(0.01)
        assert child_pid is not None
        record = stale(workers, record)
        with pytest.raises(ValueError, match="lifetime lock"):
            workers.recover(recovery(record))
        process.kill()
        process.wait(timeout=3)
        assert workers.get(run_id).active
        # Test operator owns this just-created session, stops it, then attests cleanup.
        os.killpg(child_pid, signal.SIGKILL)
        record = stale(workers, workers.get(run_id))
        document = tmp_path / "recovery.json"
        document.write_text(recovery(record).model_dump_json())
        runner = CliRunner()
        result = runner.invoke(app, ["recover-worker-run", str(document), "--db", str(database)])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["status"] == "reconciled"
        destination = tmp_path / "retry-workspace"
        context = new_attempt(workers, request, destination)
        context_file.write_text(context.model_dump_json())
        path = profile("print('restarted')")
        result = runner.invoke(
            app,
            [
                "restart-worker-run",
                run_id,
                str(context_file),
                str(destination),
                str(path),
                "--db",
                str(database),
            ],
        )
        assert result.exit_code == 0, result.output
        # CLI authorization is on stderr; CliRunner mixes it before the JSON payload.
        payload = json.loads(result.stdout)
        assert payload["restart_of"] == run_id and payload["status"] == "exited"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=3)
        if child_pid:
            try:
                os.killpg(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()


def test_restart_audit_failure_does_not_publish_attempt(runtime, tmp_path):
    _, _, _, workers, workspace, request, _, profile = runtime
    path = profile("print('ok')")
    record = workers.run(request, workspace, path)
    workers.leases.release(request)
    destination = tmp_path / "next"
    context = new_attempt(workers, request, destination)
    with workers.store.connect() as connection:
        connection.execute(
            "CREATE TRIGGER fail_restart BEFORE INSERT ON events "
            "WHEN json_extract(NEW.payload, '$.kind') = 'worker_restart_authorized' "
            "BEGIN SELECT RAISE(ABORT, 'restart audit failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        workers.run(context, destination, path, restart_of=record.id)
    assert not (destination / "runs").exists()
    with workers.store.connect() as connection:
        assert connection.execute("SELECT count(*) FROM worker_runs").fetchone()[0] == 1


def test_concurrent_restarts_publish_one_successor(runtime, tmp_path):
    _, _, _, workers, workspace, request, _, profile = runtime
    path = profile("print('ok')")
    record = workers.run(request, workspace, path)
    workers.leases.release(request)
    destination = tmp_path / "next"
    context = new_attempt(workers, request, destination)

    def attempt():
        try:
            return workers.run(context, destination, path, restart_of=record.id).status
        except ValueError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: attempt(), range(2))) == ["exited", "rejected"]

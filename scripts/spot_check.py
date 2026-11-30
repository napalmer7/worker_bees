"""Exercise the installed CLI and a real stdio MCP subprocess against known source."""

import argparse
import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import Client, StdioServerParameters

PROJECT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS = {
    "get_index_status",
    "find_symbol",
    "get_symbol_context",
    "get_references",
    "analyze_impact",
    "get_unresolved_calls",
}
PLANNING_TOOLS = {
    "validate_plan",
    "submit_plan",
    "get_plan",
    "list_tasks",
    "get_task",
    "get_workflow_guidance",
    "prepare_specification",
    "assess_task",
    "check_task_policy",
    "get_task_lease",
    "get_task_brief",
    "get_worker_run",
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def cli(database, *arguments):
    completed = subprocess.run(
        [sys.executable, "-m", "worker_bees", *arguments, "--db", str(database)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if completed.returncode:
        raise RuntimeError(f"CLI failed: {completed.stderr.strip()}")
    return json.loads(completed.stdout)


def git(repository, *arguments):
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Worker Bees Demo",
            "-c",
            "user.email=demo@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            f"core.hooksPath={repository.parent / 'empty-hooks'}",
            "-C",
            str(repository),
            *arguments,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


async def check_mcp(database, snapshot, symbol):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "worker_bees", "serve", "--db", str(database), "--snapshot", snapshot],
    )
    async with Client(parameters, read_timeout_seconds=10) as client:
        tools = await client.list_tools()
        require({tool.name for tool in tools.tools} == EXPECTED_TOOLS, "Unexpected MCP tool list")
        print("PASS  MCP subprocess discovers all six read-only tools")
        status = await client.call_tool("get_index_status")
        require(not status.is_error, "MCP status failed")
        require(status.structured_content["snapshot"]["id"] == snapshot, "Wrong MCP snapshot")
        references = await client.call_tool("get_references", {"symbol": symbol})
        require(not references.is_error, "MCP references failed")
        require(references.structured_content["total"] == 3, "Expected three MCP potential callers")
        print("PASS  MCP references agree with the CLI on the same snapshot")
        failure = await client.call_tool("get_symbol_context", {"symbol": "not.a.symbol"})
        require(failure.is_error, "Invalid MCP lookup must report an error")
        print("PASS  Invalid MCP lookup reports an error, not a clean empty result")


async def check_planning_mcp(database, snapshot, proposal):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "worker_bees",
            "serve",
            "--db",
            str(database),
            "--snapshot",
            snapshot,
            "--enable-planning",
        ],
    )
    async with Client(parameters, read_timeout_seconds=10) as client:
        discovery = await client.list_tools()
        require(
            {tool.name for tool in discovery.tools} == EXPECTED_TOOLS | PLANNING_TOOLS,
            "Unexpected opt-in planning tools",
        )
        retry = await client.call_tool("submit_plan", {"proposal": proposal})
        require(
            not retry.is_error and not retry.structured_content["created"],
            "MCP retry should preserve the CLI's existing draft",
        )
        print("PASS  Opt-in MCP planning discovers eighteen tools and preserves the same draft")
        prompts = await client.list_prompts()
        require(
            {prompt.name for prompt in prompts.prompts}
            == {"plan_feature", "review_task_satisfaction"},
            "Planning and review prompts must be discoverable",
        )
        guidance = await client.call_tool("get_workflow_guidance", {"workflow": "spec_to_plan"})
        require(
            not guidance.is_error and guidance.structured_content["steps"],
            "Server must provide actionable planning instructions",
        )
        prepared = await client.call_tool(
            "prepare_specification", {"text": proposal["specification"]}
        )
        require(
            not prepared.is_error and prepared.structured_content["blocks"][0]["id"] == "B0001",
            "Specification preparation must expose source block IDs",
        )
        print("PASS  Server supplies review/planning prompts, instructions, and source blocks")
        report = {
            "plan_id": proposal["id"],
            "task_id": "T1",
            "implementation_revision": (
                await client.call_tool("get_index_status")
            ).structured_content["snapshot"]["commit"],
        }
        assessed = await client.call_tool("assess_task", {"report": report})
        require(
            not assessed.is_error
            and assessed.structured_content["recommendation"] == "needs_evidence",
            "A task with no evidence cannot be supported",
        )
        require(
            assessed.structured_content["task_status_changed"] is False,
            "Advisory assessment must not change task state",
        )
        print("PASS  Acceptance assessment requests evidence and leaves task state unchanged")
        cyclic = json.loads(json.dumps(proposal))
        cyclic["tasks"][0]["depends_on"] = ["T2"]
        report = await client.call_tool("validate_plan", {"proposal": cyclic})
        require(
            not report.is_error and not report.structured_content["valid"],
            "A cyclic dependency graph must fail validation",
        )
        denied = await client.call_tool("submit_plan", {"proposal": cyclic})
        require(denied.is_error, "A cyclic plan must not be persisted")
        print("PASS  Cyclic task dependencies fail validation and cannot be submitted")


def check_planning(
    database,
    snapshot,
    workspace,
    coordination=False,
    workspaces=False,
    workers=False,
    providers=False,
):
    proposal = json.loads((PROJECT / "examples" / "feature-plan.json").read_text())
    proposal["snapshot_id"] = snapshot
    path = workspace / "feature-plan.json"
    path.write_text(json.dumps(proposal, indent=2))
    specification = workspace / "feature-spec.md"
    specification.write_text(proposal["specification"])
    prepared = subprocess.run(
        [sys.executable, "-m", "worker_bees", "prepare-spec", str(specification)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    require(json.loads(prepared.stdout)["blocks"][0]["id"] == "B0001", "CLI source intake failed")
    (workspace / "assessment-request.json").write_text(
        json.dumps(
            {
                "plan_id": proposal["id"],
                "task_id": "T1",
                "implementation_revision": cli(database, "status")["snapshot"]["commit"],
                "evidence": [],
                "reviews": [],
            },
            indent=2,
        )
    )
    report = cli(database, "validate-plan", str(path))
    require(
        report["valid"] and report["ordered_task_ids"] == ["T1", "T2"],
        "Example plan must validate in dependency order",
    )
    require(report["assessment"] == "unverified_proposal", "A plan must not imply approval")
    first = cli(database, "submit-plan", str(path))
    retry = cli(database, "submit-plan", str(path))
    require(first["created"] and not retry["created"], "Identical retries must not duplicate work")
    tasks = cli(database, "list-tasks", proposal["id"])
    require(tasks["total"] == 2, "Expected two tracked tasks")
    require(
        all(task["status"] == "draft" and task["owner"] is None for task in tasks["tasks"]),
        "Tasks must remain unowned drafts",
    )
    require(
        tasks["tasks"][1]["depends_on"] == [proposal["id"] + ":T1"],
        "Second task must depend on the first",
    )
    print(
        "PASS  Plan validation and idempotent submission create two dependent, unowned draft tasks"
    )
    updated = workspace / "updated-spec.txt"
    updated.write_text(proposal["specification"] + " Also support refunds.")
    view = cli(database, "get-plan", proposal["id"], "--spec-file", str(updated))
    require(
        view["needs_reassessment"] and "specification_changed" in view["reasons"],
        "Changed specifications must require reassessment",
    )
    print("PASS  A changed feature specification flags the stored plan for reassessment")
    asyncio.run(asyncio.wait_for(check_planning_mcp(database, snapshot, proposal), timeout=30))
    check_approvals(
        database,
        workspace,
        proposal["id"],
        coordination=coordination,
        workspaces=workspaces,
        workers=workers,
        providers=providers,
    )


def check_approvals(
    database,
    workspace,
    plan_id,
    coordination=False,
    workspaces=False,
    workers=False,
    providers=False,
):
    policy = cli(database, "check-task-policy", plan_id, "T1")
    require(policy["policy"]["decision"] == "require_approval", "Draft requires operator consent")
    request = {
        "plan_id": plan_id,
        "task_id": "T1",
        "submission_sha256": policy["submission_sha256"],
        "specification_sha256": policy["specification_sha256"],
        "expected_generation": 0,
        "action": "approve",
        "reason": "Simulated operator approval for the disposable sample only.",
    }
    path = workspace / "approval-request.json"
    path.write_text(json.dumps(request, indent=2))
    receipt = cli(database, "decide-task", str(path))
    require(receipt["task"]["status"] == "ready", "Approved task should be ready")
    require(receipt["policy"]["policy"]["decision"] == "allow", "Preparation gates should pass")
    require(receipt["policy"]["execution_available"] is False, "Execution must remain disabled")
    if coordination:
        asyncio.run(
            asyncio.wait_for(
                check_leases_mcp(
                    database,
                    policy,
                    workspace if workspaces else None,
                    workers=workers,
                    providers=providers,
                ),
                timeout=60,
            )
        )
    dependent = cli(database, "check-task-policy", plan_id, "T2")
    require(
        any(b.startswith("dependency_incomplete:") for b in dependent["blockers"]),
        "An incomplete dependency must block assignment",
    )
    request.update(
        action="revoke", expected_generation=1, reason="End sample approval demonstration."
    )
    revoke_path = workspace / "revocation-request.json"
    revoke_path.write_text(json.dumps(request, indent=2))
    revoked = cli(database, "decide-task", str(revoke_path))
    require(revoked["task"]["status"] == "draft", "Revocation should restore the draft")
    require(revoked["policy"]["approval_generation"] == 2, "History must preserve both decisions")
    # Leave a valid example for a fresh operator decision rather than a stale replay.
    request.update(
        action="approve",
        expected_generation=2,
        reason="REPLACE after reviewing the sample and its current specification.",
    )
    path.write_text(json.dumps(request, indent=2))
    print("PASS  Simulated operator approval/revocation is audited and never enables execution")


async def check_leases_mcp(database, policy, workspace=None, workers=False, providers=False):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "worker_bees",
            "serve",
            "--db",
            str(database),
            "--snapshot",
            policy["snapshot_id"],
            "--enable-planning",
            "--enable-coordination",
        ],
    )
    async with Client(parameters, read_timeout_seconds=10) as client:
        require(len((await client.list_tools()).tools) == 21, "Expected 21 coordination tools")
        request = {
            "plan_id": policy["plan_id"],
            "task_id": policy["task_id"],
            "owner": "sample-bee",
            "submission_sha256": policy["submission_sha256"],
            "specification_sha256": policy["specification_sha256"],
            "expected_approval_generation": 1,
            "expected_lease_generation": 0,
        }
        granted = await client.call_tool("claim_task", {"request": request})
        require(not granted.is_error, "Sample lease claim failed")
        grant = granted.structured_content
        require(grant["lease"]["effective_owner"] == "sample-bee", "Lease owner must be visible")
        require(
            grant["lease"]["execution_available"] is False, "Claim must not authorize execution"
        )
        credentials = {
            "plan_id": request["plan_id"],
            "task_id": request["task_id"],
            "owner": "sample-bee",
            "lease_id": grant["lease"]["lease_id"],
            "generation": grant["lease"]["generation"],
            "token": grant["token"],
        }
        replay = await client.call_tool("claim_task", {"request": request})
        require(replay.is_error, "A claim retry must not create a duplicate reservation")
        renewed = await client.call_tool(
            "renew_task_lease",
            {
                "request": credentials
                | {
                    "specification_sha256": request["specification_sha256"],
                }
            },
        )
        require(
            not renewed.is_error and renewed.structured_content["state"] == "active",
            "Heartbeat failed",
        )
        if workspace is not None:
            context = credentials | {"specification_sha256": request["specification_sha256"]}
            brief = await client.call_tool("get_task_brief", {"request": context})
            require(
                not brief.is_error and brief.structured_content["task"]["id"] == "T1",
                "Brief export failed",
            )
            # Credentials exist only in a private temporary directory, never in the retained demo.
            with tempfile.TemporaryDirectory(prefix="worker-bees-private-context-") as private:
                context_file = Path(private) / "context.json"
                context_file.write_text(json.dumps(context))
                context_file.chmod(0o600)
                manifest = cli(
                    database,
                    "prepare-workspace",
                    str(context_file),
                    str(workspace / "task-workspace"),
                )
                if workers:
                    profile = workspace / "demo-worker-profile.json"
                    profile.write_text(
                        json.dumps(
                            {
                                "id": "deterministic-demo",
                                "argv": [
                                    sys.executable,
                                    "-c",
                                    "import json,sys; x=json.load(sys.stdin); "
                                    "print('Demo task:', x['brief']['task']['id'])",
                                ],
                                "timeout_seconds": 10,
                            }
                        )
                    )
                    run = cli(
                        database,
                        "run-worker",
                        str(context_file),
                        str(workspace / "task-workspace"),
                        str(profile),
                    )
                    require(
                        run["status"] == "exited" and run["exit_code"] == 0,
                        "Deterministic demo worker must exit successfully",
                    )
                    require(
                        run["acceptance_verified"] is False and run["task_status_changed"] is False,
                        "Process success must not establish task satisfaction",
                    )
                    inspected = await client.call_tool("get_worker_run", {"run_id": run["id"]})
                    require(not inspected.is_error, "MCP worker inspection failed")
                    print("PASS  Deterministic operator worker exits without completing the task")
            if providers:
                # Each provider is exercised through the actual worker supervisor, with mock HTTP.
                with tempfile.TemporaryDirectory(prefix="worker-bees-provider-context-") as private:
                    context_file = Path(private) / "context.json"
                    context_file.write_text(json.dumps(context))
                    context_file.chmod(0o600)
                    for provider in ["openai", "gemini"]:
                        config_file = workspace / f"{provider}-provider.json"
                        config_file.write_text(
                            json.dumps(
                                {
                                    "provider": provider,
                                    "model": "offline-mock-model",
                                    "context_paths": ["shop/pricing.py"],
                                }
                            )
                        )
                        profile_file = workspace / f"{provider}-worker-profile.json"
                        profile_file.write_text(
                            json.dumps(
                                {
                                    "id": f"offline-{provider}",
                                    "argv": [
                                        sys.executable,
                                        str(PROJECT / "scripts" / "mock_provider_worker.py"),
                                        str(config_file),
                                    ],
                                    "timeout_seconds": 15,
                                }
                            )
                        )
                        run = cli(
                            database,
                            "run-worker",
                            str(context_file),
                            str(workspace / "task-workspace"),
                            str(profile_file),
                        )
                        require(run["status"] == "exited", "Mock provider worker failed")
                        report = json.loads(
                            (Path(run["directory"]) / "provider" / "report.json").read_text()
                        )
                        require(
                            report["status"] == "proposed"
                            and report["network_mode"] == "injected_transport",
                            "Expected mock proposal",
                        )
                        require(Path(report["diff_file"]).is_file(), "Expected reviewable diff")
                        print(
                            f"PASS  Mocked {provider} worker exports a proposal "
                            "without applying changes"
                        )
            require(manifest["status"] == "prepared", "Sample workspace must be prepared")
            require(
                manifest["execution_available"] is False, "Workspace must not authorize execution"
            )
            print("PASS  Operator prepares a detached workspace and lease-bound task brief")
        if workers:
            # A deliberate retry uses new assignment credentials and a fresh checkout.
            released = await client.call_tool("release_task_lease", {"request": credentials})
            require(not released.is_error, "Release before restart failed")
            granted = await client.call_tool(
                "claim_task",
                {
                    "request": request
                    | {
                        "expected_lease_generation": credentials["generation"],
                        "ttl_seconds": 180,
                    }
                },
            )
            require(not granted.is_error, "New reservation for restart failed")
            grant = granted.structured_content
            credentials = credentials | {
                "lease_id": grant["lease"]["lease_id"],
                "generation": grant["lease"]["generation"],
                "token": grant["token"],
            }
            with tempfile.TemporaryDirectory(prefix="worker-bees-restart-context-") as private:
                context_file = Path(private) / "context.json"
                context_file.write_text(
                    json.dumps(
                        credentials
                        | {
                            "specification_sha256": request["specification_sha256"],
                        }
                    )
                )
                context_file.chmod(0o600)
                destination = workspace / "restart-workspace"
                cli(database, "prepare-workspace", str(context_file), str(destination))
                restarted = cli(
                    database,
                    "restart-worker-run",
                    run["id"],
                    str(context_file),
                    str(destination),
                    str(profile),
                )
                require(
                    restarted["status"] == "exited" and restarted["restart_of"] == run["id"],
                    "Controlled restart failed",
                )
                require(
                    not restarted["acceptance_verified"], "Restart must not establish acceptance"
                )
            print("PASS  Controlled restart uses fresh lease/workspace and retains history")
        released = await client.call_tool("release_task_lease", {"request": credentials})
        require(
            not released.is_error and released.structured_content["state"] == "released",
            "Release failed",
        )
        print(
            "PASS  Explicit MCP coordination claims, heartbeats, and releases "
            "without executing code"
        )


def command_text(arguments):
    return subprocess.list2cmdline(arguments) if os.name == "nt" else shlex.join(arguments)


def spot_check(
    workspace,
    keep=False,
    planning=False,
    coordination=False,
    workspaces=False,
    workers=False,
    providers=False,
):
    workspaces = workspaces or workers or providers
    coordination = coordination or workspaces
    planning = planning or coordination
    repository = workspace / "repository"
    shutil.copytree(PROJECT / "tests" / "fixtures" / "python_app", repository)
    (workspace / "empty-hooks").mkdir()
    git(repository, "init", "-b", "main")
    git(repository, "add", "--all")
    git(repository, "commit", "-m", "Create Worker Bees spot-check fixture")
    database = workspace / "state.db"
    status = cli(database, "index", str(repository))
    require(status["snapshot"]["status"] == "complete", "Fixture index should be complete")
    require(status["snapshot"]["indexed_files"] == 3, "Expected three Python files")
    snapshot = status["snapshot"]["id"]
    print("PASS  Three committed Python files indexed without executing the application")
    found = cli(database, "find", "shop.pricing.total")
    require(found["total"] == 1, "Expected one total function")
    symbol = found["items"][0]["id"]
    references = cli(database, "references", symbol)
    require(references["total"] == 3, "Expected three potential callers of total")
    require(
        all(item["path"] == "shop/service.py" for item in references["items"]),
        "Expected callers in service.py",
    )
    print("PASS  Alias and relative-import analysis finds three potential callers")
    unknowns = cli(database, "unresolved")
    expressions = {item["expression"] for item in unknowns["items"]}
    require({"handler", "self.quote"}.issubset(expressions), "Dynamic calls must stay unknown")
    print("PASS  Dynamic handler and instance-method calls remain explicitly unresolved")
    before = cli(database, "context", symbol)
    source = repository / "shop" / "pricing.py"
    committed = source.read_bytes()
    try:
        source.write_text("# An uncommitted edit that must not affect the snapshot\n")
        after = cli(database, "context", symbol)
        require(before["source"] == after["source"], "Context changed with the working tree")
    finally:
        source.write_bytes(committed)
    print("PASS  Stored source context survives uncommitted working-tree edits")
    affected = cli(database, "impact", "shop.pricing.normalize", "--depth", "2")
    require(affected["total"] == 4, "Expected four potential callers within two levels")
    print("PASS  Bounded impact query returns the four expected affected symbols")
    asyncio.run(asyncio.wait_for(check_mcp(database, snapshot, symbol), timeout=30))
    if planning:
        check_planning(
            database,
            snapshot,
            workspace,
            coordination=coordination,
            workspaces=workspaces,
            workers=workers,
            providers=providers,
        )
    print(f"\nCommit:   {status['snapshot']['commit']}")
    print(f"Snapshot: {snapshot}")
    if not keep:
        return
    print("\nManual inspection commands:")
    for arguments in [
        ["worker-bees", "status", "--db", str(database)],
        ["worker-bees", "references", "shop.pricing.total", "--db", str(database)],
        ["worker-bees", "unresolved", "--db", str(database)],
        ["worker-bees", "serve", "--db", str(database), "--snapshot", snapshot],
    ]:
        print(command_text(["uv", "run", *arguments]))
    if planning:
        for arguments in [
            ["get-plan", "negative-price-validation"],
            ["list-tasks", "negative-price-validation"],
        ]:
            print(command_text(["uv", "run", "worker-bees", *arguments, "--db", str(database)]))
        print(f"Editable plan example: {workspace / 'feature-plan.json'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--keep", type=Path, help="Keep the demo at this new directory; refuses overwrite"
    )
    parser.add_argument("--planning", action="store_true", help="Also test opt-in feature planning")
    parser.add_argument(
        "--coordination",
        action="store_true",
        help="Also test approval and opt-in assignment leases on the sample",
    )
    parser.add_argument(
        "--workspaces",
        action="store_true",
        help="Also prepare a detached task worktree and brief in the sample",
    )
    parser.add_argument(
        "--workers",
        action="store_true",
        help="Also run a deterministic operator-configured demo worker",
    )
    parser.add_argument(
        "--providers",
        action="store_true",
        help="Exercise both provider payloads with mocked HTTP, never live APIs",
    )
    arguments = parser.parse_args()
    try:
        if arguments.keep:
            workspace = arguments.keep.expanduser().resolve()
            workspace.mkdir(parents=True, exist_ok=False)
            print(f"Demo directory: {workspace}\n")
            spot_check(
                workspace,
                keep=True,
                planning=arguments.planning,
                coordination=arguments.coordination,
                workspaces=arguments.workspaces,
                workers=arguments.workers,
                providers=arguments.providers,
            )
        else:
            with tempfile.TemporaryDirectory(prefix="worker-bees-spot-check-") as temporary:
                spot_check(
                    Path(temporary).resolve(),
                    planning=arguments.planning,
                    coordination=arguments.coordination,
                    workspaces=arguments.workspaces,
                    workers=arguments.workers,
                    providers=arguments.providers,
                )
            print("\nTemporary demo removed. Use --keep NEW_DIRECTORY to inspect it afterward.")
    except (RuntimeError, OSError, subprocess.SubprocessError, TimeoutError) as error:
        print(f"FAIL  {error}", file=sys.stderr)
        return 1
    print("\nAll spot checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

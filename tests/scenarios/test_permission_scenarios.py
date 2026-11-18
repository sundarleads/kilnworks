"""Permission scenarios for kilnworks-deploy.sh and kilnworks-onboard-agency.sh (no workspace needed).

Made by Yougasundar Panneer Selvam on 18 Oct 2026. Part of Kilnworks (built on Databricks Labs DQX).

The scripts run in a sandbox copy against tests/scenarios/uc_emulator.py, which checks permissions as
Unity Catalog does (see its docstring). Each scenario starts from a known state, runs the scripts, and
checks the exit code, the text, and the final access of each identity.

Run: uv run --no-project --with pytest python -m pytest -q tests/scenarios
Needs: bash, git, python3.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 (reviewed: the tests run our own scripts in a sandbox)
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).parent))
import uc_emulator as emu  # noqa: E402

ME = "admin@example.com"
OWNER_SP = "id-kilnworks_owner_sp"
RUNNER_SP = "id-kilnworks_runner_sp"
AGENCY = "community_grants"
AGENCY_SP = f"id-kilnworks-runner-{AGENCY}"
APP_SP = "app-sp"


# ----------------------------------------------------------------------------- sandbox


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    """A copy of the Kilnworks folder with a small fake dqx/ git repository and shims on PATH."""
    for part in ("scripts", "pipeline", "dqx-overrides"):
        shutil.copytree(ROOT / part, tmp_path / part)
    app = tmp_path / "dqx" / "app"
    (app / "node_modules").mkdir(parents=True)
    (app / "README.md").write_text("fake DQX Studio for the scenario tests\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(tmp_path / "dqx")]
    for cmd in (
        ["init", "-q", "-b", "main"],
        ["add", "-A"],
        ["commit", "-q", "-m", "base"],
        ["tag", "studio-v0.1.0"],
        ["checkout", "-q", "-b", "kilnworks"],
    ):
        # Bandit B603/B607 reviewed: git with fixed arguments, in a temporary folder.
        subprocess.run([*git, *cmd], check=True)  # nosec B603 B607
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shims = {
        "databricks": f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).parent / "uc_emulator.py"}" "$@"\n',
        # uv: the Lakebase owner step needs a real Lakebase; its own tests are in tests/lakebase.
        "uv": '#!/bin/sh\necho "  OK: Lakebase owner step (emulated)"\n',
        "yarn": "#!/bin/sh\necho 1.22.22\n",
        "node": "#!/bin/sh\necho v22.0.0\n",
    }
    for name, text in shims.items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    return tmp_path


def write_state(sandbox: Path, state: dict[str, Any]) -> None:
    state.setdefault("log", [])
    (sandbox / "state.json").write_text(json.dumps(state))


def read_state(sandbox: Path) -> dict[str, Any]:
    return json.loads((sandbox / "state.json").read_text())


def run(sandbox: Path, script: str, *args: str) -> tuple[int, str]:
    env = {**os.environ, "PATH": f"{sandbox / 'bin'}:{os.environ['PATH']}", "KW_EMU_STATE": str(sandbox / "state.json")}
    env.pop("KILNWORKS_ACCOUNT_ID", None)
    # Bandit B603/B607 reviewed: bash runs our own script from the sandbox, with fixed arguments.
    done = subprocess.run(  # nosec B603 B607
        ["bash", str(sandbox / "scripts" / script), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


# ----------------------------------------------------------------------------- start states


def sec(owner: str, grants: dict[str, list[str]] | None = None) -> dict[str, Any]:
    return {"owner": owner, "grants": grants or {}}


def agency_catalog(owner: str = ME) -> dict[str, Any]:
    return {
        f"catalog:{AGENCY}": sec(owner),
        f"schema:{AGENCY}.bronze": sec(owner),
        f"schema:{AGENCY}.silver": sec(owner),
        f"schema:{AGENCY}.quarantine": sec(owner),
        f"table:{AGENCY}.bronze.applicants": sec(owner),
    }


def sps(*names: str) -> dict[str, Any]:
    return {n: {"applicationId": f"id-{n}", "id": f"scim-{n}", "displayName": n} for n in names}


def new_workspace() -> dict[str, Any]:
    """Nothing of Kilnworks is there. The user owns the agency catalog."""
    return {"me": ME, "sps": {}, "sp_user_roles": [], "securables": agency_catalog(), "jobs": {}, "app": None}


def gensi_now() -> dict[str, Any]:
    """The GenSI workspace at 23:37 on 18 Oct 2026: second deploy after the move to kilnworks.landing."""
    securables = {
        **agency_catalog(),
        # The access that the onboard script gave the agency service principal at 21:40.
        f"catalog:{AGENCY}": sec(ME, {AGENCY_SP: ["USE_CATALOG"]}),
        f"schema:{AGENCY}.bronze": sec(ME, {AGENCY_SP: ["SELECT", "USE_SCHEMA"]}),
        f"schema:{AGENCY}.silver": sec(ME, {AGENCY_SP: ["CREATE_TABLE", "MODIFY", "SELECT", "USE_SCHEMA"]}),
        f"schema:{AGENCY}.quarantine": sec(ME, {AGENCY_SP: ["CREATE_TABLE", "MODIFY", "SELECT", "USE_SCHEMA"]}),
        "catalog:kilnworks": sec(
            OWNER_SP,
            {
                ME: ["CREATE_SCHEMA", "MANAGE", "USE_CATALOG"],
                APP_SP: ["CREATE_SCHEMA", "USE_CATALOG"],
                RUNNER_SP: ["USE_CATALOG"],
                "account users": ["USE_CATALOG"],
                AGENCY_SP: ["USE_CATALOG"],
            },
        ),
        "schema:kilnworks.studio": sec(ME, {APP_SP: ["USE_SCHEMA", "SELECT", "MODIFY", "CREATE_TABLE"]}),
        "table:kilnworks.studio.kw_landing_runs": sec(OWNER_SP),
        "schema:kilnworks.landing": sec(
            OWNER_SP, {APP_SP: ["CREATE_TABLE", "MODIFY", "SELECT", "USE_SCHEMA"], AGENCY_SP: ["USE_SCHEMA"]}
        ),
        "table:kilnworks.landing.kw_landing_runs": sec(OWNER_SP, {AGENCY_SP: ["MODIFY", "SELECT"]}),
    }
    return {
        "me": ME,
        "sps": sps("kilnworks_owner_sp", "kilnworks_runner_sp", f"kilnworks-runner-{AGENCY}"),
        "sp_user_roles": [RUNNER_SP, AGENCY_SP],
        "securables": securables,
        "jobs": {
            "100": {
                "name": f"kilnworks-landing-{AGENCY}",
                "job_id": 100,
                "run_as": {"service_principal_name": AGENCY_SP},
            }
        },
        "app": {"sp": APP_SP, "state": "RUNNING"},
    }


def old_layout() -> dict[str, Any]:
    """Before the landing schema: runs table in kilnworks.studio, the user has MANAGE and USE CATALOG only."""
    state = gensi_now()
    for k in ("schema:kilnworks.landing", "table:kilnworks.landing.kw_landing_runs"):
        state["securables"].pop(k)
    state["securables"]["catalog:kilnworks"]["grants"][ME] = ["MANAGE", "USE_CATALOG"]
    return state


def all_ok(state: dict[str, Any]) -> dict[str, bool]:
    return emu.access_report(state, AGENCY)


# ----------------------------------------------------------------------------- scenarios


def test_new_workspace_end_to_end(sandbox: Path) -> None:
    write_state(sandbox, new_workspace())

    code, text = run(sandbox, "kilnworks-deploy.sh", "ws")
    assert code == 2, text  # first time: the role on the task runner
    assert "STOP (one time for kilnworks_runner_sp)" in text
    state = read_state(sandbox)
    state["sp_user_roles"].append(RUNNER_SP)  # the user does the clicks
    write_state(sandbox, state)

    code, text = run(sandbox, "kilnworks-deploy.sh", "ws")
    assert code == 0, text
    assert "MISSING" not in text
    state = read_state(sandbox)
    assert state["securables"]["catalog:kilnworks"]["owner"] == OWNER_SP
    assert state["securables"]["schema:kilnworks.landing"]["owner"] == OWNER_SP
    assert state["securables"]["table:kilnworks.landing.kw_landing_runs"]["owner"] == OWNER_SP

    code, text = run(sandbox, "kilnworks-onboard-agency.sh", AGENCY, "ws")
    assert code == 2, text  # first time: the role on the agency service principal
    state = read_state(sandbox)
    state["sp_user_roles"].append(AGENCY_SP)
    write_state(sandbox, state)

    code, text = run(sandbox, "kilnworks-onboard-agency.sh", AGENCY, "ws")
    assert code == 0, text
    assert f"Agency {AGENCY} is onboarded." in text
    assert all(all_ok(read_state(sandbox)).values()), all_ok(read_state(sandbox))


def test_deploy_again_keeps_the_agency_access(sandbox: Path) -> None:
    """The DQX bundle resets the Studio schema grants. The landing schema keeps its grants."""
    write_state(sandbox, gensi_now())
    code, text = run(sandbox, "kilnworks-deploy.sh", "ws")
    assert code == 0, text
    assert all(all_ok(read_state(sandbox)).values()), all_ok(read_state(sandbox))
    code, text = run(sandbox, "kilnworks-deploy.sh", "ws")
    assert code == 0, text
    assert all(all_ok(read_state(sandbox)).values())


def test_gensi_now_deploy_then_onboard(sandbox: Path) -> None:
    """The failure at 23:37: the landing schema belongs to kilnworks_owner_sp and the user has no access."""
    write_state(sandbox, gensi_now())
    code, text = run(sandbox, "kilnworks-deploy.sh", "ws", "--warehouse-id", "wh1")
    assert code == 0, text
    assert "MISSING" not in text
    code, text = run(sandbox, "kilnworks-onboard-agency.sh", AGENCY, "ws", "--warehouse-id", "wh1")
    assert code == 0, text
    assert all(all_ok(read_state(sandbox)).values())


def test_old_layout_moves_to_the_landing_schema(sandbox: Path) -> None:
    """Runs table in kilnworks.studio; the user has MANAGE and USE CATALOG only (no CREATE SCHEMA)."""
    write_state(sandbox, old_layout())
    code, text = run(sandbox, "kilnworks-deploy.sh", "ws")
    assert code == 0, text
    state = read_state(sandbox)
    assert "schema:kilnworks.landing" in state["securables"]
    assert "Runs copied from kilnworks.studio.kw_landing_runs" in text
    code, text = run(sandbox, "kilnworks-onboard-agency.sh", AGENCY, "ws")
    assert code == 0, text
    assert all(all_ok(read_state(sandbox)).values())


def test_second_admin_without_manage_stops_at_step_3(sandbox: Path) -> None:
    state = gensi_now()
    state["me"] = "other.admin@example.com"
    write_state(sandbox, state)
    code, text = run(sandbox, "kilnworks-deploy.sh", "ws")
    assert code == 1, text
    assert "STOP: you have no access to catalog kilnworks" in text
    assert "Traceback" not in text


def test_second_admin_with_manage_can_deploy_and_onboard(sandbox: Path) -> None:
    state = gensi_now()
    other = "other.admin@example.com"
    state["me"] = other
    state["securables"]["catalog:kilnworks"]["grants"][other] = ["MANAGE"]
    state["securables"][f"catalog:{AGENCY}"]["grants"][other] = ["MANAGE", "USE_CATALOG"]
    write_state(sandbox, state)
    code, text = run(sandbox, "kilnworks-deploy.sh", "ws")
    assert code == 0, text
    code, text = run(sandbox, "kilnworks-onboard-agency.sh", AGENCY, "ws")
    assert code == 0, text
    assert all(all_ok(read_state(sandbox)).values())


def test_onboard_fails_when_the_user_cannot_manage_the_agency_catalog(sandbox: Path) -> None:
    state = gensi_now()
    state["securables"].update(agency_catalog(owner="agency.owner@example.com"))
    write_state(sandbox, state)
    code, text = run(sandbox, "kilnworks-onboard-agency.sh", AGENCY, "ws")
    assert code == 1, text
    assert "or you have no access to it" in text


def test_onboard_fails_when_the_agency_catalog_is_missing(sandbox: Path) -> None:
    write_state(sandbox, gensi_now())
    code, text = run(sandbox, "kilnworks-onboard-agency.sh", "no_such_catalog", "ws")
    assert code == 1, text
    assert "Catalog no_such_catalog not found" in text


def test_onboard_before_deploy_stops(sandbox: Path) -> None:
    write_state(sandbox, new_workspace())
    code, text = run(sandbox, "kilnworks-onboard-agency.sh", AGENCY, "ws")
    assert code == 1, text
    assert "Run scripts/kilnworks-deploy.sh first" in text


def test_wrong_warehouse_id_stops_both_scripts(sandbox: Path) -> None:
    write_state(sandbox, gensi_now())
    for script, args in (("kilnworks-deploy.sh", ["ws"]), ("kilnworks-onboard-agency.sh", [AGENCY, "ws"])):
        code, text = run(sandbox, script, *args, "--warehouse-id", "nope9")
        assert code == 1, text
        assert "warehouse nope9 is not in this workspace" in text


def test_new_workspace_runs_again_with_no_change(sandbox: Path) -> None:
    """Deploy and onboard a second time: same result, the agency access stays."""
    state = new_workspace()
    state["sp_user_roles"] = [RUNNER_SP, AGENCY_SP]
    write_state(sandbox, state)
    for _ in range(2):
        code, text = run(sandbox, "kilnworks-deploy.sh", "ws")
        assert code == 0, text
        code, text = run(sandbox, "kilnworks-onboard-agency.sh", AGENCY, "ws")
        assert code == 0, text
        assert all(all_ok(read_state(sandbox)).values()), all_ok(read_state(sandbox))
    jobs = read_state(sandbox)["jobs"]
    assert len(jobs) == 1  # the second onboard updates the job, it does not make a second one


def ai_schema(owner: str) -> dict[str, Any]:
    return {"catalog:ai_platform": sec(owner), "schema:ai_platform.models": sec(owner)}


def test_ai_schema_of_the_user_gets_access(sandbox: Path) -> None:
    state = gensi_now()
    state["securables"].update(ai_schema(ME))
    write_state(sandbox, state)
    code, text = run(sandbox, "kilnworks-deploy.sh", "ws", "--ai-schema", "ai_platform.models")
    assert code == 0, text
    assert "OK       AI models in ai_platform.models: the app can use them" in text
    privs = emu.privileges(read_state(sandbox), APP_SP, "ai_platform.models")
    assert {"USE_CATALOG", "USE_SCHEMA", "EXECUTE"} <= privs


def test_ai_schema_of_another_owner_stops(sandbox: Path) -> None:
    state = gensi_now()
    state["securables"].update(ai_schema("someone.else@example.com"))
    write_state(sandbox, state)
    code, text = run(sandbox, "kilnworks-deploy.sh", "ws", "--ai-schema", "ai_platform.models")
    assert code == 1, text
    assert "STOP: you must own ai_platform.models or have MANAGE on it" in text


def test_onboard_stops_when_the_role_on_the_agency_service_principal_is_missing(sandbox: Path) -> None:
    state = gensi_now()
    state["sp_user_roles"] = [RUNNER_SP]
    write_state(sandbox, state)
    code, text = run(sandbox, "kilnworks-onboard-agency.sh", AGENCY, "ws")
    assert code == 2, text
    assert f"STOP (one time for kilnworks-runner-{AGENCY})" in text
    assert "Then run again: bash scripts/kilnworks-onboard-agency.sh community_grants ws" in text

"""Unity Catalog and workspace emulator for the Kilnworks script scenarios (no workspace needed).

Made by Yougasundar Panneer Selvam on 18 Oct 2026. Part of Kilnworks (built on Databricks Labs DQX).

The scenario tests put a `databricks` shim on PATH that calls this file. The emulator keeps a JSON state
(owners, grants, service principals, jobs, app) and checks permissions as Unity Catalog does:
- Privileges on a catalog or schema apply to all objects below it.
- The owner of an object has all privileges on it.
- Reading or using an object needs USE CATALOG and USE SCHEMA on its parents (or ownership).
- MANAGE (or ownership of the object or a parent) lets a user give access and change the owner.
  It does not give data access or CREATE rights.
- CREATE SCHEMA IF NOT EXISTS on a schema that exists needs no more access (found in the workspace).
  CREATE TABLE IF NOT EXISTS always needs USE SCHEMA and CREATE TABLE (found in the workspace).
- The DQX bundle sets the grant list of the Studio schema at each deploy (found in the workspace).
- A job can run as a service principal only when the user has "Service Principal: User" on it.

Rules marked "found in the workspace" come from the GenSI workspace tests of 18 Oct 2026.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

STUDIO_SCHEMA = "kilnworks.studio"  # the schema whose grants the DQX bundle manages

# ----------------------------------------------------------------------------- state


def load() -> dict[str, Any]:
    with open(os.environ["KW_EMU_STATE"], encoding="utf-8") as f:
        return json.load(f)


def save(state: dict[str, Any]) -> None:
    with open(os.environ["KW_EMU_STATE"], "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)


def fail(message: str, code: int = 1) -> None:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(code)


def out(value: Any) -> None:
    print(json.dumps(value))


# ----------------------------------------------------------------------------- securables


def key(kind: str, name: str) -> str:
    return f"{kind}:{name}"


def parents(name: str) -> list[str]:
    """Keys of the object and its parents, object first."""
    parts = name.split(".")
    kinds = ["catalog", "schema", "table"]
    return [key(kinds[i - 1], ".".join(parts[:i])) for i in range(len(parts), 0, -1)]


def obj(state: dict[str, Any], kind: str, name: str) -> dict[str, Any] | None:
    return state["securables"].get(key(kind, name))


def privileges(state: dict[str, Any], principal: str, name: str) -> set[str]:
    """Privileges of a principal on an object: own grants plus grants on the parents."""
    result: set[str] = set()
    for k in parents(name):
        sec = state["securables"].get(k)
        if sec:
            result |= set(sec.get("grants", {}).get(principal, []))
    return result


def owns(state: dict[str, Any], principal: str, kind: str, name: str) -> bool:
    sec = obj(state, kind, name)
    return bool(sec and sec["owner"] == principal)


def has(state: dict[str, Any], principal: str, privilege: str, kind: str, name: str) -> bool:
    if owns(state, principal, kind, name):
        return True
    privs = privileges(state, principal, name)
    return privilege in privs or "ALL_PRIVILEGES" in privs


def can_use(state: dict[str, Any], principal: str, name: str) -> bool:
    """USE CATALOG on the catalog, and USE SCHEMA on the schema when the object is in a schema."""
    parts = name.split(".")
    if not has(state, principal, "USE_CATALOG", "catalog", parts[0]):
        return False
    return len(parts) < 2 or has(state, principal, "USE_SCHEMA", "schema", ".".join(parts[:2]))


def can_manage(state: dict[str, Any], principal: str, name: str) -> bool:
    """Owner of the object or of a parent, or MANAGE on the object or a parent."""
    for k in parents(name):
        sec = state["securables"].get(k)
        if sec and sec["owner"] == principal:
            return True
    return "MANAGE" in privileges(state, principal, name)


def can_read(state: dict[str, Any], principal: str, kind: str, name: str) -> bool:
    """Read the object's details (owner): owner, MANAGE (also from a parent), or use plus any privilege."""
    if can_manage(state, principal, name):
        return True
    return can_use(state, principal, name) and bool(privileges(state, principal, name))


def create(state: dict[str, Any], kind: str, name: str, owner: str) -> None:
    state["securables"][key(kind, name)] = {"owner": owner, "grants": {}}


# ----------------------------------------------------------------------------- SQL


def sql_name(text: str) -> str:
    return ".".join(re.findall(r"`([^`]+)`", text))


def run_sql(state: dict[str, Any], me: str, sql: str) -> None:
    flat = " ".join(sql.split())
    if m := re.match(r"CREATE CATALOG IF NOT EXISTS (`[^`]+`)", flat):
        name = sql_name(m.group(1))
        if not obj(state, "catalog", name):
            create(state, "catalog", name, me)
        return
    if m := re.match(r"CREATE SCHEMA IF NOT EXISTS (`[^`]+`\.`[^`]+`)", flat):
        name = sql_name(m.group(1))
        catalog = name.split(".")[0]
        if obj(state, "schema", name):
            return
        if not obj(state, "catalog", catalog):
            fail(f"NO_SUCH_CATALOG_EXCEPTION: Catalog '{catalog}' does not exist.")
        if not (
            owns(state, me, "catalog", catalog)
            or (
                has(state, me, "USE_CATALOG", "catalog", catalog)
                and has(state, me, "CREATE_SCHEMA", "catalog", catalog)
            )
        ):
            fail(f"BAD_REQUEST PERMISSION_DENIED: User does not have CREATE SCHEMA on Catalog '{catalog}'.")
        create(state, "schema", name, me)
        return
    if m := re.match(r"CREATE TABLE IF NOT EXISTS (`[^`]+`\.`[^`]+`\.`[^`]+`)", flat):
        name = sql_name(m.group(1))
        schema = ".".join(name.split(".")[:2])
        if not obj(state, "schema", schema):
            fail(f"[SCHEMA_NOT_FOUND] The schema `{schema}` cannot be found.")
        if not (can_use(state, me, schema) and has(state, me, "CREATE_TABLE", "schema", schema)):
            fail(f"BAD_REQUEST PERMISSION_DENIED: User does not have CREATE TABLE and USE SCHEMA on Schema '{schema}'.")
        if not obj(state, "table", name):
            create(state, "table", name, me)
        return
    if m := re.match(r"ALTER (CATALOG|SCHEMA|TABLE) ((?:`[^`]+`\.?)+) OWNER TO `([^`]+)`", flat):
        kind, name, new_owner = m.group(1).lower(), sql_name(m.group(2)), m.group(3)
        sec = obj(state, kind, name)
        if not sec:
            fail(f"{kind} {name} does not exist.")
        if not can_manage(state, me, name):
            fail(f"PERMISSION_DENIED: User is not an owner of {kind.title()} '{name}'.")
        sec["owner"] = new_owner
        return
    if m := re.match(r"INSERT INTO ((?:`[^`]+`\.?){3}) SELECT \* FROM ((?:`[^`]+`\.?){3})", flat):
        target, source = sql_name(m.group(1)), sql_name(m.group(2))
        if not (can_use(state, me, source) and has(state, me, "SELECT", "table", source)):
            fail(f"PERMISSION_DENIED: User does not have SELECT on Table '{source}'.")
        if not (can_use(state, me, target) and has(state, me, "MODIFY", "table", target)):
            fail(f"PERMISSION_DENIED: User does not have MODIFY on Table '{target}'.")
        state["log"].append(f"copied {source} -> {target}")
        return
    fail(f"emulator: unknown SQL: {flat[:80]}", 9)


# ----------------------------------------------------------------------------- commands


def flag(args: list[str], name: str, default: str = "") -> str:
    return args[args.index(name) + 1] if name in args else default


def positional(args: list[str]) -> list[str]:
    """Arguments without flags and their values."""
    result, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in (
            "-p",
            "--profile",
            "-o",
            "--output",
            "--json",
            "--filter",
            "--principal",
            "--warehouse",
            "--name",
            "-t",
            "--target",
            "--display-name",
        ):
            skip = True
        elif not a.startswith("-"):
            result.append(a)
    return result


def sp_by_name(state: dict[str, Any], name: str) -> dict[str, Any] | None:
    return state["sps"].get(name)


def main(argv: list[str]) -> None:
    state = load()
    me = state["me"]
    state["log"].append(" ".join(argv))
    pos = positional(argv)
    cmd = pos[:2]

    if cmd == ["current-user", "me"]:
        out({"userName": me})
    elif cmd == ["warehouses", "list"]:
        out([{"id": "wh1", "enable_serverless_compute": True, "cluster_size": "2X-Small"}])
    elif cmd == ["warehouses", "update-permissions"]:
        out({})
    elif cmd[0] in ("catalogs", "schemas", "tables") and cmd[1] == "get":
        kind = cmd[0][:-1] if cmd[0] != "catalogs" else "catalog"
        name = pos[2]
        sec = obj(state, kind, name)
        if not sec:
            fail(f"{kind.title()} '{name}' does not exist.")
        if not can_read(state, me, kind, name):
            fail(f"PERMISSION_DENIED: User does not have USE SCHEMA or USE CATALOG for {kind} '{name}'.")
        out({"name": name, "owner": sec["owner"]})
    elif cmd == ["service-principals", "list"]:
        name = flag(argv, "--filter").split("'")[1]
        sp = sp_by_name(state, name)
        out([sp] if sp else [])
    elif cmd == ["service-principals", "create"]:
        name = flag(argv, "--display-name")
        sp = {"applicationId": f"id-{name}", "id": f"scim-{name}", "displayName": name}
        state["sps"][name] = sp
        out(sp)
    elif cmd == ["service-principals", "patch"]:
        out({})
    elif cmd == ["grants", "update"]:
        kind, name = pos[2], pos[3]
        if not (obj(state, kind, name)):
            fail(f"{kind} '{name}' does not exist.")
        if not can_manage(state, me, name):
            fail(f"PERMISSION_DENIED: User does not have MANAGE on {kind.title()} '{name}'.")
        sec = obj(state, kind, name)
        assert sec is not None
        for change in json.loads(flag(argv, "--json"))["changes"]:
            privs = set(sec["grants"].get(change["principal"], []))
            privs |= set(change.get("add", []))
            privs -= set(change.get("remove", []))
            sec["grants"][change["principal"]] = sorted(privs)
        out({})
    elif cmd == ["grants", "get-effective"]:
        kind, name, principal = pos[2], pos[3], flag(argv, "--principal")
        if not obj(state, kind, name):
            fail(f"{kind} '{name}' does not exist.")
        if principal != me and not can_manage(state, me, name):
            fail(f"PERMISSION_DENIED: cannot read the grants of {kind} '{name}'.")
        privs = sorted(
            privileges(state, principal, name) | ({"ALL_PRIVILEGES"} if owns(state, principal, kind, name) else set())
        )
        out({"privilege_assignments": [{"principal": principal, "privileges": [{"privilege": p} for p in privs]}]})
    elif pos[:3] == ["experimental", "aitools", "tools"]:
        run_sql(state, me, argv[-1])
        out({})
    elif cmd == ["apps", "get"]:
        app = state.get("app")
        if not app:
            fail("App 'kilnworks-studio' does not exist.")
        out({"service_principal_client_id": app["sp"], "app_status": {"state": app["state"]}})
    elif cmd in (["apps", "update-permissions"],):
        out({})
    elif cmd == ["apps", "get-permissions"]:
        out({"access_control_list": [{"group_name": "users", "all_permissions": [{"permission_level": "CAN_USE"}]}]})
    elif cmd == ["bundle", "validate"]:
        if "json" in argv:
            out(
                {
                    "variables": {
                        "catalog_owner": {"value": "kilnworks_owner_sp"},
                        "lakebase_endpoint": {"value": "projects/kilnworks-db/branches/dqx/endpoints/primary"},
                        "lakebase_database_name": {"value": "databricks_postgres"},
                        "lakebase_schema_name": {"value": "studio"},
                    }
                }
            )
        else:
            print("Validation OK!")
    elif cmd == ["bundle", "plan"]:
        out({"plan": {"resources.postgres_roles.app_sp": {"action": "skip"}}})
    elif cmd == ["bundle", "deploy"]:
        if not os.getcwd().endswith("pipeline"):
            # The Studio bundle: makes the app and sets the grant list of the Studio schema.
            if not state.get("app"):
                state["app"] = {"sp": "app-sp", "state": "STOPPED"}
            runner = sp_by_name(state, "kilnworks_runner_sp")
            if not obj(state, "schema", STUDIO_SCHEMA):
                create(state, "schema", STUDIO_SCHEMA, me)
            sec = obj(state, "schema", STUDIO_SCHEMA)
            assert sec is not None
            sec["grants"] = {state["app"]["sp"]: ["USE_SCHEMA", "SELECT", "MODIFY", "CREATE_TABLE"]}
            if runner:
                sec["grants"][runner["applicationId"]] = ["USE_SCHEMA", "SELECT"]
        print("Deployment complete!")
    elif cmd == ["bundle", "run"]:
        state["app"]["state"] = "RUNNING"
        print("App started successfully")
    elif cmd == ["jobs", "list"]:
        name = flag(argv, "--name")
        out([{"job_id": j["job_id"]} for j in state["jobs"].values() if j["name"] == name])
    elif cmd in (["jobs", "create"], ["jobs", "reset"]):
        body = json.loads(flag(argv, "--json"))
        settings = body.get("new_settings", body)
        run_as = settings.get("run_as", {}).get("service_principal_name", "")
        if run_as and run_as not in state["sp_user_roles"]:
            fail("User must have the servicePrincipal.user role on the service principal to set run_as")
        if cmd[1] == "reset":
            state["jobs"][str(body["job_id"])] = {**settings, "job_id": body["job_id"]}
            out({})
        else:
            job_id = 100 + len(state["jobs"])
            state["jobs"][str(job_id)] = {**settings, "job_id": job_id}
            out({"job_id": job_id})
    elif cmd == ["jobs", "delete"]:
        state["jobs"].pop(pos[2], None)
        out({})
    elif cmd == ["jobs", "get"]:
        out({"settings": state["jobs"][pos[2]]})
    elif cmd == ["jobs", "update-permissions"]:
        out({})
    elif cmd == ["workspace", "get-status"]:
        out({"object_type": "FILE"})
    else:
        fail(f"emulator: unknown command {argv}", 9)
    save(state)


# ----------------------------------------------------------------------------- checks for the tests


def access_report(state: dict[str, Any], agency: str, table: str = "applicants") -> dict[str, bool]:
    """What the agency landing job and the app can do now (the job's access check, and the app's reads)."""
    runner = sp_by_name(state, f"kilnworks-runner-{agency}")
    app = (state.get("app") or {}).get("sp", "")
    sp = runner["applicationId"] if runner else ""
    runs = "kilnworks.landing.kw_landing_runs"
    bronze = f"{agency}.bronze.{table}"

    def write_schema(schema: str) -> bool:
        return (
            can_use(state, sp, schema)
            and has(state, sp, "CREATE_TABLE", "schema", schema)
            and has(state, sp, "MODIFY", "schema", schema)
        )

    return {
        "read bronze": bool(sp) and can_use(state, sp, bronze) and has(state, sp, "SELECT", "table", bronze),
        "write silver": bool(sp) and write_schema(f"{agency}.silver"),
        "write quarantine": bool(sp) and write_schema(f"{agency}.quarantine"),
        "write runs table": bool(sp)
        and can_use(state, sp, runs)
        and has(state, sp, "MODIFY", "table", runs)
        and has(state, sp, "SELECT", "table", runs),
        "app reads runs table": bool(app) and can_use(state, app, runs) and has(state, app, "SELECT", "table", runs),
    }


if __name__ == "__main__":
    main(sys.argv[1:])

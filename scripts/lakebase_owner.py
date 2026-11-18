"""Kilnworks: keep the DQX Studio Lakebase objects owned by a group role, not by a person.

Made by Yougasundar Panneer Selvam on 18 Oct 2026. Part of Kilnworks (built on Databricks Labs DQX).

Why: when a Lakebase role is deleted, Lakebase gives all objects of that role to the project
owner (a person). The app then cannot change its own tables ("must be owner of table").

What this script does (one transaction, safe to run again):
1. Creates the group role ``kilnworks_studio_owner`` (no login), if it is not there.
2. Makes the deploying user and the app service principal members of the group role.
   A member of the owning role can do all owner actions (ALTER, DROP, GRANT).
3. Gives the group role CREATE on the database and USAGE, CREATE on the Studio schema.
4. Gives the group role each object in the Studio schema that the deploying user owns
   (the schema, tables, views, sequences, functions, types).
Objects that the app service principal owns stay as they are. That is correct.

This follows the Databricks procedure "Transfer Postgres object ownership" (group role as owner).

Usage (scripts/kilnworks-deploy.sh runs it):
  uv run --project dqx/app python scripts/lakebase_owner.py --profile P --endpoint E \
      --database D --schema S --app-role APP_SP_CLIENT_ID [--check]
Exit codes: 0 OK, 1 error, 3 check failed (--check only).
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from typing import Any

OWNER_ROLE = "kilnworks_studio_owner"

# Object kind -> SQL keyword for ALTER ... OWNER TO. Only these keywords go into SQL.
ALTER_KEYWORDS: dict[str, str] = {
    "schema": "SCHEMA",
    "table": "TABLE",
    "view": "VIEW",
    "materialized view": "MATERIALIZED VIEW",
    "foreign table": "FOREIGN TABLE",
    "sequence": "SEQUENCE",
    "function": "FUNCTION",
    "procedure": "PROCEDURE",
    "aggregate": "AGGREGATE",
    "type": "TYPE",
    "domain": "DOMAIN",
}
ROUTINE_KINDS = frozenset({"function", "procedure", "aggregate"})

# All objects in one schema, with their owner. Sequences that belong to a column move with
# their table, so they are not in the list. Array types and table row types are not in the list.
OBJECTS_SQL = """
SELECT 'schema' AS kind, n.nspname AS name, '' AS args, pg_get_userbyid(n.nspowner) AS owner
  FROM pg_namespace n WHERE n.nspname = %(schema)s
UNION ALL
SELECT CASE c.relkind WHEN 'r' THEN 'table' WHEN 'p' THEN 'table' WHEN 'v' THEN 'view'
                      WHEN 'm' THEN 'materialized view' WHEN 'f' THEN 'foreign table'
                      ELSE 'sequence' END,
       c.relname, '', pg_get_userbyid(c.relowner)
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = %(schema)s AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
   AND NOT (c.relkind = 'S' AND EXISTS (
         SELECT 1 FROM pg_depend d
          WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
            AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i')))
UNION ALL
SELECT CASE p.prokind WHEN 'p' THEN 'procedure' WHEN 'a' THEN 'aggregate' ELSE 'function' END,
       p.proname, pg_get_function_identity_arguments(p.oid), pg_get_userbyid(p.proowner)
  FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
 WHERE n.nspname = %(schema)s
UNION ALL
SELECT CASE t.typtype WHEN 'd' THEN 'domain' ELSE 'type' END,
       t.typname, '', pg_get_userbyid(t.typowner)
  FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
 WHERE n.nspname = %(schema)s
   AND (t.typtype IN ('e', 'd', 'r')
        OR (t.typtype = 'c' AND EXISTS (
              SELECT 1 FROM pg_class c WHERE c.oid = t.typrelid AND c.relkind = 'c')))
ORDER BY 1, 2
"""


@dataclass(frozen=True)
class PgObject:
    """One object in the Studio schema."""

    kind: str
    name: str
    args: str
    owner: str


def objects_to_move(objects: list[PgObject], current_user: str) -> list[PgObject]:
    """Objects that the deploying user owns. The schema is first, so the group can then own the rest."""
    mine = [o for o in objects if o.owner == current_user and o.kind in ALTER_KEYWORDS]
    return sorted(mine, key=lambda o: (o.kind != "schema", o.kind, o.name))


def wrong_owners(objects: list[PgObject], app_role: str) -> list[PgObject]:
    """Objects that neither the group role nor the app service principal owns."""
    return [o for o in objects if o.owner not in (OWNER_ROLE, app_role)]


def describe(obj: PgObject) -> str:
    """Short text for one object, for the output."""
    suffix = f"({obj.args})" if obj.kind in ROUTINE_KINDS else ""
    return f"{obj.kind} {obj.name}{suffix}"


def alter_owner_sql(obj: PgObject, schema: str) -> Any:
    """ALTER ... OWNER TO kilnworks_studio_owner, built with psycopg.sql (identifiers are quoted)."""
    from psycopg import sql

    keyword = sql.SQL(ALTER_KEYWORDS[obj.kind])
    target = sql.Identifier(OWNER_ROLE)
    if obj.kind == "schema":
        return sql.SQL("ALTER {} {} OWNER TO {}").format(keyword, sql.Identifier(obj.name), target)
    name = sql.Identifier(schema, obj.name)
    if obj.kind in ROUTINE_KINDS:
        # The argument list comes from pg_get_function_identity_arguments (server output, not user input).
        return sql.SQL("ALTER {} {}({}) OWNER TO {}").format(keyword, name, sql.SQL(obj.args), target)
    return sql.SQL("ALTER {} {} OWNER TO {}").format(keyword, name, target)


def connect(profile: str, endpoint: str, database: str) -> Any:
    """Connect to Lakebase as the deploying user (Databricks CLI profile, OAuth token)."""
    import psycopg
    from databricks.sdk import WorkspaceClient

    ws = WorkspaceClient(profile=profile)
    user = ws.current_user.me().user_name or ""
    status = ws.postgres.get_endpoint(name=endpoint).status
    host = status.hosts.host if status and status.hosts else None
    if not user or not host:
        raise RuntimeError(f"Lakebase endpoint {endpoint} has no host, or the user is not known.")
    token = ws.postgres.generate_database_credential(endpoint=endpoint).token
    return psycopg.connect(
        host=host, port=5432, dbname=database, user=user, password=token, sslmode="require", connect_timeout=60
    )


def read_objects(cur: Any, schema: str) -> list[PgObject]:
    cur.execute(OBJECTS_SQL, {"schema": schema})
    return [PgObject(*row) for row in cur.fetchall()]


def role_exists(cur: Any, role: str) -> bool:
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
    return cur.fetchone() is not None


def is_member(cur: Any, role: str) -> bool:
    """True when *role* has the owner powers of the group role (member with INHERIT)."""
    cur.execute("SELECT pg_has_role(%s, %s, 'USAGE')", (role, OWNER_ROLE))
    row = cur.fetchone()
    return bool(row and row[0])


def fix(conn: Any, schema: str, database: str, app_role: str) -> int:
    """Create the group role, add members, give it the user's objects. One transaction."""
    from psycopg import sql

    owner = sql.Identifier(OWNER_ROLE)
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT current_user")
        current_user = cur.fetchone()[0]
        if not role_exists(cur, app_role):
            print(f"  ERROR: the app role {app_role} is not in Lakebase. Deploy the Studio bundle first.")
            return 1
        if not role_exists(cur, OWNER_ROLE):
            cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(owner))
            print(f"  Made the group role {OWNER_ROLE}.")
        objects = read_objects(cur, schema)
        moved = objects_to_move(objects, current_user)
        # The deploying user joins the group only when it has objects to move. So a second deployer,
        # who owns nothing and has no admin right on the group role, does not fail here.
        for member in (app_role, *([current_user] if moved else [])):
            if not is_member(cur, member):
                cur.execute(sql.SQL("GRANT {} TO {} WITH INHERIT TRUE, SET TRUE").format(owner, sql.Identifier(member)))
                print(f"  {member} is now a member of {OWNER_ROLE}.")
        if not objects:
            print(f"  Schema {schema} is not there yet. The app makes it at first start.")
            return 0
        if any(o.kind == "schema" for o in moved):
            # PostgreSQL rule: the new owner of a schema must have CREATE on the database.
            cur.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(sql.Identifier(database), owner))
        elif moved:
            # The schema stays with its owner. The new owner of a table must have CREATE on the schema.
            cur.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(sql.Identifier(schema), owner))
        for obj in moved:
            cur.execute(alter_owner_sql(obj, schema))
            print(f"  {describe(obj)}: owner is now {OWNER_ROLE} (was {current_user}).")
        if not moved:
            print(f"  No object in schema {schema} belongs to {current_user}. Nothing to move.")
    return report(conn, schema, app_role)


def report(conn: Any, schema: str, app_role: str) -> int:
    """Check the result. 0 when the app can do all owner actions on all Studio objects."""
    with conn.cursor() as cur:
        if not role_exists(cur, OWNER_ROLE) or not is_member(cur, app_role):
            print(f"  FAIL: the app role {app_role} is not a member of {OWNER_ROLE}.")
            return 3
        objects = read_objects(cur, schema)
    bad = wrong_owners(objects, app_role)
    for obj in bad:
        print(f"  FAIL: {describe(obj)} belongs to {obj.owner}. Ask that user to run scripts/kilnworks-deploy.sh.")
    if bad:
        return 3
    print(f"  OK: the app owns or is a member of the owner of all {len(objects)} objects in schema {schema}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--app-role", required=True, help="Postgres role of the app (its client ID)")
    parser.add_argument("--check", action="store_true", help="Only check. Change nothing.")
    args = parser.parse_args(argv)
    try:
        with connect(args.profile, args.endpoint, args.database) as conn:
            if args.check:
                return report(conn, args.schema, args.app_role)
            return fix(conn, args.schema, args.database, args.app_role)
    except Exception as exc:  # report every failure as one clear line; kilnworks-deploy.sh stops on exit 1
        print(f"  ERROR: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

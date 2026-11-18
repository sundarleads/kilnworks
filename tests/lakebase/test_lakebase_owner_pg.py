"""Test scripts/lakebase_owner.py on a real PostgreSQL server (16 or later).

Made by Yougasundar Panneer Selvam on 18 Oct 2026. Part of Kilnworks (built on Databricks Labs DQX).

The test does the same steps as the Lakebase failure:
1. The app role makes the Studio schema and objects.
2. The app role is deleted. Its objects go to the project owner (a person). The role is made again.
3. The app cannot change its tables ("must be owner").
4. The deploy step (lakebase_owner.fix) runs as the project owner.
5. The app can now do all owner actions: ALTER, CREATE, DROP SCHEMA ... CASCADE.

Run: KILNWORKS_PG_TEST_DSN="host=/tmp/kwpg port=5433 dbname=postgres user=postgres" \
     uv run --no-project --with pytest --with "psycopg[binary]" python -m pytest -q tests/lakebase
The server must use "trust" login for local connections (a test server only). The test makes
and then deletes the database kw_owner_test and the roles below.
"""

import importlib.util
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

DSN = os.environ.get("KILNWORKS_PG_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="set KILNWORKS_PG_TEST_DSN to run the PostgreSQL test")
psycopg = pytest.importorskip("psycopg")

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "lakebase_owner.py"
_SPEC = importlib.util.spec_from_file_location("lakebase_owner", _PATH)
assert _SPEC and _SPEC.loader
lo = importlib.util.module_from_spec(_SPEC)
sys.modules["lakebase_owner"] = lo  # dataclasses need the module in sys.modules
_SPEC.loader.exec_module(lo)

DB = "kw_owner_test"
OWNER = "owner@example.com"  # project owner: CREATEROLE, not a superuser (as in Lakebase)
APP = "11111111-2222-3333-4444-555555555555"  # app service principal role
ROLES = (lo.OWNER_ROLE, APP, OWNER)


def connect(user: str, db: str = DB) -> "psycopg.Connection":
    return psycopg.connect(DSN, user=user, dbname=db, autocommit=True)


def drop_all(admin: "psycopg.Connection") -> None:
    admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
    for role in ROLES:
        admin.execute(f'DROP ROLE IF EXISTS "{role}"')


def make_app_objects() -> None:
    with connect(APP) as app:
        app.execute("CREATE SCHEMA studio")
        app.execute("CREATE TABLE studio.dq_rules (id SERIAL PRIMARY KEY, name TEXT)")
        app.execute("CREATE TABLE studio.dq_runs (id BIGINT GENERATED ALWAYS AS IDENTITY, status TEXT)")
        app.execute("CREATE VIEW studio.dq_rules_core AS SELECT id, name FROM studio.dq_rules")
        app.execute("CREATE SEQUENCE studio.free_seq")
        app.execute("CREATE TYPE studio.run_state AS ENUM ('ok', 'failed')")
        app.execute("CREATE FUNCTION studio.add_one(a integer) RETURNS integer LANGUAGE sql AS 'SELECT a + 1'")


def delete_and_make_app_role(admin: "psycopg.Connection") -> None:
    """What Lakebase does when the bundle recreates the role."""
    with connect("postgres") as db_admin:
        db_admin.execute(f'REASSIGN OWNED BY "{APP}" TO "{OWNER}"')
        db_admin.execute(f'DROP OWNED BY "{APP}"')
    admin.execute(f'DROP ROLE "{APP}"')
    admin.execute(f'CREATE ROLE "{APP}" LOGIN CREATEROLE')
    admin.execute(f'GRANT CREATE, CONNECT ON DATABASE {DB} TO "{APP}"')


def owners() -> dict[str, str]:
    with connect(OWNER) as conn, conn.cursor() as cur:
        return {f"{o.kind} {o.name}": o.owner for o in lo.read_objects(cur, "studio")}


@pytest.fixture
def server() -> Iterator["psycopg.Connection"]:
    with psycopg.connect(DSN, autocommit=True) as admin:
        version = admin.execute("SHOW server_version_num").fetchone()[0]
        if int(version) < 160000:
            pytest.skip("PostgreSQL 16 or later is needed (Lakebase uses 16 or 17)")
        drop_all(admin)
        admin.execute(f'CREATE ROLE "{OWNER}" LOGIN CREATEROLE')
        admin.execute(f'CREATE ROLE "{APP}" LOGIN CREATEROLE')
        admin.execute(f'CREATE DATABASE {DB} OWNER "{OWNER}"')
        admin.execute(f'GRANT CREATE, CONNECT ON DATABASE {DB} TO "{APP}"')
        yield admin
        drop_all(admin)


def test_role_recreation_then_fix_gives_the_app_its_owner_powers_back(server: "psycopg.Connection") -> None:
    make_app_objects()
    delete_and_make_app_role(server)
    assert set(owners().values()) == {OWNER}

    # Lakebase says "must be owner" (the app role has data access there). This server says "permission denied".
    with connect(APP) as app, pytest.raises(psycopg.errors.InsufficientPrivilege, match=r"must be owner|permission"):
        app.execute("ALTER TABLE studio.dq_rules ADD COLUMN IF NOT EXISTS note TEXT")

    with connect(OWNER) as conn:
        assert lo.fix(conn, "studio", DB, APP) == 0
    assert set(owners().values()) == {lo.OWNER_ROLE}

    with connect(APP) as app:
        app.execute("ALTER TABLE studio.dq_rules ADD COLUMN IF NOT EXISTS note TEXT")
        app.execute("ALTER TABLE studio.dq_runs ADD CONSTRAINT chk_status CHECK (status <> '')")
        app.execute("INSERT INTO studio.dq_rules (name) VALUES ('r1')")
        app.execute("INSERT INTO studio.dq_runs (status) VALUES ('ok')")
        app.execute("CREATE OR REPLACE VIEW studio.dq_rules_core AS SELECT id, name, note FROM studio.dq_rules")
        app.execute("SELECT nextval('studio.free_seq'), studio.add_one(1)")
        app.execute("CREATE TABLE studio.kw_landing_settings (source_table TEXT PRIMARY KEY)")
        app.execute("GRANT SELECT ON studio.dq_rules TO PUBLIC")
        # The admin "Reset database" action drops the schema and makes it again.
        app.execute("DROP SCHEMA studio CASCADE")
        app.execute("CREATE SCHEMA studio")


def test_fix_runs_again_with_no_change(server: "psycopg.Connection", capsys: pytest.CaptureFixture[str]) -> None:
    make_app_objects()
    delete_and_make_app_role(server)
    with connect(OWNER) as conn:
        assert lo.fix(conn, "studio", DB, APP) == 0
        capsys.readouterr()
        assert lo.fix(conn, "studio", DB, APP) == 0
    out = capsys.readouterr().out
    assert "Nothing to move" in out
    assert "is now a member" not in out


def test_app_objects_stay_with_the_app(server: "psycopg.Connection") -> None:
    make_app_objects()
    with connect(OWNER) as conn:
        assert lo.fix(conn, "studio", DB, APP) == 0
    assert set(owners().values()) == {APP}


def test_fix_before_the_app_makes_its_schema(server: "psycopg.Connection") -> None:
    with connect(OWNER) as conn:
        assert lo.fix(conn, "studio", DB, APP) == 0
        with conn.cursor() as cur:
            assert lo.is_member(cur, APP)


def test_report_fails_when_another_person_owns_an_object(server: "psycopg.Connection") -> None:
    make_app_objects()
    server.execute('CREATE ROLE "someone@example.com" LOGIN')
    try:
        with connect("postgres") as db_admin:
            db_admin.execute('GRANT CREATE ON SCHEMA studio TO "someone@example.com"')
            db_admin.execute("CREATE TABLE studio.stray (id int)")
            db_admin.execute('ALTER TABLE studio.stray OWNER TO "someone@example.com"')
        with connect(OWNER) as conn:
            assert lo.fix(conn, "studio", DB, APP) == 3
    finally:
        with connect("postgres") as db_admin:
            db_admin.execute("DROP TABLE IF EXISTS studio.stray")
            db_admin.execute('REVOKE ALL ON SCHEMA studio FROM "someone@example.com"')
        server.execute('DROP ROLE "someone@example.com"')


def test_fix_stops_when_the_app_role_is_missing(server: "psycopg.Connection") -> None:
    with connect(OWNER) as conn:
        assert lo.fix(conn, "studio", DB, "no-such-role") == 1


def test_second_deployer_who_owns_nothing_passes(server: "psycopg.Connection") -> None:
    """A second admin deploys later. That user owns no Studio object and has no admin right on the group."""
    make_app_objects()
    delete_and_make_app_role(server)
    with connect(OWNER) as conn:
        assert lo.fix(conn, "studio", DB, APP) == 0
    other = "second.admin@example.com"
    server.execute(f'CREATE ROLE "{other}" LOGIN')
    server.execute(f'GRANT CONNECT ON DATABASE {DB} TO "{other}"')
    try:
        with connect(other) as conn:
            assert lo.fix(conn, "studio", DB, APP) == 0
            with conn.cursor() as cur:
                assert not lo.is_member(cur, other)
    finally:
        with connect("postgres") as db_admin:
            db_admin.execute(f'DROP OWNED BY "{other}"')
        server.execute(f'DROP ROLE "{other}"')

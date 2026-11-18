"""Unit tests for scripts/lakebase_owner.py (no database needed).

Made by Yougasundar Panneer Selvam on 18 Oct 2026. Part of Kilnworks (built on Databricks Labs DQX).
"""

import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "lakebase_owner.py"
_SPEC = importlib.util.spec_from_file_location("lakebase_owner", _PATH)
assert _SPEC and _SPEC.loader
lo = importlib.util.module_from_spec(_SPEC)
sys.modules["lakebase_owner"] = lo  # dataclasses need the module in sys.modules
_SPEC.loader.exec_module(lo)

USER = "owner@example.com"
APP = "11111111-2222-3333-4444-555555555555"


def obj(kind: str, name: str, owner: str, args: str = "") -> object:
    return lo.PgObject(kind, name, args, owner)


def test_objects_to_move_only_takes_the_users_objects_schema_first() -> None:
    objects = [
        obj("table", "dq_rules", USER),
        obj("table", "kw_landing_settings", APP),
        obj("view", "dq_rules_core", USER),
        obj("schema", "studio", USER),
        obj("table", "other", lo.OWNER_ROLE),
    ]
    moved = lo.objects_to_move(objects, USER)
    assert [(o.kind, o.name) for o in moved] == [("schema", "studio"), ("table", "dq_rules"), ("view", "dq_rules_core")]


def test_objects_to_move_skips_unknown_kinds() -> None:
    assert lo.objects_to_move([obj("index", "ix", USER)], USER) == []


def test_objects_to_move_is_empty_when_nothing_belongs_to_the_user() -> None:
    assert lo.objects_to_move([obj("table", "t", APP), obj("schema", "studio", lo.OWNER_ROLE)], USER) == []


def test_wrong_owners_accepts_the_group_role_and_the_app() -> None:
    objects = [obj("table", "a", lo.OWNER_ROLE), obj("table", "b", APP), obj("table", "c", USER)]
    assert [o.name for o in lo.wrong_owners(objects, APP)] == ["c"]


def test_describe_shows_routine_arguments() -> None:
    assert lo.describe(obj("function", "f", USER, "a integer, b text")) == "function f(a integer, b text)"
    assert lo.describe(obj("table", "t", USER)) == "table t"


def test_every_alter_keyword_is_a_fixed_sql_keyword() -> None:
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ ")
    for keyword in lo.ALTER_KEYWORDS.values():
        assert set(keyword) <= allowed


psycopg = pytest.importorskip("psycopg")


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (obj("schema", "studio", USER), 'ALTER SCHEMA "studio" OWNER TO "kilnworks_studio_owner"'),
        (obj("table", "dq_rules", USER), 'ALTER TABLE "studio"."dq_rules" OWNER TO "kilnworks_studio_owner"'),
        (
            obj("materialized view", "mv", USER),
            'ALTER MATERIALIZED VIEW "studio"."mv" OWNER TO "kilnworks_studio_owner"',
        ),
        (
            obj("function", "f", USER, "a integer"),
            'ALTER FUNCTION "studio"."f"(a integer) OWNER TO "kilnworks_studio_owner"',
        ),
        (obj("domain", "d", USER), 'ALTER DOMAIN "studio"."d" OWNER TO "kilnworks_studio_owner"'),
    ],
)
def test_alter_owner_sql(item: object, expected: str) -> None:
    assert lo.alter_owner_sql(item, "studio").as_string(None) == expected


def test_alter_owner_sql_quotes_strange_names() -> None:
    text = lo.alter_owner_sql(obj("table", 'x"; DROP TABLE y; --', USER), "studio").as_string(None)
    assert text == 'ALTER TABLE "studio"."x""; DROP TABLE y; --" OWNER TO "kilnworks_studio_owner"'

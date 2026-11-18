"""Unit tests for the Kilnworks landing pipeline helpers (pipeline/src/landing_core.py)."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pipeline" / "src"))

from landing_core import (
    ACCESS_CHECK_MARKER,
    STATUS_SKIPPED,
    check_message,
    parse_config,
    parse_request,
    run_record,
    to_check,
)

ROW = {
    "source_table": "community_grants.bronze.applicants",
    "silver_table": "community_grants.silver.applicants",
    "quarantine_table": "community_grants.quarantine.applicants",
    "load_mode": "incremental",
    "watermark_column": "ingested_at",
}


def test_parse_config_incremental():
    cfg = parse_config(ROW)
    assert cfg.incremental
    assert cfg.watermark_column == "ingested_at"


def test_parse_config_full_drops_column():
    cfg = parse_config({**ROW, "load_mode": "full"})
    assert not cfg.incremental
    assert cfg.watermark_column is None


@pytest.mark.parametrize(
    "change",
    [
        {"silver_table": "bad name"},
        {"quarantine_table": "a.b"},
        {"silver_table": "community_grants.bronze.applicants"},
        {"silver_table": "x.y.z", "quarantine_table": "x.y.z"},
        {"load_mode": "stream"},
        {"watermark_column": None},
        {"watermark_column": "a; DROP TABLE x"},
        {"source_table": "a.b.c`; --"},
    ],
)
def test_parse_config_rejects(change):
    with pytest.raises(ValueError):
        parse_config({**ROW, **change})


def test_to_check_from_json_text():
    check = to_check(
        "nric_not_null", "error", '{"function": "is_not_null", "arguments": {"column": "nric"}}', None, None
    )
    assert check == {
        "name": "nric_not_null",
        "criticality": "error",
        "check": {"function": "is_not_null", "arguments": {"column": "nric"}},
    }


def test_to_check_keeps_filter_and_metadata():
    check = to_check("r", "warn", {"function": "f"}, "amount > 0", '{"owner": "team"}')
    assert check["filter"] == "amount > 0"
    assert check["user_metadata"] == {"owner": "team"}


def test_run_record_defaults():
    rec = run_record(run_id="1", cfg=parse_config(ROW), status=STATUS_SKIPPED, message="No approved rules")
    assert rec["rows_read"] == 0 and rec["status"] == "Skipped" and rec["watermark_column"] == "ingested_at"


# --------------------------------------------------------------------------- job parameters (agency job)


CONFIG = {
    "silver_table": "community_grants.silver.applicants",
    "quarantine_table": "community_grants.quarantine.applicants",
    "load_mode": "incremental",
    "watermark_column": "ingested_at",
}
CHECKS = [{"name": "nric_not_null", "criticality": "error", "check": {"function": "is_not_null"}}]


def test_parse_request_reads_parameters():
    cfg, checks = parse_request(ROW["source_table"], json.dumps(CONFIG), json.dumps(CHECKS))
    assert cfg.source_table == ROW["source_table"]
    assert cfg.incremental
    assert checks == CHECKS


@pytest.mark.parametrize(
    ("only_table", "config_json", "checks_json"),
    [
        ("", json.dumps(CONFIG), "[]"),
        (ROW["source_table"], "{not json", "[]"),
        (ROW["source_table"], "[]", "[]"),
        (ROW["source_table"], json.dumps({**CONFIG, "silver_table": "x"}), "[]"),
        ("a.b.c`; drop", json.dumps(CONFIG), "[]"),
    ],
)
def test_parse_request_rejects(only_table, config_json, checks_json):
    with pytest.raises(ValueError):
        parse_request(only_table, config_json, checks_json)


def test_check_message_round_trip():
    results = [{"name": "Read a.b.c", "ok": False, "detail": "PERMISSION_DENIED"}]
    text = check_message(results)
    assert text.startswith(ACCESS_CHECK_MARKER + " ")
    assert json.loads(text[len(ACCESS_CHECK_MARKER) + 1 :]) == results

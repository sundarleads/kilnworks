"""Unit tests for the Kilnworks landing module (backend/kilnworks/landing.py).

Kilnworks (Yougasundar Panneer Selvam, 18 Oct 2026). Built on Databricks Labs DQX.
Spec: kilnworks/spec/01_kilnworks_v1.md, sections 6 to 8.
"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from databricks_labs_dqx_app.backend.kilnworks import landing as L

SRC = "community_grants.bronze.applicants"
SILVER = "community_grants.silver.applicants"
QUAR = "community_grants.quarantine.applicants"
NOW = datetime(2026, 10, 18, 7, 30, tzinfo=timezone.utc)  # 15:30 in Singapore


def _cfg(**overrides: Any) -> L.LandingConfigIn:
    base: dict[str, Any] = {"enabled": True, "silver_table": SILVER, "quarantine_table": QUAR}
    base.update(overrides)
    return L.LandingConfigIn(**base)


def _saved(ready: bool = True, **overrides: Any) -> L.LandingConfigOut:
    values: dict[str, Any] = {
        "source_table": SRC,
        "enabled": True,
        "silver_table": SILVER,
        "quarantine_table": QUAR,
        "saved": True,
        "check_status": L.CHECK_PASSED if ready else L.CHECK_FAILED,
        "check_items": [L.AccessCheckItem(name="Read", ok=ready)],
    }
    values.update(overrides)
    cfg = L.LandingConfigOut(**values)
    cfg.ready = L.is_ready(cfg)
    return cfg


# --------------------------------------------------------------------------- names and settings


def test_agency_names_come_from_the_catalog():
    assert L.agency_job_name(SRC) == "kilnworks-landing-community_grants"
    assert L.agency_runner_name(SRC) == "kilnworks-runner-community_grants"


def test_default_config_uses_silver_and_quarantine_schemas():
    cfg = L.default_config(SRC)
    assert cfg.silver_table == SILVER and cfg.quarantine_table == QUAR
    assert cfg.load_mode == "full"
    assert not cfg.enabled and not cfg.saved and not cfg.ready
    assert cfg.agency_job == "kilnworks-landing-community_grants"


@pytest.mark.parametrize("value", ["a.b", "a.b.c.d", "a.b.c; DROP TABLE x", "a.`b`.c", "", "a..c"])
def test_validate_source_rejects_bad_names(value):
    with pytest.raises(HTTPException) as e:
        L.validate_source(value)
    assert e.value.status_code == 400


def test_validate_config_cleans_values():
    cfg = L.validate_config(
        SRC,
        _cfg(
            silver_table=f" {SILVER} ",
            load_mode="incremental",
            watermark_column="ingested_at",
            alert_emails=["team@example.com", "TEAM@example.com", " ", "owner@example.com"],
        ),
    )
    assert cfg.silver_table == SILVER
    assert cfg.watermark_column == "ingested_at"
    assert cfg.alert_emails == ["team@example.com", "owner@example.com"]


def test_validate_config_full_mode_drops_column():
    assert L.validate_config(SRC, _cfg(load_mode="full", watermark_column="ingested_at")).watermark_column is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"silver_table": "silver"}, "Silver table must be"),
        ({"quarantine_table": "x.y"}, "Quarantine table must be"),
        ({"quarantine_table": SILVER}, "must be different"),
        ({"silver_table": SRC}, "must not be the source table"),
        ({"silver_table": "other_agency.silver.applicants"}, "agency catalog community_grants"),
        ({"load_mode": "incremental", "watermark_column": None}, "valid column"),
        ({"load_mode": "incremental", "watermark_column": "a b"}, "valid column"),
        ({"alert_emails": ["x'@example.com"]}, "not valid"),
        ({"alert_emails": ["not-an-email"]}, "not valid"),
    ],
)
def test_validate_config_rejects(overrides, message):
    with pytest.raises(HTTPException) as e:
        L.validate_config(SRC, _cfg(**overrides))
    assert e.value.status_code == 400
    assert message in str(e.value.detail)


def test_check_key_changes_with_table_names():
    assert L.check_key(SRC, SILVER, QUAR) == L.check_key(SRC.upper(), SILVER, QUAR)
    assert L.check_key(SRC, SILVER, QUAR) != L.check_key(SRC, SILVER, "community_grants.quarantine.other")


# --------------------------------------------------------------------------- readiness


def test_is_ready_needs_enabled_saved_and_all_items_ok():
    assert _saved(ready=True).ready
    assert not _saved(ready=False).ready
    assert not _saved(ready=True, enabled=False).ready
    cfg = _saved(ready=True)
    cfg.check_items = [L.AccessCheckItem(name="a", ok=True), L.AccessCheckItem(name="b", ok=False)]
    assert not L.is_ready(cfg)
    cfg.check_items = []
    assert not L.is_ready(cfg)


def _row(check_key: str | None, status: str | None, items: list[dict] | None) -> tuple:
    return (
        SRC, True, SILVER, QUAR, "full", None, "a@example.com", "al-1", "u@example.com", NOW,
        check_key, status, json.dumps(items) if items is not None else None, NOW,
    )  # fmt: skip


def test_row_to_config_keeps_check_for_same_tables():
    items = [{"name": "Read", "ok": True, "detail": ""}]
    cfg = L._row_to_config(_row(L.check_key(SRC, SILVER, QUAR), L.CHECK_PASSED, items))  # noqa: SLF001
    assert cfg.ready and cfg.check_status == L.CHECK_PASSED and cfg.alert_emails == ["a@example.com"]


def test_row_to_config_drops_check_of_other_tables():
    items = [{"name": "Read", "ok": True, "detail": ""}]
    cfg = L._row_to_config(_row("old|key|x", L.CHECK_PASSED, items))  # noqa: SLF001
    assert cfg.check_status is None and cfg.check_items == [] and not cfg.ready


def test_parse_check_error_reads_items():
    items = [{"name": "Read x", "ok": True, "detail": ""}, {"name": "Write y", "ok": False, "detail": "denied"}]
    text = "RuntimeError: " + L.ACCESS_CHECK_MARKER + " " + json.dumps(items) + "\nTraceback ..."
    parsed = L.parse_check_error(text)
    assert [(i.name, i.ok, i.detail) for i in parsed] == [("Read x", True, ""), ("Write y", False, "denied")]


def test_parse_check_error_without_marker():
    parsed = L.parse_check_error("ModuleNotFoundError: no module named dqx")
    assert len(parsed) == 1 and not parsed[0].ok and "ModuleNotFoundError" in parsed[0].detail


# --------------------------------------------------------------------------- job parameters and agency jobs


def test_job_parameters_carry_settings_and_checks():
    checks = [{"name": "nric_not_null", "criticality": "error", "check": {"function": "is_not_null"}}]
    params = L.job_parameters("land", _cfg(load_mode="incremental", watermark_column="ingested_at"), SRC, checks)
    assert params["mode"] == "land" and params["only_table"] == SRC
    assert json.loads(params["config_json"]) == {
        "silver_table": SILVER,
        "quarantine_table": QUAR,
        "load_mode": "incremental",
        "watermark_column": "ingested_at",
    }
    assert json.loads(params["checks_json"]) == checks


def test_job_parameters_refuse_too_many_rules():
    checks = [{"name": f"rule_{i}", "check": {"function": "x" * 200}} for i in range(60)]
    with pytest.raises(ValueError, match="too large"):
        L.job_parameters("land", _cfg(), SRC, checks)


class _FakeJobs:
    def __init__(self, jobs: list[Any]) -> None:
        self._jobs = jobs
        self.started: list[dict[str, Any]] = []

    def list(self, name):
        return [j for j in self._jobs if j.settings.name == name]

    def run_now(self, job_id, job_parameters):
        self.started.append({"job_id": job_id, **job_parameters})
        return SimpleNamespace(run_id=99)


def _job(job_id: int, name: str) -> Any:
    return SimpleNamespace(job_id=job_id, settings=SimpleNamespace(name=name))


def test_start_agency_job_uses_the_agency_job():
    jobs = _FakeJobs([_job(7, "kilnworks-landing-community_grants"), _job(8, "kilnworks-landing-other")])
    ws: Any = SimpleNamespace(jobs=jobs)
    assert L.start_agency_job(ws, SRC, {"mode": "check", "only_table": SRC}) == (7, 99)
    assert jobs.started == [{"job_id": 7, "mode": "check", "only_table": SRC}]


def test_start_agency_job_without_job_names_the_onboard_script():
    ws: Any = SimpleNamespace(jobs=_FakeJobs([]))
    with pytest.raises(LookupError, match="kilnworks-onboard-agency.sh community_grants"):
        L.start_agency_job(ws, SRC, {})


# --------------------------------------------------------------------------- user access check (signed-in user)


class _UserSql:
    """Fake SQL executor: each statement that contains a key fails with that error text."""

    def __init__(self, failures: dict[str, str]) -> None:
        self.failures = failures
        self.statements: list[str] = []

    def query(self, sql):
        self.statements.append(sql)
        for key, error in self.failures.items():
            if key in sql:
                raise RuntimeError(error)
        return []


def test_user_access_ok():
    sql = _UserSql({})
    assert L.check_user_access(sql, SRC, [SILVER, QUAR]) == []  # type: ignore[arg-type]
    assert sql.statements[0] == "SELECT * FROM `community_grants`.`bronze`.`applicants` LIMIT 0"
    assert all(s.startswith(("SELECT", "EXPLAIN")) for s in sql.statements)  # no data changes


def test_user_cannot_read_source():
    sql = _UserSql({"FROM `community_grants`.`bronze`": "PERMISSION_DENIED: no SELECT"})
    assert L.check_user_access(sql, SRC, [SILVER]) == [f"You cannot read {SRC}."]  # type: ignore[arg-type]


def test_user_cannot_write_silver():
    sql = _UserSql({"INSERT INTO `community_grants`.`silver`": "[INSUFFICIENT_PERMISSIONS] no MODIFY"})
    problems = L.check_user_access(sql, SRC, [SILVER, QUAR])  # type: ignore[arg-type]
    assert problems == [f"You cannot write to {SILVER} (MODIFY is necessary)."]


def test_user_must_be_able_to_create_missing_table():
    sql = _UserSql(
        {
            "INSERT INTO `community_grants`.`quarantine`": "[TABLE_OR_VIEW_NOT_FOUND] missing",
            "CREATE TABLE `community_grants`.`quarantine`": "PERMISSION_DENIED: no CREATE TABLE",
        }
    )
    problems = L.check_user_access(sql, SRC, [SILVER, QUAR])  # type: ignore[arg-type]
    assert problems == [f"You cannot create {QUAR} (USE SCHEMA and CREATE TABLE are necessary)."]


def test_require_user_access_gives_403():
    sql = _UserSql({"FROM `community_grants`.`bronze`": "PERMISSION_DENIED"})
    with pytest.raises(HTTPException) as e:
        L.require_user_access(sql, SRC, _cfg())  # type: ignore[arg-type]
    assert e.value.status_code == 403


def test_ready_or_409():
    L._ready_or_409(_saved(ready=True))  # noqa: SLF001
    with pytest.raises(HTTPException) as e:
        L._ready_or_409(_saved(ready=False))  # noqa: SLF001
    assert e.value.status_code == 409 and "kilnworks-runner-community_grants" in str(e.value.detail)


# --------------------------------------------------------------------------- alerts


def test_alert_query_reads_last_run_of_table():
    sql = L.alert_query("kilnworks.landing.kw_landing_runs", SRC)
    assert f"source_table = '{SRC}'" in sql
    assert "ORDER BY end_time DESC LIMIT 1" in sql
    assert "status <> 'Skipped'" in sql


def test_build_alert_shape():
    body = L.build_alert("kilnworks.landing.kw_landing_runs", SRC, ["team@example.com"], "wh-1").as_dict()
    assert body["display_name"] == f"Kilnworks landing: {SRC}"
    assert body["evaluation"]["comparison_operator"] == "GREATER_THAN"
    assert body["evaluation"]["notification"]["subscriptions"] == [{"user_email": "team@example.com"}]
    assert body["evaluation"]["notification"]["retrigger_seconds"] == 1  # one email for each bad run
    assert body["schedule"]["pause_status"] == "PAUSED"  # no late emails from the alert schedule


class _FakeAlerts:
    def __init__(self, fail_update: bool = False) -> None:
        self.calls: list[tuple[str, Any]] = []
        self._fail_update = fail_update

    def create_alert(self, alert):
        self.calls.append(("create", alert))
        return SimpleNamespace(id="new-alert")

    def update_alert(self, alert_id, alert, update_mask):
        self.calls.append(("update", alert_id))
        if self._fail_update:
            raise RuntimeError("gone")
        return alert

    def trash_alert(self, alert_id):
        self.calls.append(("trash", alert_id))


def test_sync_alert_creates_updates_and_removes():
    alerts = _FakeAlerts()
    ws: Any = SimpleNamespace(alerts_v2=alerts)
    cfg = _cfg(alert_emails=["team@example.com"])
    assert L.sync_alert(ws, "r.t.runs", SRC, cfg, None, "wh")[0] == "new-alert"
    assert L.sync_alert(ws, "r.t.runs", SRC, cfg, "a1", "wh")[0] == "a1"
    assert L.sync_alert(ws, "r.t.runs", SRC, _cfg(alert_emails=[]), "a1", "wh")[0] is None
    assert [c[0] for c in alerts.calls] == ["create", "update", "trash"]


def test_sync_alert_makes_new_alert_when_update_fails():
    ws: Any = SimpleNamespace(alerts_v2=_FakeAlerts(fail_update=True))
    assert L.sync_alert(ws, "r.t.runs", SRC, _cfg(alert_emails=["t@example.com"]), "old", "wh")[0] == "new-alert"


# --------------------------------------------------------------------------- schedules


def test_validate_schedule_uses_settings_time_zone():
    cron, tz, next_run = L.validate_schedule(L.LandingScheduleIn(cron="0  6 * * *"), "Asia/Singapore", NOW)
    assert (cron, tz) == ("0 6 * * *", "Asia/Singapore")
    assert next_run == datetime(2026, 10, 18, 22, 0, tzinfo=timezone.utc)  # 06:00 SGT on 19 Oct


def test_validate_schedule_own_time_zone_wins():
    _, tz, next_run = L.validate_schedule(L.LandingScheduleIn(cron="0 6 * * *", timezone="UTC"), "Asia/Singapore", NOW)
    assert tz == "UTC" and next_run == datetime(2026, 10, 19, 6, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("cron", "tz", "message"),
    [
        ("0 6 * * *", "Mars/Olympus", "Unknown time zone"),
        ("0 25 * * *", "UTC", "not valid"),
        ("every day", "UTC", "not valid"),
    ],
)
def test_validate_schedule_rejects(cron, tz, message):
    with pytest.raises(HTTPException) as e:
        L.validate_schedule(L.LandingScheduleIn(cron=cron.ljust(9), timezone=tz), "UTC", NOW)
    assert e.value.status_code == 400 and message in str(e.value.detail)


# --------------------------------------------------------------------------- scheduler tick


class _FakeStore:
    def __init__(
        self,
        rows: list[tuple[str, str, str | None, datetime | None]] | None = None,
        unchecked: list[tuple[str, str, str | None]] | None = None,
        checks: list[tuple[str, str, str, str, str]] | None = None,
        configs: dict[str, L.LandingConfigOut] | None = None,
    ) -> None:
        self.rows = rows or []
        self.unchecked = unchecked or []
        self.checks = checks or []
        self.configs = configs or {}
        self.next_runs: dict[str, datetime] = {}
        self.fired: dict[str, tuple[str | None, str]] = {}
        self.checked: dict[str, tuple[str, str]] = {}
        self.check_results: dict[str, tuple[str, list[L.AccessCheckItem]]] = {}

    def active_schedules(self):
        return self.rows

    def unchecked_runs(self):
        return self.unchecked

    def running_checks(self):
        return self.checks

    def get(self, source):
        return self.configs.get(source)

    def approved_checks(self, source):
        return [{"name": "r1", "criticality": "error", "check": {"function": "is_not_null"}}]

    def set_next_run(self, source, next_run):
        self.next_runs[source] = next_run

    def mark_fired(self, source, now, next_run, job_run_id, status):
        self.next_runs[source] = next_run
        self.fired[source] = (job_run_id, status)

    def mark_checked(self, source, job_run_id, status):
        self.checked[source] = (job_run_id, status)

    def set_check_result(self, source, key, status, items, now):
        self.check_results[source] = (status, items)


def _ready_for(source: str) -> L.LandingConfigOut:
    cfg = _saved(ready=True)
    cfg.source_table = source
    return cfg


def test_tick_starts_only_due_and_ready_schedules(monkeypatch):
    started: list[tuple[str, dict]] = []

    def fake_start(_ws, source, params):
        if source == "c.s.broken":
            raise RuntimeError("no permission")
        started.append((source, params))
        return 1, 42

    monkeypatch.setattr(L, "start_agency_job", fake_start)
    sgt = "Asia/Singapore"
    store = _FakeStore(
        rows=[
            ("c.s.due", "0 15 * * *", sgt, NOW - timedelta(minutes=1)),
            ("c.s.later", "0 15 * * *", sgt, NOW + timedelta(hours=1)),
            ("c.s.new", "0 15 * * *", sgt, None),
            ("c.s.broken", "0 15 * * *", sgt, NOW - timedelta(days=2)),
            ("c.s.notready", "0 15 * * *", sgt, NOW - timedelta(minutes=1)),
            ("c.s.badcron", "bad", "UTC", NOW - timedelta(minutes=1)),
        ],
        configs={
            "c.s.due": _ready_for("c.s.due"),
            "c.s.broken": _ready_for("c.s.broken"),
            "c.s.notready": _saved(ready=False),
        },
    )
    assert L.tick_landing_schedules(SimpleNamespace(), NOW, store) == 6  # type: ignore[arg-type]
    assert [s for s, _p in started] == ["c.s.due"]
    assert json.loads(started[0][1]["checks_json"])[0]["name"] == "r1"  # rules go to the job
    assert store.fired["c.s.due"] == ("42", "Started")
    assert store.fired["c.s.broken"][1].startswith("Not started: no permission")
    assert store.fired["c.s.notready"] == (None, "Not started: the access check has not passed")
    tomorrow = datetime(2026, 10, 19, 7, 0, tzinfo=timezone.utc)  # 15:00 SGT
    assert store.next_runs["c.s.due"] == tomorrow and store.next_runs["c.s.new"] == tomorrow
    assert "c.s.later" not in store.next_runs
    assert "c.s.badcron" not in store.fired


class _RunJobs:
    """Fake jobs API: get_run gives a fixed state for each run ID; submit records alert tasks."""

    def __init__(self, states: dict[int, tuple[str, str | None]], errors: dict[int, str] | None = None) -> None:
        self._states = states
        self._errors = errors or {}
        self.submitted: list[Any] = []

    def get_run(self, run_id):
        if run_id not in self._states:
            raise RuntimeError("run not found")
        life_cycle, result = self._states[run_id]
        state = SimpleNamespace(
            life_cycle_state=SimpleNamespace(value=life_cycle),
            result_state=SimpleNamespace(value=result) if result else None,
        )
        return SimpleNamespace(state=state, tasks=[SimpleNamespace(run_id=run_id * 10)])

    def get_run_output(self, task_run_id):
        return SimpleNamespace(error=self._errors.get(task_run_id // 10, ""), error_trace=None)

    def submit(self, run_name, tasks):
        self.submitted.append((run_name, tasks))
        return SimpleNamespace(run_id=500 + len(self.submitted))


def test_finish_access_checks_records_pass_and_fail(monkeypatch):
    monkeypatch.setattr(L, "runs_table_name_or_default", lambda: "kilnworks.landing.kw_landing_runs")
    failed = [{"name": f"Write silver table {SILVER}", "ok": False, "detail": "PERMISSION_DENIED"}]
    jobs = _RunJobs(
        {1: ("TERMINATED", "SUCCESS"), 2: ("TERMINATED", "FAILED"), 3: ("RUNNING", None)},
        errors={2: "RuntimeError: " + L.ACCESS_CHECK_MARKER + " " + json.dumps(failed)},
    )
    store = _FakeStore(
        checks=[
            ("c.s.ok", "1", "k1", SILVER, QUAR),
            ("c.s.no", "2", "k2", SILVER, QUAR),
            ("c.s.run", "3", "k3", SILVER, QUAR),
            ("c.s.lost", "9", "k4", SILVER, QUAR),
        ]
    )
    assert L.finish_access_checks(SimpleNamespace(jobs=jobs), store, NOW) == 1  # type: ignore[arg-type]
    status, items = store.check_results["c.s.ok"]
    assert status == L.CHECK_PASSED and all(i.ok for i in items) and len(items) == 4
    status, items = store.check_results["c.s.no"]
    assert status == L.CHECK_FAILED and items[0].detail == "PERMISSION_DENIED"
    assert "c.s.run" not in store.check_results
    assert store.check_results["c.s.lost"][0] == L.CHECK_FAILED


def test_check_finished_runs_checks_alert_once_the_run_ends():
    jobs = _RunJobs(
        {1: ("TERMINATED", "SUCCESS"), 2: ("RUNNING", None), 3: ("TERMINATED", "FAILED"), 4: ("TERMINATED", "SUCCESS")}
    )
    store = _FakeStore(
        unchecked=[
            ("c.s.ok", "1", "alert-ok"),
            ("c.s.running", "2", "alert-running"),
            ("c.s.failed", "3", "alert-failed"),
            ("c.s.noalert", "4", None),
            ("c.s.lost", "9", "alert-lost"),
        ]
    )
    assert L.check_finished_runs(SimpleNamespace(jobs=jobs), store, warehouse_id="wh-1") == 1  # type: ignore[arg-type]
    assert store.checked["c.s.ok"] == ("1", "Succeeded, alert checked")
    assert store.checked["c.s.failed"] == ("3", "Failed (FAILED), alert checked")
    assert store.checked["c.s.noalert"] == ("4", "Succeeded")
    assert store.checked["c.s.lost"][1].startswith("Alert not checked")
    assert [t[0].alert_task.alert_id for _n, t in jobs.submitted] == ["alert-ok", "alert-failed"]


def test_check_alert_now_submits_one_alert_task():
    jobs = _RunJobs({})
    assert L.check_alert_now(SimpleNamespace(jobs=jobs), "a-1", "wh-1", SRC) == 501  # type: ignore[arg-type]
    run_name, tasks = jobs.submitted[0]
    assert run_name == f"Kilnworks alert: {SRC}"
    assert tasks[0].alert_task.as_dict() == {"alert_id": "a-1", "warehouse_id": "wh-1"}


def test_tick_counts_running_items_as_active(monkeypatch):
    monkeypatch.setattr(L, "check_finished_runs", lambda _ws, _store: 2)
    monkeypatch.setattr(L, "finish_access_checks", lambda _ws, _store, _now: 1)
    assert L.tick_landing_schedules(SimpleNamespace(), NOW, _FakeStore()) == 3  # type: ignore[arg-type]


def test_start_access_check_without_job_records_failure(monkeypatch):
    store = _FakeStore()
    store.started = None  # type: ignore[attr-defined]
    ws: Any = SimpleNamespace(jobs=_FakeJobs([]))
    message = L.start_access_check(ws, store, SRC, _cfg(), NOW)  # type: ignore[arg-type]
    assert "kilnworks-onboard-agency.sh community_grants" in message
    status, items = store.check_results[SRC]
    assert status == L.CHECK_FAILED and items[0].name == "Agency job kilnworks-landing-community_grants"


# --------------------------------------------------------------------------- settings table set-up


class _SetupCursor:
    def __init__(self, pg: "_SetupPg") -> None:
        self._pg = pg
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        text = str(sql)
        if "information_schema.columns" in text:
            self._rows = [(c,) for c in self._pg.present_columns]
        elif "pg_tables" in text:
            self._rows = [("someone_else",)]

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _SetupConn:
    def __init__(self, pg: "_SetupPg") -> None:
        self._pg = pg

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return _SetupCursor(self._pg)

    def commit(self):
        self._pg.log.append("COMMIT")


class _SetupPg:
    schema = "studio"
    username = "app-sp-id"

    def __init__(self, present_columns: list[str], fail_alter: bool = False) -> None:
        self.present_columns = present_columns
        self.fail_alter = fail_alter
        self.log: list[str] = []

    def fqn(self, table):
        return f"studio.{table}"

    def execute(self, sql):
        if sql.startswith("ALTER") and self.fail_alter:
            raise RuntimeError("must be owner of table kw_landing_settings")
        self.log.append(sql)

    def connection(self):
        return _SetupConn(self)


@pytest.fixture
def _fresh_store(monkeypatch):
    monkeypatch.setattr(L.LandingStore, "_ready", False)


ALL_COLUMNS = [c.split()[0] for c in L._PG_COLUMNS]  # noqa: SLF001


def test_ensure_new_table_has_all_columns_and_no_alter(_fresh_store):
    pg = _SetupPg(present_columns=ALL_COLUMNS)
    L.LandingStore(pg).ensure()  # type: ignore[arg-type]
    assert pg.log[0].startswith("CREATE TABLE IF NOT EXISTS studio.kw_landing_settings")
    assert "source_table TEXT PRIMARY KEY" in pg.log[0] and "check_items TEXT" in pg.log[0]
    assert not any(sql.startswith("ALTER") for sql in pg.log)


def test_ensure_adds_only_missing_columns(_fresh_store):
    pg = _SetupPg(present_columns=ALL_COLUMNS[:-3])
    L.LandingStore(pg).ensure()  # type: ignore[arg-type]
    altered = [sql for sql in pg.log if sql.startswith("ALTER")]
    assert len(altered) == 3 and "check_at TIMESTAMPTZ" in altered[-1]


def test_ensure_explains_owner_problem(_fresh_store):
    pg = _SetupPg(present_columns=[], fail_alter=True)
    with pytest.raises(RuntimeError) as e:
        L.LandingStore(pg).ensure()  # type: ignore[arg-type]
    assert "The table owner is someone_else" in str(e.value)
    assert "kilnworks_studio_owner" in str(e.value)
    assert "run scripts/kilnworks-deploy.sh again" in str(e.value)


def test_every_added_column_can_be_added_to_an_old_table():
    for column in L._PG_COLUMNS:  # noqa: SLF001
        assert "NOT NULL" not in column or "DEFAULT" in column, column


# Workspace finding, 18 Oct 2026: the DQX bundle resets the grants of the Studio schema at each deploy,
# so the runs table moved to its own schema, <catalog>.landing.
class _DeltaSql:
    catalog = "kilnworks"
    schema = "studio"

    def __init__(self) -> None:
        self.log: list[str] = []

    def q(self, name: str) -> str:
        return "`" + name.replace("`", "``") + "`"

    def fqn(self, table: str) -> str:  # the old place; must not be used for the runs table
        raise AssertionError("the runs table is not in the Studio schema")

    def execute(self, sql: str) -> None:
        self.log.append(sql)

    def query_dicts(self, sql: str) -> list[dict]:
        self.log.append(sql)
        return []


def test_runs_table_is_in_the_landing_schema():
    sql = _DeltaSql()
    assert L.runs_table_fqn(sql) == "`kilnworks`.`landing`.`kw_landing_runs`"  # type: ignore[arg-type]
    assert L.ensure_runs_table(sql) == "`kilnworks`.`landing`.`kw_landing_runs`"  # type: ignore[arg-type]
    assert "`kilnworks`.`landing`.`kw_landing_runs`" in sql.log[0]


def test_list_runs_reads_the_landing_schema():
    sql = _DeltaSql()
    assert L.list_landing_runs(source_table="community_grants.bronze.applicants", sp_sql=sql) == []  # type: ignore[arg-type]
    assert "FROM `kilnworks`.`landing`.`kw_landing_runs`" in sql.log[0]


def test_runs_table_name_without_resources_names_the_landing_schema(monkeypatch):
    def no_resources():
        raise RuntimeError("not ready")

    monkeypatch.setattr(L.rt, "require_resources", no_resources)
    assert L.runs_table_name_or_default() == "landing.kw_landing_runs"

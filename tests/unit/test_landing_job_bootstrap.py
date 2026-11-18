"""Test that landing_job.py starts when __file__ is not defined (serverless spark_python_task).

Made by Yougasundar Panneer Selvam on 18 Oct 2026. Part of Kilnworks (built on Databricks Labs DQX).
Workspace finding, 18 Oct 2026: the access check failed with "NameError: name '__file__' is not defined".
"""

import sys
from pathlib import Path
from unittest import mock

import pytest

SRC = Path(__file__).resolve().parents[2] / "pipeline" / "src"
JOB = SRC / "landing_job.py"
DEPLOY_DIR = "/Workspace/Shared/kilnworks/pipeline/files/src"
STUBS = ["databricks.labs.dqx.engine", "databricks.sdk", "pyspark", "pyspark.sql", "pyspark.sql.functions"]


@pytest.fixture(autouse=True)
def no_spark(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the Databricks and Spark modules, which are not installed for unit tests."""
    for name in STUBS:
        monkeypatch.setitem(sys.modules, name, mock.MagicMock(name=name))
    monkeypatch.delitem(sys.modules, "landing_core", raising=False)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if Path(p).resolve() != SRC])


def run_job_source(argv0: str, source: str | None = None) -> dict[str, object]:
    """Run landing_job.py as Databricks does: no __file__, not as __main__."""
    namespace: dict[str, object] = {"__name__": "kilnworks_job_under_test"}
    with mock.patch.object(sys, "argv", [argv0]):
        exec(compile(source or JOB.read_text(), "landing_job", "exec"), namespace)  # noqa: S102  # nosec B102
        namespace["dirs_at_start"] = namespace["code_dirs"]()  # type: ignore[operator]
    return namespace


def test_old_code_fails_without_file() -> None:
    with pytest.raises(NameError, match="__file__"):
        exec("import os\nos.path.abspath(__file__)", {"__name__": "x"})  # noqa: S102  # nosec B102


def test_job_starts_without_file_using_argv0() -> None:
    namespace = run_job_source(str(JOB))
    assert "__file__" not in namespace
    assert namespace["MODES"]  # imported from landing_core
    assert namespace["dirs_at_start"] == [str(SRC), DEPLOY_DIR]


def test_job_starts_without_file_using_the_deploy_folder() -> None:
    """sys.argv[0] is not the script path: the fixed deploy folder must work."""
    source = JOB.read_text().replace(repr(DEPLOY_DIR).replace("'", '"'), repr(str(SRC)))
    namespace = run_job_source("-c", source)
    assert namespace["dirs_at_start"] == [str(SRC)]
    assert namespace["MODES"]


def test_deploy_folder_matches_the_deploy_script() -> None:
    deploy = (SRC.parents[1] / "scripts" / "kilnworks-deploy.sh").read_text()
    assert "/Workspace/Shared/kilnworks/pipeline/files/src" in deploy
    assert f'DEFAULT_CODE_DIR = "{DEPLOY_DIR}"' in JOB.read_text()

"""Regression test for scripts/kilnworks-deploy.sh: each bundle command runs in its own bundle folder.

Made by Yougasundar Panneer Selvam on 19 Oct 2026. Part of Kilnworks (built on Databricks Labs DQX).

Step 10 changes to the pipeline bundle. Step 12 starts the app with "bundle run dqx-studio".
That command must run in the Studio bundle folder, or the CLI says "resource not found".
"""

import re
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "kilnworks-deploy.sh"


def last_cd_before(lines: list[str], index: int) -> str:
    for line in reversed(lines[:index]):
        match = re.match(r'\s*cd\s+"?([^"\s]+)"?\s*$', line)
        if match:
            return match.group(1)
    return ""


def test_app_bundle_run_is_in_the_studio_bundle_folder() -> None:
    lines = SCRIPT.read_text().splitlines()
    runs = [i for i, line in enumerate(lines) if 'bundle run "$APP_KEY"' in line]
    assert runs, "the script must start the app with bundle run"
    for index in runs:
        assert last_cd_before(lines, index) == "$APP_DIR"


def test_pipeline_bundle_deploy_is_in_the_pipeline_folder() -> None:
    lines = SCRIPT.read_text().splitlines()
    index = next(i for i, line in enumerate(lines) if "Landing code deployed" in line)
    assert last_cd_before(lines, index) == "$ROOT/pipeline"

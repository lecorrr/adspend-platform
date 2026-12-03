"""dbt, run from this program's own environment against the warehouse the settings name."""

import json
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

from adspend.core.errors import ConfigError
from adspend.settings import Settings

TRANSFORM_EXTRA = (
    "building the models needs dbt: uv sync --extra transform for DuckDB, "
    "or --extra transform-bigquery for BigQuery"
)


def build_command(settings: Settings, as_of: date) -> list[str]:
    """The `dbt build` command for the project in ADSPEND_TRANSFORM_DIR as of the given day. dbt
    comes from this program's own environment, so its adapters are the ones installed with it."""
    project = settings.transform_dir
    if not (project / "dbt_project.yml").is_file():
        raise ConfigError(f"no dbt project in {project}; set ADSPEND_TRANSFORM_DIR")
    dbt = shutil.which("dbt", path=str(venv_bin()))
    if dbt is None:
        raise ConfigError(TRANSFORM_EXTRA)
    return [
        dbt,
        "build",
        "--project-dir",
        str(project),
        "--profiles-dir",
        str(project),
        "--vars",
        json.dumps({"as_of": as_of.isoformat()}),
    ]


def run(command: list[str], settings: Settings) -> int:
    """0 when every model and test passed, otherwise 1; dbt's own output says what failed."""
    # dbt writes to the same output; what this process printed so far goes first.
    sys.stdout.flush()
    # A fixed command from this environment, no shell.
    built = subprocess.run(command, env=environment(settings), check=False)  # noqa: S603
    return 0 if built.returncode == 0 else 1


def environment(settings: Settings) -> dict[str, str]:
    """The environment with what transform/profiles.yml and the sources read, taken from these
    settings: dbt reads only the environment, and these may have come from a settings file."""
    bigquery = settings.bigquery
    warehouse = {
        "ADSPEND_WAREHOUSE": settings.warehouse,
        "ADSPEND_DATA_DIR": str(settings.data_dir),
        "ADSPEND_BIGQUERY__LOCATION": bigquery.location,
        "ADSPEND_BIGQUERY__LANDING_DATASET": bigquery.landing_dataset,
        "ADSPEND_BIGQUERY__ANALYTICS_DATASET": bigquery.analytics_dataset,
    }
    if bigquery.project:
        warehouse["ADSPEND_BIGQUERY__PROJECT"] = bigquery.project
    return {**os.environ, **warehouse}


def venv_bin() -> Path:
    """Where this interpreter's environment keeps its commands; an extra puts dbt there."""
    return Path(sys.executable).parent

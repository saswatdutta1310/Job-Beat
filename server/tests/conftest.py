"""Point the server at a throwaway SQLite file and enable seed mode.

Runs at collection time, before test modules import app.main.
"""
import os
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="jobbeat-test-"))
os.environ["JOBBEAT_DB"] = str(_tmp / "jobbeat.db")
os.environ["JOBBEAT_SEED"] = "1"

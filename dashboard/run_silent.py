"""
Silent background launcher for Social Media Studio Dashboard (safe for pythonw.exe).
Redirects stdout/stderr to logs/dashboard_server.log so uvicorn never crashes
when sys.stdout/sys.stderr are None under pythonw.exe.
"""

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
LOGS_DIR = BASE_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOGS_DIR / "dashboard_server.log"

sys.path.insert(0, str(BASE_DIR))
os.chdir(str(BASE_DIR))

# Redirect stdout/stderr to log file (required for pythonw.exe where stdio is None)
_log_fh = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
sys.stdout = _log_fh
sys.stderr = _log_fh

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "dashboard.app:app",
        host="0.0.0.0",
        port=8080,
        log_level="info",
        access_log=False,
    )

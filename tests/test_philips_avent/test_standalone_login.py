"""The standalone login script imports the integration's modules by path; it must keep starting."""

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent.parent.parent / "standalone" / "avent_login.py"


def test_help_runs():
    # A relative import added to api.py, payload.py or region.py would break
    # the script's top-level import, and nothing else would notice.
    result = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    assert "usage" in result.stdout.lower()

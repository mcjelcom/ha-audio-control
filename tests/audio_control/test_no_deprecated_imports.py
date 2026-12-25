"""Importing the integration must not touch anything Home Assistant deprecated.

HA logs a deprecated constant or enum member when it is READ. For module-level
code that is at import, which in a full run happens while pytest collects --
before the per-test log check in conftest.py is active. So import every module in
a fresh process and look at what it logs. MediaPlayerState.STANDBY (removed in HA
2026.12) was this kind: 2.1.0 stopped loading and nothing had warned.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "custom_components" / "audio_control"
MODULES = sorted(
    f"custom_components.audio_control.{p.stem}"
    for p in PACKAGE.glob("*.py")
    if p.stem != "__init__"
)
SCRIPT = """
import importlib, logging, sys
logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="LOG %(message)s")
for name in sys.argv[1:]:
    importlib.import_module(name)
print("imported", len(sys.argv) - 1)
"""


def test_imports_use_nothing_deprecated() -> None:
    assert len(MODULES) > 10
    result = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", SCRIPT, *MODULES],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert f"imported {len(MODULES)}" in result.stdout
    reports = [
        line
        for line in result.stderr.splitlines()
        if line.startswith("LOG ")
        and ("deprecated" in line or "Detected that custom integration" in line)
    ]
    assert not reports, reports[0]

"""Run offline checks in clean Python processes. No packages, model account or network required."""
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
SUITES = (
    "tests/test_core.py",
    "tests/test_planner.py",
    "tests/test_trip_services.py",
    "tests/test_live_offers.py",
    "tests/test_planner_metrics.py",
    "tests/test_security.py",
    "tests/offline/run_scenarios.py",
    "tests/offline/test_production.py",
    "tests/offline/test_merged.py",
    "tests/run_demo_mode.py",
)


def main():
    env = {k: os.environ[k] for k in ("PATH", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "LANG") if k in os.environ}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", WEATHER_LIVE="0",
               MODEL_BACKEND="api", MCP_TRANSPORT="stdio", PYTHONNOUSERSITE="1")
    for script in SUITES:
        child = env.copy()
        suffix = ""
        if script == "tests/run_demo_mode.py":
            child["PYTHONPATH"] = str(ROOT / "tests" / "offline" / "fakes")
            suffix = " (local test doubles)"
        result = subprocess.run([sys.executable, "-B", script], env=child, cwd=ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
        if result.returncode:
            print(result.stdout)
            raise SystemExit(f"Failed: {script}{suffix}")
        summary = result.stdout.strip().splitlines()[-1]
        if script == "tests/offline/test_merged.py":
            summary = next(line for line in result.stdout.splitlines() if line.startswith("Ran "))
        print(f"PASS  {script}{suffix}  {summary}", flush=True)
    print("All offline suites passed.")


if __name__ == "__main__":
    main()

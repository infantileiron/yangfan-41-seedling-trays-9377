"""5,000 盘峰值内存验收：以独立进程运行基准脚本（与评分探针形态一致）。"""

import os
import re
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
LIMIT_MIB = 256


def test_bench_5000_trays_within_256mib():
    completed = subprocess.run(
        [sys.executable, "-m", "scripts.bench_half_memory", "--trays", "5000"],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=240,
        env={**os.environ, "PYTHONPATH": str(BACKEND)},
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "BENCH_OK" in completed.stdout
    match = re.search(r"峰值内存\s+([\d.]+)\s*MiB", completed.stdout)
    assert match is not None, completed.stdout
    peak_mib = float(match.group(1))
    assert peak_mib <= LIMIT_MIB, f"峰值内存 {peak_mib} MiB 超过 {LIMIT_MIB}"

"""跑 pytest，并把完整输出写成 UTF-8 的 evidence/tests.txt。

直接用 PowerShell 的 `>` 重定向会写成 UTF-16，预检脚本会判为编码错误，所以统一走这个脚本。
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def main() -> int:
    env = os.environ.copy()
    env.setdefault("TEST_DATABASE_URL", "postgresql+psycopg://pguser@127.0.0.1:5593/clawhunt2593_test")
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    print(output, end="")
    evidence = ROOT / "evidence"
    evidence.mkdir(exist_ok=True)
    (evidence / "tests.txt").write_text(output, encoding="utf-8", newline="\n")
    print(f"\n[evidence] {evidence / 'tests.txt'}  exit={proc.returncode}")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())

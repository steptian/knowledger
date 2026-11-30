"""共享 fixture：一个 init 好的空知识库（含模板样例卡）。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


def run(*args, cwd: Path):
    return subprocess.run([sys.executable, "-m", "knowledger.cli", *args], cwd=cwd, capture_output=True, text=True)


@pytest.fixture()
def kb(tmp_path: Path) -> Path:
    root = tmp_path / "kb"
    (tmp_path / "docs" / "engineering").mkdir(parents=True)
    r = run("init", str(root), "--name", "t", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    return root

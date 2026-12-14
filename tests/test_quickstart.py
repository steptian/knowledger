"""让上手示例跟随 CLI 和快照格式一起回归。"""
import os
import subprocess
import sys
from pathlib import Path


def test_readme_quickstart(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    readme = (repo / "README.md").read_text(encoding="utf-8")
    sample = readme.split("## 10 分钟上手", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
    shell = 'knowledger() { "$PYTHON" -m knowledger.cli "$@"; }\n' + sample
    env = dict(os.environ, PYTHON=sys.executable, PYTHONPATH=str(repo / "src"))
    result = subprocess.run(["bash", "-e", "-c", shell], cwd=tmp_path, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    shard = tmp_path / "my-kb/build/snapshot/_misc.md"
    assert any("orders.md" in line and "active" in line
               for line in shard.read_text(encoding="utf-8").splitlines())

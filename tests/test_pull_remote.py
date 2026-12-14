"""只用临时 Git 远端和替身 rsync，绝不连接部署环境。"""
import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/pull_remote.sh"


@pytest.fixture
def sync(tmp_path):
    kb = tmp_path / "kb"
    remote = tmp_path / "origin.git"
    kb.mkdir()
    env = dict(os.environ, KB=str(kb), KB_HOST="fake.invalid", KB_SYNC_LOG=str(tmp_path / "log"),
               PATH=f"{tmp_path}:{os.environ['PATH']}", HOME=str(tmp_path),
               GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")

    def git(*args):
        return subprocess.run(["git", *args], cwd=kb, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-b", "main")
    git("config", "user.email", "tester@example.test")
    git("config", "user.name", "Test")
    git("commit", "--allow-empty", "-m", "initial")
    git("clone", "--bare", ".", str(remote))
    git("remote", "add", "origin", str(remote))
    stub = tmp_path / "rsync"
    stub.write_text('#!/bin/sh\ncase "$ACTION" in change) echo data > doc.md;; fail) exit 1;; esac\n')
    stub.chmod(0o755)

    def run(code, state, action=""):
        r = subprocess.run(["bash", str(SCRIPT)], cwd=tmp_path, env=dict(env, ACTION=action),
                           capture_output=True, text=True)
        assert r.returncode == code, r.stderr
        status = json.loads((kb / "build/sync-status.json").read_text())
        assert status["state"] == state and status["message"]
        assert status["checked_at"].endswith("+08:00")
        return status

    return kb, git, run


def test_sync_success_then_error_and_dirty(sync):
    kb, git, run = sync
    assert "无变化" in run(0, "ok")["message"]
    done = run(0, "ok", "change")
    assert "已推送" in done["message"]
    assert done["last_success"] == done["checked_at"]
    assert git("ls-tree", "--name-only", "HEAD") == "doc.md"
    assert run(1, "error", "fail")["last_success"] == done["checked_at"]
    (kb / "doc.md").write_text("local")
    assert "未提交" in run(2, "blocked", "change")["message"]
    assert (kb / "doc.md").read_text() == "local"


def test_pull_and_push_failures_stay_visible(sync):
    kb, git, run = sync
    git("remote", "set-url", "--push", "origin", str(kb / "missing.git"))
    assert "推送失败" in run(2, "blocked", "change")["message"]
    assert "未推送" in run(2, "blocked")["message"]
    git("remote", "remove", "origin")
    assert "拉取失败" in run(2, "blocked")["message"]


def test_rebase_conflict_waits_for_operator(sync):
    kb, git, run = sync
    run(0, "ok", "change")
    peer = kb.parent / "peer"
    git("clone", str(kb.parent / "origin.git"), str(peer))
    (peer / "doc.md").write_text("other")
    git("-C", str(peer), "-c", "user.name=Peer", "-c", "user.email=peer@example.test",
        "commit", "-am", "peer edit")
    git("-C", str(peer), "push", "origin", "main")
    (kb / "doc.md").write_text("local")
    git("commit", "-am", "local edit")
    assert "拉取失败" in run(2, "blocked", "change")["message"]
    assert "UU doc.md" in git("status", "--porcelain")

#!/usr/bin/env python3
"""facts.py — README「实测」节的数字保鲜：可机器重算的，重算后和 README 里写的比对。

用法：python3 scripts/facts.py          # 不一致 → exit 1 并打印该改成什么
      python3 scripts/facts.py --write  # 直接把 README 里的数字改成当前值

只管能从本仓重算的两项（核心行数、测试数）。Excel 抽取耗时那类一次性实测不在此列：
样本是仓外的真实业务文件，重算不了，改 README 时人工对照。
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"

def _tests() -> str:
    r = subprocess.run([sys.executable, "-m", "pytest", "tests/", "--collect-only", "-q"], cwd=ROOT, capture_output=True, text=True)
    m = re.search(r"(\d+) tests? collected", r.stdout)
    if r.returncode != 0 or not m:
        raise SystemExit(f"pytest 收集失败（exit {r.returncode}）：\n{r.stdout[-800:]}{r.stderr[-800:]}")
    return m.group(1)


# README 里的写法 → (正则, 取值的函数)。数字带千分位逗号，和 README 现有格式一致
FACTS = {
    "核心行数": (r"\*\*([\d,]+) 行 Python\*\*", lambda: f"{sum(len(p.read_text(encoding='utf-8').splitlines()) for p in (ROOT / 'src/knowledger').glob('*.py')):,}"),
    "端到端测试": (r"\*\*([\d,]+) 个端到端测试\*\*", _tests),
}


def main(write: bool) -> int:
    text = README.read_text(encoding="utf-8")
    stale = 0
    for label, (pat, calc) in FACTS.items():
        m = re.search(pat, text)
        if not m:
            print(f"✗ README 里找不到「{label}」的写法（{pat}）—— 改了措辞就同步改本脚本")
            stale += 1
            continue
        now = calc()
        if m.group(1) == now:
            print(f"✓ {label} {now}")
            continue
        stale += 1
        if write:
            text = text[:m.start(1)] + now + text[m.end(1):]
            print(f"✎ {label} {m.group(1)} → {now}")
        else:
            print(f"✗ {label} README 写 {m.group(1)}，实际 {now}  → 跑 `python3 scripts/facts.py --write` 或手改")
    if write and stale:
        README.write_text(text, encoding="utf-8")
    return 1 if stale else 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if args not in ([], ["--write"]):
        sys.exit(__doc__)
    sys.exit(main(write=args == ["--write"]))

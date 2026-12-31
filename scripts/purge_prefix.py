"""按会话前缀彻底删除测试工单（CLI 包装）。

给 JS 回归脚本用：JS 里没有 aiomysql，但测试工单留在库里会污染
「别的用户查不到该工单」这类归属断言——/api/handoff/status 返回的是
当前 visitor 名下**全部**工单（含已关闭的），所以哪怕是 closed 的
历史工单也会被计数。

用法：
    .venv/Scripts/python.exe scripts/purge_prefix.py s-count-
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from testdata_helper import purge_leads_by_session_prefix  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: purge_prefix.py <session前缀> [前缀2 ...]")
        return 2
    total = 0
    for prefix in sys.argv[1:]:
        n = purge_leads_by_session_prefix(prefix)
        print(f"[清理] 前缀 {prefix!r}: 删除 {n} 张工单")
        total += n
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

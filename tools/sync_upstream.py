#!/usr/bin/env python3
"""上游增量同步工具：基线锚定 + 三方分类。

fork 与上游历史不相关，无法 git merge。本工具不依赖共同祖先，
而是用「基线锚点快照」作为人工三方合并的 base：

    base  = 锚点 commit 的文件快照
    ours  = fork 当前工作树
    theirs = 上游最新 commit 的文件快照

逐文件判定四类结果：
    new      fork 没有、上游有        -> 直接引入
    safe     fork 未改、上游改了      -> 直接覆盖
    conflict fork 改了、上游也改了    -> 保留 fork，写入冲突报告
    delete   fork 未改、上游删了      -> 删除
    fork_only fork 独有               -> 保持不动

用法：
    python tools/sync_upstream.py                 # 只生成计划，不改任何文件
    python tools/sync_upstream.py --apply         # 执行同步（自动部分）
    python tools/sync_upstream.py --apply --yes   # 跳过确认
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
ANCHOR_FILE = ROOT / ".upstream-anchor"
REPORT_FILE = ROOT / "sync_report.md"
UPSTREAM_URL = "https://github.com/ok-oldking/ok-wuthering-waves.git"
WORKTREE = ROOT.parent / ".upstream-ref"
SKIP_DIRS = {
    ".git", ".workbuddy", ".agents", "__pycache__", "screenshots",
    ".pytest_cache", "logs", ".upstream-ref", "node_modules",
    "workshop_bundle",
}
SKIP_FILES = {".upstream-anchor", "sync_report.md", ".git"}
GUARD_TESTS = ["tests.TestSourceWhitelist"]


def git(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    r = subprocess.run(
        ["git", *args], cwd=cwd or ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if check and r.returncode:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), r.stderr.strip()))
    return r.stdout.strip()


def read_anchor() -> dict:
    if not ANCHOR_FILE.exists():
        raise SystemExit(
            "缺少 .upstream-anchor。请先创建：\n"
            '  {"commit": "<上游基线 commit>", "note": "..."}'
        )
    data = json.loads(ANCHOR_FILE.read_text(encoding="utf-8"))
    if not data.get("commit"):
        raise SystemExit(".upstream-anchor 缺少 commit 字段")
    return data


def scan(root: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            if fn.endswith(".pyc") or fn in SKIP_FILES:
                continue
            p = Path(dp) / fn
            rel = p.relative_to(root).as_posix()
            try:
                out[rel] = p.read_bytes()
            except OSError:
                pass
    return out


def ensure_worktree(commit: str) -> None:
    if not WORKTREE.exists():
        git("worktree", "add", "--detach", str(WORKTREE), commit)
    else:
        git("-C", str(WORKTREE), "checkout", "--detach", "--force", commit)


def fetch_upstream() -> str:
    git("fetch", "--no-tags", UPSTREAM_URL, "master")
    return git("rev-parse", "FETCH_HEAD")


def classify(base: dict, ours: dict, theirs: dict) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {
        "new": [], "safe": [], "conflict": [],
        "delete": [], "fork_only": [], "fork_deleted": [],
    }
    for rel, new_content in theirs.items():
        if rel not in ours:
            # 基线里没有 -> 真上游新增；基线里有 -> fork 自己删的，不动
            if rel in base:
                result["fork_deleted"].append(rel)
            else:
                result["new"].append(rel)
            continue
        base_content = base.get(rel)
        if ours[rel] == new_content:
            continue  # 双方独立收敛到相同内容，无需操作
        ours_changed = ours[rel] != base_content
        upstream_changed = new_content != base_content
        if not ours_changed and upstream_changed:
            result["safe"].append(rel)
        elif ours_changed and upstream_changed:
            result["conflict"].append(rel)

    for rel in base:
        if rel in theirs:
            continue
        if rel in ours and ours[rel] == base[rel]:
            result["delete"].append(rel)
        elif rel in ours:
            result["conflict"].append(rel)

    for rel in ours:
        if rel not in base and rel not in theirs:
            result["fork_only"].append(rel)

    for key in result:
        result[key] = sorted(set(result[key]))
    return result


def print_plan(plan: dict[str, list[str]], anchor: str, latest: str) -> None:
    print("\n基线: %s" % anchor[:12])
    print("最新: %s\n" % latest[:12])
    for key, label in (
        ("new", "引入上游新增"),
        ("safe", "安全覆盖（fork 未改）"),
        ("conflict", "冲突（保留 fork，需人工裁决）"),
        ("delete", "删除上游已移除"),
        ("fork_deleted", "fork 已删（保持删除）"),
        ("fork_only", "fork 独有（保持不动）"),
    ):
        items = plan[key]
        print("%-32s %d 个" % (label, len(items)))
        for rel in items[:12]:
            print("    %s" % rel)
        if len(items) > 12:
            print("    ... 其余 %d 个见报告" % (len(items) - 12))


def write_report(plan: dict[str, list[str]], anchor: str, latest: str) -> None:
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        "# 上游同步报告",
        "",
        "- 生成时间：%s" % now,
        "- 基线锚点：`%s`" % anchor,
        "- 上游最新：`%s`" % latest,
        "",
        "| 类别 | 数量 | 处置 |",
        "|---|---:|---|",
        "| 上游新增 | %d | 引入 |" % len(plan["new"]),
        "| 安全覆盖 | %d | 覆盖 |" % len(plan["safe"]),
        "| 冲突 | %d | 保留 fork |" % len(plan["conflict"]),
        "| 上游删除 | %d | 删除 |" % len(plan["delete"]),
        "| fork 独有 | %d | 不动 |" % len(plan["fork_only"]),
        "| fork 已删 | %d | 保持删除 |" % len(plan["fork_deleted"]),
        "",
    ]
    for key, label in (
        ("conflict", "冲突文件（重点核对）"),
        ("safe", "安全覆盖文件"),
        ("new", "上游新增文件"),
        ("delete", "上游删除文件"),
    ):
        lines.append("## %s" % label)
        lines.append("")
        if plan[key]:
            lines += ["- `%s`" % rel for rel in plan[key]]
        else:
            lines.append("（无）")
        lines.append("")
    REPORT_FILE.write_text("\n".join(lines), encoding="utf-8")


def apply_plan(plan: dict[str, list[str]]) -> None:
    for rel in plan["delete"]:
        target = ROOT / rel
        if target.exists():
            target.unlink()

    for rel in plan["new"] + plan["safe"]:
        src = WORKTREE / rel
        dst = ROOT / rel
        if not src.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    print("\n已应用: 新增 %d / 覆盖 %d / 删除 %d" % (
        len(plan["new"]), len(plan["safe"]), len(plan["delete"])))
    print("冲突 %d 个已保留 fork 版本，详见 %s" % (
        len(plan["conflict"]), REPORT_FILE.name))


def run_guards() -> bool:
    print("\n运行守卫测试...")
    ok = True
    for test in GUARD_TESTS:
        r = subprocess.run(
            [sys.executable, "-m", "unittest", test],
            cwd=ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        passed = r.returncode == 0
        print("  %-32s %s" % (test, "PASS" if passed else "FAIL"))
        if not passed:
            print(r.stdout[-800:])
            ok = False
    return ok


def update_anchor(latest: str, note: str) -> None:
    payload = {
        "commit": latest,
        "synced_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "note": note,
    }
    ANCHOR_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="上游增量同步（基线锚定 + 三方分类）")
    ap.add_argument("--apply", action="store_true", help="实际执行同步，默认只生成计划")
    ap.add_argument("--yes", action="store_true", help="跳过确认")
    ap.add_argument("--note", default="sync_upstream.py", help="写入锚点的备注")
    args = ap.parse_args()

    anchor = read_anchor()
    latest = fetch_upstream()

    ensure_worktree(anchor["commit"])
    base = scan(WORKTREE)
    ensure_worktree(latest)
    theirs = scan(WORKTREE)
    ours = scan(ROOT)

    plan = classify(base, ours, theirs)
    print_plan(plan, anchor["commit"], latest)
    write_report(plan, anchor["commit"], latest)
    print("\n完整报告: %s" % REPORT_FILE.name)

    if not args.apply:
        print("\n预览模式，未改动任何文件。确认后加 --apply 执行。")
        return 0

    if not args.yes:
        ans = input("\n执行同步？(y/N): ").strip().lower()
        if ans != "y":
            print("已取消")
            return 0

    apply_plan(plan)
    if not run_guards():
        print("\n守卫测试失败：同步已完成，但请立即核对失败项再发布。")
        return 1

    update_anchor(latest, args.note)
    print("\n锚点已更新到 %s" % latest[:12])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

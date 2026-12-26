"""生成 src/char/builtin_code_history.json: 内置角色代码以前出过的每一版的摘要。

队伍切到「内置代码」时往队伍目录写的是那一刻 src/char/<类名>.py 的副本。现在切换时会把副本的摘要记进
team.json(CustomCharLoader.TEAM_BUILTIN_COPIES_KEY), 内置代码以后再更新也认得出副本没人动过;
记摘要以前就切过去的队伍没有摘要, 只能拿副本和内置代码出过的版本比。发出去的程序没有 git,
所以从 git 历史算好存成文件, 跟着更新发出去。

只往里加, 不删: 开发机上没提交过的版本(--worktree 读那个目录现在的 src/char)也可能被切进过队伍目录,
删了就认不出来了。没有新摘要就不改文件。记摘要的版本发出去以后切的队伍都有摘要, 这份清单只管那之前的,
所以不用每次发版都重新生成; 记摘要那一版提交前 src/char 又有新提交的话, 再跑一次。

用法 (在仓库根目录, 用 coco-ww 自带的 python):
  python\\python.exe -X utf8 tools\\make_builtin_code_history.py [--rev HEAD ...] [--worktree <coco-ww 目录> ...]
不给 --rev 就找所有分支 (git rev-list --all)。
"""

import argparse
import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.char.CustomCharLoader import BUILTIN_CODE_HISTORY_FILE, code_digest  # noqa: E402

CHAR_DIR = "src/char"
NOTE = ("内置角色代码(src/char/<类名>.py)以前出过的每一版的摘要, 用来认记摘要以前切到内置代码的队伍目录里的副本; "
        "tools/make_builtin_code_history.py 生成, 只加不删")


def git(*args, data=None):
    out = subprocess.run(["git", "-C", str(ROOT), *args], input=data, check=True, capture_output=True)
    return out.stdout


def defines_own_class(path, code):
    """src/char/<类名>.py 顶层定义了 <类名>: 角色代码(内置角色的类都在同名文件里)。"""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    stem = Path(path).stem
    return any(isinstance(node, ast.ClassDef) and node.name == stem for node in tree.body)


def history_versions(revs):
    """revs 能走到的提交里 src/char/*.py 出过的每一版: {blob: 路径}。"""
    blobs = {}
    commits = git("rev-list", *revs, "--", CHAR_DIR).decode("utf-8").split()
    for commit in commits:
        for line in git("ls-tree", commit, f"{CHAR_DIR}/").decode("utf-8").splitlines():
            meta, path = line.split("\t", 1)
            _mode, kind, blob = meta.split()
            if kind == "blob" and path.endswith(".py"):
                blobs.setdefault(blob, path)
    return blobs


def read_blobs(blob_ids):
    """一次 git cat-file --batch 读完: {blob: 内容}。"""
    if not blob_ids:
        return {}
    data = git("cat-file", "--batch", data=("\n".join(blob_ids) + "\n").encode("ascii"))
    contents, pos = {}, 0
    for _ in blob_ids:
        end = data.index(b"\n", pos)
        blob, _kind, size = data[pos:end].decode("ascii").split()
        start = end + 1
        contents[blob] = data[start:start + int(size)]
        pos = start + int(size) + 1
    return contents


def worktree_versions(root):
    """root 现在的 src/char/*.py: [(路径, 代码)]。"""
    folder = Path(root) / CHAR_DIR
    if not folder.is_dir():
        raise SystemExit(f"找不到 {folder}")
    return [(path.as_posix(), path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*.py"))]


def load_existing(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    digests = data.get("sha256", []) if isinstance(data, dict) else []
    return {digest for digest in digests if isinstance(digest, str)}


def main():
    parser = argparse.ArgumentParser(description="生成内置角色代码历史版本的摘要清单")
    parser.add_argument("--rev", action="append", help="从哪些提交往回找, 可以给多次; 不给就是所有分支")
    parser.add_argument("--worktree", action="append", default=[],
                        help="再加上这个 coco-ww 目录现在的 src/char (开发机上没提交过的版本), 可以给多次")
    parser.add_argument("--output", default=str(BUILTIN_CODE_HISTORY_FILE), help="输出文件")
    args = parser.parse_args()

    versions = []
    blobs = history_versions(args.rev or ["--all"])
    contents = read_blobs(list(blobs))
    for blob, path in blobs.items():
        versions.append((path, contents[blob].decode("utf-8")))
    for root in args.worktree:
        versions.extend(worktree_versions(root))
    found = {code_digest(code) for path, code in versions if defines_own_class(path, code)}

    existing = load_existing(args.output)
    added = found - existing
    print(f"找到 {len(found)} 个版本, 清单里原有 {len(existing)} 个, 新加 {len(added)} 个")
    if not added:
        return
    payload = {"note": NOTE, "sha256": sorted(existing | found)}
    Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8", newline="\n")
    print(f"写入 {args.output}")


if __name__ == "__main__":
    main()

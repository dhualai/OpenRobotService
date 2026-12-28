"""只读 git 命令封装：固定超时、不走 shell、不打印环境/凭据。"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple


class GitError(RuntimeError):
    pass


class GitTimeout(GitError):
    pass


def _git_env() -> dict:
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_PAGER", "cat")
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    env.setdefault("LC_ALL", "C.UTF-8")
    env.setdefault("LANG", "C.UTF-8")
    # 清掉可能存在的代理注入（本地仓库只读操作不需要网络）
    for key in ("GIT_ASKPASS", "SSH_ASKPASS"):
        env.pop(key, None)
    return env


def run_git(
    repo_dir: Path | str,
    args: Sequence[str],
    timeout: float = 4.0,
    max_output_chars: int = 2_000_000,
) -> str:
    """执行只读 git 命令，返回 stdout（utf-8 replace）。失败抛 GitError。"""
    cmd = ["git", "-c", "core.quotepath=false", "--no-optional-locks", *map(str, args)]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_dir),
            env=_git_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitTimeout(f"git timeout: {' '.join(args[:4])}") from exc
    except FileNotFoundError as exc:
        raise GitError("git executable not found") from exc
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        # 只保留错误首行，避免日志过长/泄漏路径以外信息
        raise GitError(f"git exit {proc.returncode}: {err[:200]}")
    out = (proc.stdout or b"").decode("utf-8", errors="replace")
    if len(out) > max_output_chars:
        out = out[:max_output_chars]
    return out


def git_bytes(
    repo_dir: Path | str,
    args: Sequence[str],
    timeout: float = 4.0,
    max_output_bytes: int = 8_000_000,
) -> bytes:
    cmd = ["git", "-c", "core.quotepath=false", "--no-optional-locks", *map(str, args)]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_dir),
            env=_git_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitTimeout(f"git timeout: {' '.join(args[:4])}") from exc
    except FileNotFoundError as exc:
        raise GitError("git executable not found") from exc
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise GitError(f"git exit {proc.returncode}: {err[:200]}")
    data = proc.stdout or b""
    return data[:max_output_bytes]


def cat_files_batch(
    repo_dir: Path | str,
    specs: Sequence[str],
    timeout: float = 20.0,
    max_output_bytes: int = 8_000_000,
) -> dict[str, Optional[bytes]]:
    """用单个 `git cat-file --batch` 进程批量读取 `<rev>:<path>`，避免上百次进程启动。"""
    specs_list = list(dict.fromkeys(str(x) for x in specs if x))
    if not specs_list:
        return {}
    cmd = ["git", "-c", "core.quotepath=false", "--no-optional-locks", "cat-file", "--batch"]
    payload = ("\n".join(specs_list) + "\n").encode("utf-8")
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_dir),
            env=_git_env(),
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitTimeout(f"git cat-file timeout ({len(specs_list)} specs)") from exc
    except FileNotFoundError as exc:
        raise GitError("git executable not found") from exc
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise GitError(f"git cat-file exit {proc.returncode}: {err[:200]}")
    out = proc.stdout or b""
    if len(out) > max_output_bytes:
        out = out[:max_output_bytes]
    result: dict[str, Optional[bytes]] = {}
    pos = 0
    n = len(out)
    for spec in specs_list:
        if pos >= n:
            result[spec] = None
            continue
        nl = out.find(b"\n", pos)
        if nl < 0:
            result[spec] = None
            pos = n
            continue
        header = out[pos:nl].decode("utf-8", errors="replace").strip()
        pos = nl + 1
        parts = header.split()
        if len(parts) >= 3 and parts[1] in ("blob", "tree", "commit", "tag"):
            try:
                size = int(parts[2])
            except ValueError:
                size = 0
            content = out[pos:pos + size]
            pos = pos + size + 1  # trailing newline
            result[spec] = content
        else:
            result[spec] = None
    return result


def repo_is_git(repo_dir: Path | str) -> bool:
    p = Path(repo_dir)
    return (p / ".git").exists() or (p / "HEAD").exists()


def list_tags(repo_dir: Path | str, timeout: float = 12.0) -> dict[str, str]:
    """返回 {tag: commit_sha}（轻量/附注 tag 都解析到 commit）。"""
    out = run_git(
        repo_dir,
        ["for-each-ref", "--format=%(refname:short)%09%(*objectname)%09%(objectname)", "refs/tags"],
        timeout=timeout,
    )
    tags: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        name = parts[0].strip()
        commit = (parts[1] or parts[2]).strip()
        if name and commit:
            tags[name] = commit
    return tags


def resolve_commit(repo_dir: Path | str, rev: str, timeout: float = 4.0) -> Optional[str]:
    try:
        out = run_git(repo_dir, ["rev-parse", "--verify", f"{rev}^{{commit}}"], timeout=timeout)
        return out.strip() or None
    except GitError:
        return None


def show_file(repo_dir: Path | str, rev: str, path: str, timeout: float = 4.0) -> Optional[str]:
    try:
        raw = git_bytes(repo_dir, ["show", f"{rev}:{path}"], timeout=timeout, max_output_bytes=2_000_000)
    except GitError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8", errors="replace")


def tree_paths(repo_dir: Path | str, rev: str, timeout: float = 4.0) -> List[str]:
    try:
        out = run_git(repo_dir, ["ls-tree", "-r", "--name-only", "-z", rev], timeout=timeout, max_output_chars=4_000_000)
    except GitError:
        return []
    return [p for p in out.split("\x00") if p]


def parse_grep_output(out: str, commit_prefix: str = "") -> List[Tuple[str, int, str]]:
    """解析 `git grep -n` 输出：`[<commit>:]<path>:<line>:<text>`。"""
    rows: List[Tuple[str, int, str]] = []
    prefix = f"{commit_prefix}:" if commit_prefix else ""
    for line in out.splitlines():
        s = line
        if prefix and s.startswith(prefix):
            s = s[len(prefix):]
        # path 可能包含冒号，但 line 是数字，从右侧找第一个数字字段更稳
        first = s.find(":")
        if first <= 0:
            continue
        rest = s[first + 1:]
        second = rest.find(":")
        if second <= 0:
            continue
        path = s[:first]
        line_no_s = rest[:second]
        if not line_no_s.isdigit():
            # 尝试另一种切分（极少数带冒号路径）：找 ":<digits>:"
            import re
            m = re.search(r":(\d+):", rest)
            if not m:
                continue
            path = s[: first + 1 + m.start()]
            line_no_s = m.group(1)
            text = rest[m.end():]
        else:
            text = rest[second + 1:]
        rows.append((path, int(line_no_s), text))
    return rows


def grep_commit(
    repo_dir: Path | str,
    rev: str,
    terms: Iterable[str],
    pathspecs: Optional[Sequence[str]] = None,
    ignore_case: bool = True,
    timeout: float = 3.0,
    max_output_chars: int = 400_000,
) -> List[Tuple[str, int, str]]:
    """在指定 commit 树上做固定字符串 OR 检索。"""
    clean_terms = []
    for t in terms:
        s = str(t or "").strip()
        if s and s not in clean_terms:
            clean_terms.append(s)
    if not clean_terms:
        return []
    args: List[str] = ["grep", "-n", "-I", "-F"]
    if ignore_case:
        args.append("-i")
    args.append("--no-color")
    for t in clean_terms[:12]:
        args.extend(["-e", t])
    args.append(str(rev))
    if pathspecs:
        args.append("--")
        args.extend(pathspecs)
    try:
        out = run_git(repo_dir, args, timeout=timeout, max_output_chars=max_output_chars)
    except GitError:
        return []
    # 搜索 treeish 时输出前缀为 `<rev>:`（rev 可能是 tag/commit）
    return parse_grep_output(out, commit_prefix=str(rev))

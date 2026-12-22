# -*- coding: utf-8 -*-
"""知识库同步 / 入库 / 校验一体化工具（本地 KB ↔ 服务器 KB ↔ Qdrant）。

此前每次改 KB 都要手工拼命令（diff → scp → 单篇 upsert 或全量 rebuild → 双指针），
容易漏步；本脚本把整条链路收敛为可重复执行的子命令：

  python ai/scripts/kb_sync.py status               # 本地 vs 服务器 vs 向量库 三方对比
  python ai/scripts/kb_sync.py pull                 # 服务器独有文件（kb_supplement / sink_cards / 工单卡 / _meta）拉回本地
  python ai/scripts/kb_sync.py push --ingest        # 上传本地新增/变更文件 + 按篇增量入库（delete source_file → upsert）
  python ai/scripts/kb_sync.py push --ingest --all  # 全部文件重传 + 全部重建（会重嵌入，耗时长；慎用）
  python ai/scripts/kb_sync.py reingest --domain team   # 不改文件，仅按篇重建向量（切分/元数据改动后用）
  python ai/scripts/kb_sync.py verify               # 校验：服务器源文件 ↔ Qdrant source_file 覆盖 + 测试/生产指针一致
  python ai/scripts/kb_sync.py pointers [--sync]    # 查看 / 同步 测试&生产 active_*_collection 指针

约定：
- 单一真源：本地 `D:/Code/OpenRobotService_Data/kb`（含 kb_supplement / sink_cards / 工单卡 / _meta；
  首次运行 `pull` 把服务器独有文件拉回本地）。
- 服务器 KB：/data/apps/OpenRobotService-Data/kb（/data/apps/OpenRobotService_Data/kb 为软链）。
- 入库范围：team / company / industry 下的 `*.md`（含 team/kb_supplement）；sink_cards、
  ticket_resolutions_cards.jsonl、_meta 仅做文件同步，不入向量库。
- Qdrant 活跃集合由 app 的 ai/kb/active_{domain}_collection.txt 指定（运行时每次读取）。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Dict, Iterable, List, Set, Tuple

# ── 路径与连接默认值（可用命令行/环境变量覆盖）────────────────────────────
SSH_HOST = os.getenv("KB_SYNC_HOST", "usp-a@125.122.97.107")
SSH_PORT = os.getenv("KB_SYNC_PORT", "8802")
LOCAL_KB = Path(os.getenv("KB_SYNC_LOCAL_KB", r"D:/Code/OpenRobotService_Data/kb"))
REMOTE_KB = "/data/apps/OpenRobotService-Data/kb"
REMOTE_TEST_AI = "/data/apps/TestOpenRobotService/ai"
REMOTE_PROD_AI = "/data/apps/OpenRobotService/ai"
REMOTE_APP_ROOT = "/data/apps/OpenRobotService"
REMOTE_PYTHON = "/data/workspace/ai/bin/python"
REMOTE_BACKUP_DIR = "/home/usp-a"

INGEST_DOMAINS = ("team", "company", "industry")
SIDE_DIRS = ("sink_cards",)
SIDE_FILES = ("ticket_resolutions_cards.jsonl", "README.md")
META_DIR = "_meta"

_REMOTE_HASH_SCRIPT = r"""
import hashlib, json, sys
from pathlib import Path
kb = Path(sys.argv[1])
def skip(p: Path) -> bool:
    if ".bak" in p.name or p.name.endswith("~") or p.name.startswith("._"):
        return True
    return any(part.startswith("media_bak") or part == "_backup" for part in p.parts)
out = {}
for dom in ("team", "company", "industry"):
    d = kb / dom
    if d.is_dir():
        for p in d.rglob("*"):
            if p.is_file() and not skip(p):
                out[p.relative_to(kb).as_posix()] = hashlib.md5(p.read_bytes()).hexdigest()
for extra in ("sink_cards",):
    d = kb / extra
    if d.is_dir():
        for p in d.rglob("*.md"):
            out[p.relative_to(kb).as_posix()] = hashlib.md5(p.read_bytes()).hexdigest()
for f in ("ticket_resolutions_cards.jsonl", "README.md"):
    p = kb / f
    if p.is_file():
        out[f] = hashlib.md5(p.read_bytes()).hexdigest()
meta = kb / "_meta"
if meta.is_dir():
    for p in meta.rglob("*.json"):
        out[p.relative_to(kb).as_posix()] = hashlib.md5(p.read_bytes()).hexdigest()
print(json.dumps(out, ensure_ascii=False))
"""

_REMOTE_VERIFY_SCRIPT = r"""
import json, sys, urllib.request
from pathlib import Path
kb = Path(sys.argv[1]); test_root = Path(sys.argv[2]); prod_root = Path(sys.argv[3])
DOMAINS = ("team", "company", "industry", "dispatch")
def read_ptr(root, d):
    p = root / "kb" / f"active_{d}_collection.txt"
    try:
        return p.read_text(encoding="utf-8").strip()
    except Exception:
        return ""
ptr = {
    "test": {d: read_ptr(test_root, d) for d in DOMAINS},
    "prod": {d: read_ptr(prod_root, d) for d in DOMAINS},
}
def post(path, body):
    req = urllib.request.Request("http://127.0.0.1:6333" + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=60))
def scroll(col):
    off = None; points = 0; sources = {}; null_src = 0; subdom = {}
    while True:
        body = {"limit": 1000, "with_payload": ["source_file", "sub_domain"], "with_vector": False}
        if off: body["offset"] = off
        r = post(f"/collections/{col}/points/scroll", body)["result"]
        for p in r["points"]:
            points += 1
            pl = p.get("payload") or {}
            sf = pl.get("source_file")
            if sf:
                sources[sf] = sources.get(sf, 0) + 1
            else:
                null_src += 1
            sd = pl.get("sub_domain") or "-"
            subdom[sd] = subdom.get(sd, 0) + 1
        off = r.get("next_page_offset")
        if not off:
            break
    return points, sources, null_src, subdom
cols = {}
for dom in ("team", "company", "industry"):
    col = ptr["test"].get(dom) or ptr["prod"].get(dom)
    if not col:
        cols[dom] = {"error": "no pointer"}; continue
    try:
        points, sources, null_src, subdom = scroll(col)
        cols[dom] = {"collection": col, "points": points, "sources": sources,
                     "null_source": null_src, "sub_domains": subdom}
    except Exception as e:
        cols[dom] = {"collection": col, "error": f"{type(e).__name__}: {e}"}
print(json.dumps({"pointers": ptr, "collections": cols}, ensure_ascii=False))
"""


def _log(msg: str = ""):
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        print(msg.encode(enc, "replace").decode(enc, "replace"), flush=True)


def md5_file(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def _ssh_base(args: argparse.Namespace) -> List[str]:
    return ["ssh", "-p", str(args.port), "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", args.host]


def _scp_base(args: argparse.Namespace) -> List[str]:
    return ["scp", "-q", "-P", str(args.port), "-o", "ConnectTimeout=10", "-o", "BatchMode=yes"]


def run_ssh(args: argparse.Namespace, command: str, *, input_bytes: bytes | None = None,
            timeout: int = 120, check: bool = True) -> bytes:
    r = subprocess.run(_ssh_base(args) + [command], input=input_bytes,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if check and r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace")[:500]
        raise RuntimeError(f"ssh 失败(rc={r.returncode}): {command[:120]} :: {err}")
    return r.stdout


def run_remote_python(args: argparse.Namespace, script: str, script_args: Iterable[str],
                      *, input_bytes: bytes | None = None, timeout: int = 180) -> bytes:
    # 脚本经 stdin 传入：python3 - <args>；避免本地 Windows 引号转义问题
    cmd = "python3 - " + " ".join(f"'{a}'" for a in script_args)
    return run_ssh(args, cmd, input_bytes=script.encode("utf-8") + (input_bytes or b""), timeout=timeout)


def _is_skip_file(p: Path) -> bool:
    if ".bak" in p.name or p.name.endswith("~") or p.name.startswith("._"):
        return True
    return any(part.startswith("media_bak") or part == "_backup" for part in p.parts)


def collect_local_files(local_kb: Path) -> Dict[str, str]:
    """本地 KB 所有受管文件 → {kb 相对路径: md5}。

    domain 目录下全部文件（*.md + media 图片等资源）都纳入同步；.bak/备份目录跳过。
    """
    out: Dict[str, str] = {}
    for dom in INGEST_DOMAINS:
        d = local_kb / dom
        if d.is_dir():
            for p in sorted(d.rglob("*")):
                if p.is_file() and not _is_skip_file(p):
                    out[p.relative_to(local_kb).as_posix()] = md5_file(p)
    for extra in SIDE_DIRS:
        d = local_kb / extra
        if d.is_dir():
            for p in sorted(d.rglob("*.md")):
                out[p.relative_to(local_kb).as_posix()] = md5_file(p)
    for f in SIDE_FILES:
        p = local_kb / f
        if p.is_file():
            out[f] = md5_file(p)
    meta = local_kb / META_DIR
    if meta.is_dir():
        for p in sorted(meta.rglob("*.json")):
            out[p.relative_to(local_kb).as_posix()] = md5_file(p)
    return out


def collect_remote_files(args: argparse.Namespace) -> Dict[str, str]:
    raw = run_remote_python(args, _REMOTE_HASH_SCRIPT, [args.remote_kb], timeout=120)
    return json.loads(raw.decode("utf-8"))


def classify(local: Dict[str, str], remote: Dict[str, str]) -> Dict[str, List[str]]:
    """本地/服务器哈希表 → {local_only, changed, server_only, same} 排序列表。"""
    lk, rk = set(local), set(remote)
    return {
        "local_only": sorted(lk - rk),
        "changed": sorted(k for k in lk & rk if local[k] != remote[k]),
        "server_only": sorted(rk - lk),
        "same": sorted(k for k in lk & rk if local[k] == remote[k]),
    }


def is_ingest_file(rel: str) -> bool:
    return rel.endswith(".md") and rel.split("/", 1)[0] in INGEST_DOMAINS


def _remote_tar_download(args: argparse.Namespace, rels: List[str], timeout: int = 300) -> bytes:
    if not rels:
        return b""
    list_text = ("\n".join(rels) + "\n").encode("utf-8")
    run_ssh(args, "cat > /tmp/kb_sync_list.txt", input_bytes=list_text, timeout=30)
    cmd = (f"cd '{args.remote_kb}' && tar czf - -T /tmp/kb_sync_list.txt 2>/dev/null "
           f"&& rm -f /tmp/kb_sync_list.txt")
    return run_ssh(args, cmd, timeout=timeout)


def _safe_extract(tar_bytes: bytes, dest: Path, names_filter: Set[str] | None = None) -> List[str]:
    """把 tar.gz 字节安全解包到 dest（拒绝绝对路径/..），返回解包的文件相对路径。"""
    written: List[str] = []
    dest_resolved = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            name = m.name
            while name.startswith("./"):
                name = name[2:]
            if not name or name.startswith("/") or ".." in Path(name).parts:
                raise RuntimeError(f"非法 tar 路径: {m.name}")
            if names_filter is not None and name not in names_filter:
                continue
            target = (dest / name).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError:
                raise RuntimeError(f"非法 tar 路径: {m.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            f = tf.extractfile(m)
            if f is None:
                continue
            target.write_bytes(f.read())
            written.append(name)
    return written


def _tar_local_files(local_kb: Path, rels: List[str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel in rels:
            p = local_kb / rel
            if p.is_file():
                tf.add(str(p), arcname=rel, recursive=False)
    return buf.getvalue()


def _backup_local(local_kb: Path, rels: List[str], tag: str) -> int:
    bak_root = local_kb / "_backup" / f"{tag}_{time.strftime('%Y%m%d_%H%M%S')}"
    n = 0
    for rel in rels:
        src = local_kb / rel
        if not src.is_file():
            continue
        dst = bak_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
        n += 1
    return n


# ─────────────────────────── 子命令 ───────────────────────────


def cmd_status(args: argparse.Namespace) -> int:
    local = collect_local_files(args.local_kb)
    remote = collect_remote_files(args)
    d = classify(local, remote)
    _log(f"本地文件 {len(local)} 篇 | 服务器文件 {len(remote)} 篇")
    _log(f"  一致 {len(d['same'])} | 待上传(新增 {len(d['local_only'])} / 变更 {len(d['changed'])}) | "
         f"服务器独有(待拉回) {len(d['server_only'])}")
    if d["local_only"]:
        _log("  [本地新增] " + ", ".join(d["local_only"][:8]) + (" ..." if len(d["local_only"]) > 8 else ""))
    if d["changed"]:
        _log("  [本地变更] " + ", ".join(d["changed"][:8]) + (" ..." if len(d["changed"]) > 8 else ""))
    if d["server_only"]:
        _log("  [服务器独有] " + ", ".join(d["server_only"][:8]) + (" ..." if len(d["server_only"]) > 8 else ""))
    if not args.quick:
        rc = _verify_impl(args, show_files=True)
        if rc:
            return rc
    if args.dry_run:
        return 0
    return 0 if not (d["local_only"] or d["changed"] or d["server_only"]) else 2


def cmd_pull(args: argparse.Namespace) -> int:
    local = collect_local_files(args.local_kb)
    remote = collect_remote_files(args)
    d = classify(local, remote)
    # 服务器独有文件 + 服务器内容与本地不同的文件（--force-server 时覆盖本地）
    to_pull: List[str] = list(d["server_only"])
    if args.force_server:
        to_pull += [k for k in d["changed"]]
    # 另外允许按 glob/前缀过滤（如只拉 team/kb_supplement）
    if args.prefix:
        prefixes = tuple(args.prefix)
        to_pull = [r for r in to_pull if r.startswith(prefixes)]
    if not to_pull:
        _log("无需拉取：本地已是最新")
        return 0
    _log(f"待拉取 {len(to_pull)} 个文件: " + json.dumps(to_pull[:10], ensure_ascii=False))
    if args.dry_run:
        return 0
    # 若将覆盖本地已有文件，先备份
    overwritten = [r for r in to_pull if (args.local_kb / r).exists()]
    if overwritten:
        n = _backup_local(args.local_kb, overwritten, "pull_backup")
        _log(f"覆盖前已备份 {n} 个本地文件到 {args.local_kb / '_backup'}")
    tar_bytes = _remote_tar_download(args, to_pull)
    written = _safe_extract(tar_bytes, args.local_kb, set(to_pull))
    missing = sorted(set(to_pull) - set(written))
    _log(f"拉取完成 {len(written)}/{len(to_pull)} 个")
    if missing:
        _log("  [缺失] " + ", ".join(missing[:10]))
        return 1
    return 0


def _upload_remote_ingest_script(args: argparse.Namespace) -> str:
    here = Path(__file__).resolve().parent
    src = here / "kb_sync_ingest_remote.py"
    if not src.is_file():
        raise RuntimeError(f"缺少远端入库脚本: {src}")
    run_ssh(args, "cat > /tmp/kb_sync_ingest_remote.py", input_bytes=src.read_bytes(), timeout=60)
    return "/tmp/kb_sync_ingest_remote.py"


def _run_remote_ingest(args: argparse.Namespace, ingest_rels: List[str], timeout: int = 1800) -> int:
    if not ingest_rels:
        return 0
    ingest_rels = [r for r in ingest_rels if is_ingest_file(r)]
    if not ingest_rels:
        return 0
    remote_script = _upload_remote_ingest_script(args)
    list_text = ("\n".join(ingest_rels) + "\n").encode("utf-8")
    run_ssh(args, "cat > /tmp/kb_sync_ingest_list.txt", input_bytes=list_text, timeout=30)
    cmd = (f"cd '{args.app_root}' && HF_HUB_OFFLINE=1 PYTHONPATH='{args.app_root}' "
           f"{args.remote_python} {remote_script} /tmp/kb_sync_ingest_list.txt "
           f"'{args.remote_kb}'")
    _log(f"远程增量入库 {len(ingest_rels)} 个文件 …（长任务，请等待）")
    r = subprocess.run(_ssh_base(args) + [cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout)
    out = r.stdout.decode("utf-8", "replace")
    err = r.stderr.decode("utf-8", "replace")
    for ln in out.splitlines()[-60:]:
        if "Loading weights" in ln or "it/s]" in ln:
            continue
        _log("  " + ln)
    if r.returncode != 0:
        _log("  [ERR] 远程入库失败: " + err[-800:])
    return r.returncode


def cmd_push(args: argparse.Namespace) -> int:
    local = collect_local_files(args.local_kb)
    remote = collect_remote_files(args)
    d = classify(local, remote)
    if args.all:
        to_upload = sorted(local.keys())
    else:
        to_upload = sorted(d["local_only"] + d["changed"])
    if args.files:
        wanted = set(args.files)
        to_upload = sorted(k for k in local if k in wanted or any(k.endswith("/" + w) for w in wanted))
    ingest_rels = [r for r in to_upload if is_ingest_file(r)]
    _log(f"待上传 {len(to_upload)} 个文件（其中需入库 {len(ingest_rels)} 个）")
    if not to_upload:
        _log("没有需要上传的变更")
        return 0
    if args.dry_run:
        _log("dry-run：只列出，不执行。示例: " + json.dumps(to_upload[:10], ensure_ascii=False))
        return 0
    # 记录将被覆盖的远程文件，在服务器侧打包备份
    overwrite = [r for r in to_upload if r in remote]
    if overwrite:
        backup_name = f"{args.backup_dir}/kb_sync_backup_{time.strftime('%Y%m%d_%H%M%S')}.tar.gz"
        run_ssh(args, "cat > /tmp/kb_sync_backup_list.txt",
                input_bytes=("\n".join(overwrite) + "\n").encode("utf-8"), timeout=30)
        run_ssh(args, f"cd '{args.remote_kb}' && tar czf '{backup_name}' -T /tmp/kb_sync_backup_list.txt "
                      f"--ignore-failed-read 2>/dev/null; rm -f /tmp/kb_sync_backup_list.txt", timeout=120)
        _log(f"服务器原文件已备份: {backup_name}（{len(overwrite)} 个）")
    tar_bytes = _tar_local_files(args.local_kb, to_upload)
    run_ssh(args, "cat > /tmp/kb_sync_push.tar.gz", input_bytes=tar_bytes, timeout=120)
    run_ssh(args, f"cd '{args.remote_kb}' && tar xzf /tmp/kb_sync_push.tar.gz && rm -f /tmp/kb_sync_push.tar.gz",
            timeout=120)
    _log(f"上传完成 {len(to_upload)} 个文件 → {args.remote_kb}")
    rc = 0
    if args.ingest:
        rc = _run_remote_ingest(args, ingest_rels, timeout=args.timeout)
        if rc:
            return rc
    if not args.no_verify:
        _log("--- 上传/入库后校验 ---")
        vrc = _verify_impl(args, show_files=False)
        if vrc:
            _log(f"[WARN] 校验仍有差异（rc={vrc}），请运行 status/verify 查看明细")
    return rc


def cmd_reingest(args: argparse.Namespace) -> int:
    remote = collect_remote_files(args)
    domains = set(args.domain or INGEST_DOMAINS)
    if "all" in domains:
        domains = set(INGEST_DOMAINS)
    rels = sorted(r for r in remote if r.endswith(".md") and r.split("/", 1)[0] in domains)
    if args.files:
        rels = [r for r in rels if r in set(args.files) or any(r.endswith("/" + f) for f in args.files)]
    _log(f"重新入库 {len(rels)} 个文件（域: {sorted(domains)}）")
    if args.dry_run:
        return 0
    return _run_remote_ingest(args, rels, timeout=args.timeout)


def _verify_impl(args: argparse.Namespace, *, show_files: bool = False) -> int:
    raw = run_remote_python(args, _REMOTE_VERIFY_SCRIPT, [args.remote_kb, args.test_ai, args.prod_ai],
                            timeout=180)
    data = json.loads(raw.decode("utf-8"))
    ptr = data["pointers"]
    bad = False
    for dom in ("team", "company", "industry"):
        if ptr["test"].get(dom) != ptr["prod"].get(dom):
            _log(f"[ERR] 指针不一致 {dom}: test={ptr['test'].get(dom)!r} prod={ptr['prod'].get(dom)!r}")
            bad = True
        else:
            _log(f"[指针] {dom}: {ptr['test'].get(dom) or '(空)'}（test/prod 一致）")
    # 服务器源文件
    remote = collect_remote_files(args)
    for dom in ("team", "company", "industry"):
        info = data["collections"].get(dom) or {}
        if info.get("error"):
            _log(f"[ERR] {dom} 集合读取失败: {info['error']}")
            bad = True
            continue
        expected = {r.split("/", 1)[1]: True for r in remote
                    if r.startswith(dom + "/") and r.endswith(".md")}
        got = set(info.get("sources", {}).keys())
        missing = sorted(set(expected) - got)
        stale = sorted(got - set(expected))
        null_src = info.get("null_source", 0)
        _log(f"[覆盖] {dom}: 集合 {info['collection']} 点数 {info['points']} | "
             f"源文件 {len(expected)} | Qdrant source_file {len(got)} | 缺 {len(missing)} | 多 {len(stale)}"
             + (f" | 无 source_file 点 {null_src}" if null_src else ""))
        if missing:
            bad = True
            _log("  [Qdrant 缺失] " + ", ".join(missing[:12]))
        if stale:
            bad = True
            _log("  [Qdrant 多出] " + ", ".join(stale[:12]))
        if show_files and not (missing or stale):
            pass
    if bad:
        _log("校验未通过")
        return 1
    _log("校验通过 ✓")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    return _verify_impl(args, show_files=True)


def cmd_pointers(args: argparse.Namespace) -> int:
    script = r"""
import json, sys
from pathlib import Path
doms = ("team", "company", "industry", "dispatch", "faq", "platform_faq", "translation", "troubleshooting", "cheduan", "cheduan_manual", "task_resolutions", "dispatch_history")
roots = {"test": Path(sys.argv[1]), "prod": Path(sys.argv[2])}
out = {}
for name, root in roots.items():
    out[name] = {}
    for d in doms:
        p = root / "kb" / f"active_{d}_collection.txt"
        if p.is_file():
            out[name][d] = p.read_text(encoding="utf-8").strip()
print(json.dumps(out, ensure_ascii=False))
"""
    raw = run_remote_python(args, script, [args.test_ai, args.prod_ai], timeout=60)
    data = json.loads(raw.decode("utf-8"))
    for dom in sorted(set(data["test"]) | set(data["prod"])):
        t, p = data["test"].get(dom, ""), data["prod"].get(dom, "")
        mark = "  ← 不一致" if t != p else ""
        _log(f"  {dom:18s} test={t or '-'} prod={p or '-'}{mark}")
    if args.sync:
        for dom in INGEST_DOMAINS:
            t = data["test"].get(dom, "")
            p = data["prod"].get(dom, "")
            if t and t != p:
                cmd = (f"cp -p '{args.prod_ai}/kb/active_{dom}_collection.txt' "
                       f"'{args.prod_ai}/kb/active_{dom}_collection.txt.bak-$(date +%Y%m%d%H%M%S)' 2>/dev/null; "
                       f"cp '{args.test_ai}/kb/active_{dom}_collection.txt' '{args.prod_ai}/kb/active_{dom}_collection.txt'")
                run_ssh(args, cmd, timeout=30)
                _log(f"  [已同步] {dom}: prod {p!r} → {t!r}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="KB 同步/入库/校验一体化工具")
    ap.add_argument("--host", default=SSH_HOST)
    ap.add_argument("--port", default=SSH_PORT)
    ap.add_argument("--local-kb", type=Path, default=LOCAL_KB)
    ap.add_argument("--remote-kb", default=REMOTE_KB)
    ap.add_argument("--test-ai", default=REMOTE_TEST_AI)
    ap.add_argument("--prod-ai", default=REMOTE_PROD_AI)
    ap.add_argument("--app-root", default=REMOTE_APP_ROOT)
    ap.add_argument("--remote-python", default=REMOTE_PYTHON)
    ap.add_argument("--backup-dir", default=REMOTE_BACKUP_DIR)
    ap.add_argument("--timeout", type=int, default=1800, help="远程入库超时秒数")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("status", help="本地 vs 服务器 vs 向量库对比")
    p.add_argument("--quick", action="store_true", help="跳过向量库校验")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("pull", help="把服务器独有文件拉回本地")
    p.add_argument("--prefix", action="append", default=[], help="只拉指定前缀（可多次），如 team/kb_supplement")
    p.add_argument("--force-server", action="store_true", help="服务器与本地不同的文件也以服务器为准覆盖本地")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_pull)

    p = sub.add_parser("push", help="上传本地变更文件并可选增量入库")
    p.add_argument("--ingest", action="store_true", help="上传后对变更的 md 按篇增量入库")
    p.add_argument("--all", action="store_true", help="上传全部本地文件（通常配合 --ingest 做全量重建）")
    p.add_argument("--files", nargs="*", default=[], help="只处理指定文件（完整相对路径或文件名）")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-verify", action="store_true")
    p.set_defaults(func=cmd_push)

    p = sub.add_parser("reingest", help="不改文件，仅按篇重建向量（重新切分/补元数据后用）")
    p.add_argument("--domain", action="append", choices=list(INGEST_DOMAINS) + ["all"], default=[])
    p.add_argument("--files", nargs="*", default=[])
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_reingest)

    p = sub.add_parser("verify", help="校验覆盖与指针一致")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("pointers", help="查看/同步 测试&生产指针")
    p.add_argument("--sync", action="store_true", help="以 test 为准同步到 prod（原文件备份 .bak-时间戳）")
    p.set_defaults(func=cmd_pointers)
    return ap


def main(argv: List[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = build_parser()
    args = ap.parse_args(argv)
    if hasattr(args, "local_kb"):
        args.local_kb = Path(args.local_kb)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""USP 日志只读抽取（在目标机执行，仅标准库，Python 3.8+）。

按「时间窗 × 车号 / 任务号」从平台日志里筛出命中条目，只回传命中部分，不整包搬运。
全程只读：不写、不删、不截断源文件，不在目标机落盘任何结果。

两种模式：
  窗口模式  --start "YYYY-MM-DD HH:MM[:SS]" --end "..." [--vehicle V ...] [--task T ...] [--sources a,b]
  快照模式  --snapshot-at "YYYY-MM-DD HH:MM[:SS]" --vehicle V [--lookback-min 10]
            还原「出事那一刻」车辆的状态（最近一条车态消息），不依赖当前接口。
  最新模式  --latest [--sources ...] [--vehicle/--task/--keyword ...]
            不需要时间点：每个服务（来源组）最新一个日志文件的末尾，给出最后一行日志与最后命中的时间。
            窗口模式可加 --keyword（子串、不分大小写，多个为或）与 --anchor（报告时间点前后最近一次命中）。
  盘点模式  --discover
            只读列出 USP 下各模块的日志文件、时间戳格式（bare / bracket / none）与首尾时间，
            并核对 supervisor 登记情况。真实现场的平台清单以它的结果为准。

来源：除固定清单外，可用 mod:<模块名> 指向任意发现的模块，discovered 表示全部模块。
选择器（车号 / 任务号）不在来源层面跳过：每个来源照常扫描，命中为 0 的来源列在 zero_selector_hits 中。

已知限制：
  - 无时间戳的文件（如 supervisor 的 *.err.log，内容形如 DEBUG:basic.logger...）无法按窗口过滤，
    会被跳过并在结果 untimestamped_files 中列出，不会整文件读取。
  - socket 单行可达 2MB，全量扫描 IO 约 100MB/s 量级，只能窄窗口使用，因此不在默认来源里。

时间按运行环境本地时区（USP 容器为 CST，与日志一致）。
输出：单个 JSON 对象到 stdout，ensure_ascii 以便经 SSH / docker exec 稳定传输。
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta

BASE_LOG = "/home/ubuntu/usp/base/src/log"
USP = "/home/ubuntu/usp"
ALGO_ROOT = "/usp_algorithm_logs"
SUPERVISOR_LOG = "/var/log/supervisor"
ZSTD = shutil.which("zstd") or "/opt/miniconda/bin/zstd"

TS_FMT = "%Y-%m-%d %H:%M:%S"
# 时间戳两种写法：裸时间（base/device/storage/algo…）与方括号（taskflow、monitor 的 [2026-11-30 11:05:48]）
ANSI_PREFIX = r"(?:\x1b\[[0-9;]*m)*"  # supervisor 的 err.log 行首带颜色码（ESC[32m…），不剥掉就判成无时间戳
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
TS_RE = re.compile(r"^" + ANSI_PREFIX + r"\[?(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_TS_LINE_B = re.compile(rb"^(?:\x1b\[[0-9;]*m)*\[?(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", re.M)
SOCKET_SLOT_RE = re.compile(r"socket\.debug\.log\.(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})(\.zst)?$")
ALGO_FILE_GLOB = "debug_logs.log*"
SOCKET_SLOT_SECONDS = 300
SOCKET_SLOT_SLACK = 120  # 段名是近似起点，实测内容会越过 5 分钟（22-07 段写到 22:12:21）

ENTRY_CHAR_CAP = 1500          # 单条最长保留字符，超出截断（socket 单条可达数 KB）
DEFAULT_MAX_BYTES = 1_500_000  # 单次回传上限，按来源均分
DEFAULT_MAX_HITS_PER_FILE = 5000
GAP_PREFIX = "…[此处省略中间 "  # 缺口标记的统一前缀：回传条目里据此区分「真命中」与「省略说明」
DEFAULT_TIME_BUDGET_S = 90.0  # 远端单次执行的扫描时间预算，超出的文件列入 unscanned_files

# 默认排除的高频噪声（--raw 可关闭）。它们每秒/每轮重复刷屏，与具体车的排查基本无关，
# 但不排除会把窗口撑满。若排查需要，可改用 --raw 或 --exclude 自定义。
DEFAULT_EXCLUDES = [
    r"refreshRobotStates",               # base 每秒把全车状态打给算法层，载荷含所有车，无关车也会误命中
    r"robot can't do processing task",   # 调度循环刷屏，信息量低
]

# 来源名 → (目录, 文件 glob 列表)。algo / socket 另行处理。
STATIC_SOURCES = {
    "base.task": (BASE_LOG, ["task.debug.log*"]),
    "base.robot": (BASE_LOG, ["robot.debug.log*"]),
    "base.web": (BASE_LOG, ["web.debug.log*"]),
    "base.mqtt": (BASE_LOG, ["mqtt.debug.log*", "mqtt.log*"]),
    "device": (USP + "/devicePlatform/logs", ["*.log*"]),
    "storage": (USP + "/storagePlatform/logs", ["*.log*"]),
    "taskflow": (USP + "/taskFlowPlatform/logs", ["*.log*"]),
    "map": (USP + "/mapPlatform/src/log", ["*.log*"]),
    "monitor": (USP + "/monitorPlatform/logs", ["*.log*"]),
    "robot_adapter": (USP + "/robotAdapter/src/log", ["*.log*"]),
    "data_analysis": (USP + "/dataAnalysisPlatform/src/log", ["*.log*"]),
    "simulator_platform": (USP + "/simulatorPlatform/logs", ["log*"]),
    # 仿真器（agv-NNNN）：只在仿真环境有意义，all 里也包含，但时间窗外的旧文件会被 mtime 过滤掉
    "simulator": (USP + "/simulator/src/log", ["*.log*"]),
    "stderr": (SUPERVISOR_LOG, ["*.err.log*"]),
}
SOCKET = "base.socket"
DEFAULT_SOURCES = "base.task,base.robot,base.mqtt,algo"
# all 不含 base.socket：单行可达 2MB、单段 1.3G，必须显式点名
ALL_SOURCES = list(STATIC_SOURCES) + ["algo"]


# ───────────────────────── 自动发现（真实现场平台不固定，不能只靠写死的清单） ─────────────────────────

SUPERVISOR_CONF_DIR = "/etc/supervisor/conf.d"
MODULE_LOG_SUBDIRS = ("logs", "src/log", "log")
SKIP_LOG_SUFFIXES = (".idx", ".lock", ".pid", ".tmp")


def discover_modules(root: str = USP) -> dict:
    """{模块名: [日志目录...]}。模块 = root 下含 logs/ 或 src/log/ 或 log/ 的子目录。

    排除 venv、*_bak 这类非运行目录。只做目录探测，不读文件内容。
    """
    mods: dict = {}
    if not os.path.isdir(root):
        return mods
    for d in sorted(glob.glob(os.path.join(root, "*"))):
        name = os.path.basename(d)
        if not os.path.isdir(d) or name.startswith("."):
            continue
        dirs = [os.path.join(d, sub) for sub in MODULE_LOG_SUBDIRS if os.path.isdir(os.path.join(d, sub))]
        if dirs:
            mods[name] = dirs
    return mods


def supervisor_programs(conf_dir: str = SUPERVISOR_CONF_DIR) -> list:
    """supervisor 里登记的程序名与 directory，用来核对「模块是否真的在跑」。"""
    out: list = []
    if not os.path.isdir(conf_dir):
        return out
    for conf in sorted(glob.glob(os.path.join(conf_dir, "*.conf"))):
        try:
            text = open(conf, "r", encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        prog = None
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("[program:"):
                prog = s[len("[program:"):].rstrip("]")
                out.append({"program": prog, "directory": None, "conf": os.path.basename(conf)})
            elif prog and s.startswith("directory=") and out:
                out[-1]["directory"] = s.split("=", 1)[1].strip()
    return out


UNSUPPORTED_COMPRESSED = (".gz", ".bz2", ".xz", ".zip", ".tar")


def _program_in_module(prog: dict, mod: str) -> bool:
    """supervisor 程序的 directory 路径组件里含模块名。simulator 不会误匹配 simulatorPlatform。"""
    d = prog.get("directory")
    return bool(d) and mod in d.rstrip("/").split("/")


def supervised_modules(root: str = USP, conf_dir: str = SUPERVISOR_CONF_DIR) -> list:
    """在运行（被 supervisor 登记）的模块。备份目录（base-bak、*_back 等）不在其中。

    supervisor 没配置时退回全部模块，避免在没有 supervisor 的现场什么都选不到。
    """
    mods = discover_modules(root)
    progs = supervisor_programs(conf_dir)
    sup = [m for m in mods if any(_program_in_module(p, m) for p in progs)]
    return sup or list(mods)


def discover_archives(archive_root: str = USP + "/log_archive") -> dict:
    """历史归档概况：{模块: {count, oldest, newest, total_bytes, latest_file}}。只看文件名和大小，不解压。

    归档是整目录打包（如 base_20261201_020000.tar.gz，约 1.2GB），在线日志轮转掉之后，
    更早的窗口数据只可能在这里。日期取文件名里的 8 位日期。
    """
    out: dict = {}
    if not os.path.isdir(archive_root):
        return out
    for d in sorted(glob.glob(os.path.join(archive_root, "*"))):
        if not os.path.isdir(d):
            continue
        rows = []
        for p in glob.glob(os.path.join(d, "*")):
            m = re.search(r"_(\d{8})", os.path.basename(p))
            if m and os.path.isfile(p):
                rows.append((m.group(1), p, os.path.getsize(p)))
        if rows:
            rows.sort()
            out[os.path.basename(d)] = {
                "count": len(rows),
                "oldest": rows[0][0],
                "newest": rows[-1][0],
                "total_bytes": sum(r[2] for r in rows),
                "latest_file": rows[-1][1],
            }
    return out


def archive_for(module: str, end: str, archive_root: str = USP + "/log_archive") -> dict:
    """窗口之后最近的一份归档（取文件名日期 ≥ 窗口结束日；没有就取最新的）。

    只给指路，不解压：归档是 GB 级 tar.gz，且归档内容的时间范围未验证，需人工或另行处理。
    """
    if not module:
        return {}
    rows = []
    for p in glob.glob(os.path.join(archive_root, module, "*")):
        m = re.search(r"_(\d{8})", os.path.basename(p))
        if m and os.path.isfile(p):
            rows.append((m.group(1), p, os.path.getsize(p)))
    if not rows:
        return {}
    rows.sort()
    day = end[:10].replace("-", "")
    pick = next((r for r in rows if r[0] >= day), None)
    if pick is None:  # 窗口比所有归档都新：归档不可能包含它，不指路（否则「最近窗口」也会被误导去翻归档）
        return {}
    return {"module": module, "archive": pick[1], "archive_date": pick[0], "size": pick[2]}


def module_of_source(name: str) -> str:
    """来源名 → 模块名（对应 log_archive 下的子目录）。"""
    if name.startswith("base."):
        return "base"
    if name == "algo" or name.startswith("algo:"):
        return "algo"
    if name.startswith("mod:"):
        return name.split(":", 1)[1]
    if name in STATIC_SOURCES:
        rel = os.path.relpath(STATIC_SOURCES[name][0], USP).replace(os.sep, "/")
        return rel.split("/")[0]
    return ""


def detect_ts_format(path: str) -> dict:
    """探测文件的时间戳写法，并取首尾时间。只读开头与末尾各 64KB。压缩文件不探测。"""
    info = {"ts_format": "none", "first_ts": None, "last_ts": None}
    if path.endswith(".zst") or path.endswith(UNSUPPORTED_COMPRESSED):
        info["ts_format"] = "compressed"
        return info
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(65536)
            tail = b""
            if size > 65536:
                f.seek(max(0, size - 65536))
                tail = f.read(65536)
    except OSError:
        return info
    m = _TS_LINE_B.search(head)
    if m:
        first_line = head[m.start():m.start() + 40].split(b"\n", 1)[0]
        info["ts_format"] = "bracket" if first_line.startswith(b"[") else "bare"
        info["first_ts"] = m.group(1).decode()
    tails = _TS_LINE_B.findall(tail or head)
    if tails:
        info["last_ts"] = tails[-1].decode()
    return info


def discover_inventory(root: str = USP, conf_dir: str = SUPERVISOR_CONF_DIR, max_files: int = 60) -> dict:
    """平台清单：每个模块的日志文件、时间戳格式、首尾时间，以及 supervisor 是否登记了该模块。"""
    progs = supervisor_programs(conf_dir)
    dirs_by_mod = discover_modules(root)
    modules = []
    for mod, dirs in dirs_by_mod.items():
        # 真实现场单个模块可有数千文件（base 2311 个）：先只 stat，按 mtime 取最新的 max_files 个再探测
        rows = []
        for d in dirs:
            for p in glob.glob(os.path.join(d, "*")):
                if not os.path.isfile(p) or p.endswith(SKIP_LOG_SUFFIXES):
                    continue
                st = os.stat(p)
                rows.append((st.st_mtime, st.st_size, p))
        rows.sort(reverse=True)
        files = []
        for mt, size, p in rows[:max_files]:
            row = {"file": p, "size": size, "mtime": fmt_epoch(mt)}
            row.update(detect_ts_format(p))
            files.append(row)
        supervised = [x["program"] for x in progs if _program_in_module(x, mod)]
        modules.append({
            "module": mod,
            "log_dirs": dirs,
            "supervised_programs": supervised,
            "supervised": bool(supervised),
            "file_count": len(rows),
            "newest_mtime": fmt_epoch(rows[0][0]) if rows else None,
            "ts_formats": sorted({f["ts_format"] for f in files}),  # 仅统计已列出（最新）的文件
            "files": files,
        })
    mapped = {p for m in modules for p in m["supervised_programs"]}
    return {"ok": True, "mode": "discover", "root": root,
            "supervisor_programs": [p["program"] for p in progs],
            "unmapped_programs": [p["program"] for p in progs if p["program"] not in mapped],
            "archives": discover_archives(os.path.join(root, "log_archive")),
            "modules": modules}


# ───────────────────────── 时间 ─────────────────────────

def norm_ts(s: str, is_end: bool = False) -> str:
    """规整为 'YYYY-MM-DD HH:MM:SS'。只给到分钟时，结束端取 :59，开始端取 :00。"""
    text = (s or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt.endswith("%M") and is_end:
            dt = dt.replace(second=59)
        return dt.strftime(TS_FMT)
    raise ValueError(f"时间格式不对（需要 YYYY-MM-DD HH:MM[:SS]）: {s!r}")


def to_epoch(ts: str) -> float:
    return time.mktime(datetime.strptime(ts, TS_FMT).timetuple())


def fmt_epoch(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime(TS_FMT)


# ───────────────────────── 来源与文件 ─────────────────────────

def plan_sources(requested: str) -> list:
    names: list = []
    for raw in (requested or "").split(","):
        r = raw.strip()
        if not r:
            continue
        if r == "all":
            names += ALL_SOURCES
        elif r == "discovered":
            # 自动发现的全部模块（真实现场的平台清单以 --discover 结果为准），base 已有专用来源，不重复
            names += [f"mod:{m}" for m in supervised_modules() if m != "base"]
        elif r == "algo" or r.startswith("algo:") or r == SOCKET or r in STATIC_SOURCES:
            names.append(r)
        elif r.startswith("mod:") and len(r) > 4:
            names.append(r)  # 任意模块，按 discover 发现的日志目录取；目录不存在时记入 missing_sources
        else:
            raise ValueError(
                f"未知来源: {r}（可选: {', '.join(list(STATIC_SOURCES) + ['algo', SOCKET, 'all', 'discovered', 'mod:<模块名>'])}）")
    seen, out = set(), []
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def algo_dirs(prefix_filter: str = "") -> list:
    """[(服务前缀, 目录)]。prefix_filter 支持精确或 '前缀-' 开头匹配（TMS 不会误吃 TMS-MAP 以外的东西）。"""
    out = []
    for d in sorted(glob.glob(os.path.join(ALGO_ROOT, "*-USPA-LOGS-*"))):
        if not os.path.isdir(d):
            continue
        prefix = os.path.basename(d).split("-USPA-LOGS-")[0]
        if prefix_filter:
            f = prefix_filter.upper()
            p = prefix.upper()
            if not (p == f or p.startswith(f + "-")):
                continue
        out.append((prefix, d))
    return out


def candidate_files(name: str) -> list:
    """[(来源标签, 路径)]，尚未按时间筛选。"""
    if name == "algo":
        return [("algo", p) for _, d in algo_dirs()
                for p in glob.glob(os.path.join(d, ALGO_FILE_GLOB))]
    if name.startswith("algo:"):
        return [(name, p) for _, d in algo_dirs(name.split(":", 1)[1])
                for p in glob.glob(os.path.join(d, ALGO_FILE_GLOB))]
    if name == SOCKET:
        return [(name, p) for p in glob.glob(os.path.join(BASE_LOG, "socket.debug.log*"))]
    if name.startswith("mod:"):
        out = []
        for d in discover_modules().get(name.split(":", 1)[1], []):
            out += [(name, p) for p in glob.glob(os.path.join(d, "*"))]
        return [(lbl, p) for lbl, p in out if os.path.isfile(p) and not p.endswith(SKIP_LOG_SUFFIXES)]
    folder, pats = STATIC_SOURCES[name]
    out = []
    for pat in pats:
        out += [(name, p) for p in glob.glob(os.path.join(folder, pat))]
    return out


def select_files(cands: list, start_epoch: float, end_epoch: float) -> list:
    """按时间挑文件，返回 [(mtime, 标签, 路径)] 按 mtime 升序。

    - 普通轮转文件：mtime 是最后写入时间，早于窗口起点的文件不可能含窗口内的行，直接跳过。
    - socket 分段：文件名即段起点，按名字判断段是否与窗口相交（留余量），不读内容。
    - 压缩过程中同一段会同时存在原始文件与 .zst，只取原始文件，避免重复计数。
    """
    chosen = []
    raw_names = {os.path.basename(p) for _, p in cands}
    for label, path in cands:
        fn = os.path.basename(path)
        if fn.endswith((".idx", ".lock", ".tmp")) or not os.path.isfile(path):
            continue
        if fn.endswith(".zst") and fn[:-4] in raw_names:
            continue
        m = SOCKET_SLOT_RE.search(fn)
        if m:
            seg = datetime.strptime(f"{m.group(1)} {m.group(2)}:{m.group(3)}", "%Y-%m-%d %H:%M").timestamp()
            if seg + SOCKET_SLOT_SECONDS + SOCKET_SLOT_SLACK < start_epoch or seg > end_epoch:
                continue
        elif os.path.getmtime(path) < start_epoch:
            continue
        chosen.append((os.path.getmtime(path), label, path))
    chosen.sort()
    return chosen


def has_timestamp(path: str) -> bool:
    """前 64KB 内有时间戳行即视为带时间戳。压缩文件不探测，视为带时间戳。"""
    if path.endswith(".zst"):
        return True
    with open(path, "rb") as f:
        head = f.read(65536)
    return _TS_LINE_B.search(head) is not None


# ───────────────────────── 扫描 ─────────────────────────

def _open(path: str):
    """二进制打开（便于按字节定位）；zst 用 zstd 流式解压，不可定位。"""
    if path.endswith(".zst"):
        proc = subprocess.Popen([ZSTD, "-dc", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return proc.stdout, proc
    return open(path, "rb"), None


def _seek_to_start(fh, size: int, start: str) -> None:
    """二分定位到窗口起点附近，跳过窗口前的大段内容。

    前提：日志按时间单调递增（各平台都是按写入顺序追加）。
    不变式：lo 处的行时间戳 < start（或 lo=0），边界在 (lo, hi] 内。
    定位误差在 1MB 以内，扫描阶段仍按条目时间过滤，所以误差不影响结果，只影响读取量。
    遇到无法判断方向的情况（1MB 内无时间戳、分界落在 hi 之外）即停止二分，从 lo 顺序扫。
    """
    lo, hi = 0, size
    while hi - lo > 1 << 20:
        mid = (lo + hi) // 2
        fh.seek(mid)
        fh.readline()  # 丢弃半行，此后的位置一定是行首
        base = fh.tell()
        m = _TS_LINE_B.search(fh.read(1 << 20))
        if m is None:
            break
        pos = base + m.start()
        if m.group(1).decode() < start:
            lo = min(pos, hi)
        elif pos >= hi:
            break
        else:
            hi = pos
    fh.seek(lo)


INLINE_TS_B = re.compile(rb"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
INLINE_TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def has_inline_timestamp(path: str) -> bool:
    """无行首时间戳的文件：前 64KB 内任一位置有完整时间即视为可按行内时间过滤。"""
    with open(path, "rb") as f:
        head = f.read(65536)
    return INLINE_TS_B.search(head) is not None


def scan_inline(path: str, start: str, end: str, matchers: list, excludes: list, max_hits: int,
                deadline: float = 0.0, must: list = None, anchor: str = None):
    """无行首时间戳的文件（如 main.err.log 里 DEBUG 行与带时间的报错行混排）：只取「行内带时间、且落在窗口内」的行。

    一行一条，不做续行归属（续行没有时间，无从判断属于哪条）。没有时间的行直接跳过，不假装读过。
    返回 (hits, info)，结构与 scan_file 一致。
    """
    head_n = max(1, max_hits // 2)
    head: list = []
    tail = collections.deque(maxlen=max(1, max_hits - head_n))
    total = [0]
    info = {"lines_scanned": 0, "first_ts": None, "last_ts": None, "limit_hit": False,
            "hits_total": 0, "omitted": 0, "deadline_hit": False, "ts_format": "inline"}
    near = {"before": None, "after": None}
    with open(path, "rb") as fh:
        for raw in fh:
            info["lines_scanned"] += 1
            line = ANSI_RE.sub("", raw.decode("utf-8", "replace").rstrip("\r\n"))
            m = INLINE_TS_RE.search(line)
            if m:
                ts = m.group(1)
                if info["first_ts"] is None:
                    info["first_ts"] = ts
                info["last_ts"] = ts
                if start <= ts <= end:
                    if excludes and any(x.search(line) for x in excludes):
                        pass
                    elif matchers and not any(x.search(line) for x in matchers):
                        pass
                    elif must and not any(x.search(line) for x in must):
                        pass
                    else:
                        if anchor is not None:
                            if ts <= anchor and (near["before"] is None or ts > near["before"]):
                                near["before"] = ts
                            if ts >= anchor and (near["after"] is None or ts < near["after"]):
                                near["after"] = ts
                        total[0] += 1
                        item = (ts, cap_entry(line))
                        if len(head) < head_n:
                            head.append(item)
                        else:
                            tail.append(item)
            if deadline and info["lines_scanned"] % 20000 == 0 and time.time() > deadline:
                info["deadline_hit"] = True
                break
    hits = head + list(tail)
    info["hits_total"] = total[0]
    info["omitted"] = total[0] - len(hits)
    info["limit_hit"] = info["omitted"] > 0
    info["nearest_before"], info["nearest_after"] = near["before"], near["after"]
    return hits, info


def scan_file(path: str, start: str, end: str, matchers: list, excludes: list, max_hits: int,
              keep_full: bool = False, deadline: float = 0.0, must: list = None, anchor: str = None):
    """按「条目」扫描：一条 = 一行时间戳开头 + 其后的续行（traceback 等）。

    普通文件先二分定位到 start，越过 end 即停止读取，不读完 512MB 轮转文件。

    命中很多时**不提前停止**（提前停止会让十分钟窗口只读到第一分钟，真实现场 TASK-MANAGER 就是这样）：
    一直扫到窗口结束，只保留「头 + 尾」各一半（总数 max_hits），中间的只计数。
    故障点常在窗口末尾，所以尾部必须保留。

    keep_full：不截断条目文本（快照要整条解析 JSON）；默认每条按 ENTRY_CHAR_CAP 截断，限制内存。
    deadline：epoch 秒，到点停止扫描并标 info["deadline_hit"]；0 表示不限。
    must：关键词，任一命中即可；与 matchers（车号 / 任务号）之间是「且」。
    anchor：规整后的时间点。记录窗口内离它最近的命中（nearest_before / nearest_after），精确统计，不受头尾截断影响。
    返回 (hits, info)，hits = [(ts, 文本)]，info 含 hits_total / omitted / nearest_*。
    """
    fh, proc = _open(path)
    head_n = max(1, max_hits // 2)
    head: list = []
    tail = collections.deque(maxlen=max(1, max_hits - head_n))
    total = [0]
    info = {"lines_scanned": 0, "first_ts": None, "last_ts": None, "limit_hit": False,
            "hits_total": 0, "omitted": 0, "deadline_hit": False}
    near = {"before": None, "after": None}
    cur: list = []
    cur_ts = None

    def emit(ts, lines):
        if ts is None or not lines or ts < start or ts > end:
            return
        text = "\n".join(lines)
        if excludes and any(x.search(text) for x in excludes):
            return
        if matchers and not any(m.search(text) for m in matchers):
            return
        if must and not any(m.search(text) for m in must):
            return
        if anchor is not None:
            if ts <= anchor and (near["before"] is None or ts > near["before"]):
                near["before"] = ts
            if ts >= anchor and (near["after"] is None or ts < near["after"]):
                near["after"] = ts
        total[0] += 1
        item = (ts, text if keep_full else cap_entry(text))
        if len(head) < head_n:
            head.append(item)
        else:
            tail.append(item)

    try:
        if proc is None:
            _seek_to_start(fh, os.path.getsize(path), start)
        for raw in fh:
            info["lines_scanned"] += 1
            line = ANSI_RE.sub("", raw.decode("utf-8", "replace").rstrip("\r\n"))
            m = TS_RE.match(line)
            if m:
                ts = m.group(1)
                emit(cur_ts, cur)
                if info["first_ts"] is None:
                    info["first_ts"] = ts
                info["last_ts"] = ts
                if ts > end:
                    break
                cur, cur_ts = [line], ts
            elif cur:
                cur.append(line)
            if deadline and info["lines_scanned"] % 20000 == 0 and time.time() > deadline:
                info["deadline_hit"] = True  # 时间预算到点：后面的窗口内容没读到，调用方要如实告知
                break
        else:
            emit(cur_ts, cur)
    finally:
        fh.close()
        if proc is not None:
            proc.kill()
            proc.wait()
    hits = head + list(tail)
    info["hits_total"] = total[0]
    info["omitted"] = total[0] - len(hits)
    info["limit_hit"] = info["omitted"] > 0
    info["nearest_before"], info["nearest_after"] = near["before"], near["after"]
    return hits, info


def pick_head_tail(bodies: list, budget: int, head_ratio: float = 0.4) -> tuple:
    """在字节预算内取「头 + 尾」。放得下就全取；放不下，开头占 head_ratio，其余给结尾。

    只留开头会丢掉故障点（它通常在窗口结尾），所以必须同时保留两端。
    返回 (head_list, tail_list)，两者不重叠，按时间顺序。
    """
    if sum(len(b) for b in bodies) <= budget:
        return list(bodies), []
    head_budget = int(budget * head_ratio)
    head, used = [], 0
    for b in bodies:
        if used + len(b) > head_budget:
            break
        head.append(b)
        used += len(b)
    tail, used = [], 0
    for b in reversed(bodies[len(head):]):
        if used + len(b) > budget - head_budget:
            break
        tail.append(b)
        used += len(b)
    tail.reverse()
    return head, tail


def build_matchers(vehicles: list, tasks: list) -> list:
    """匹配完整车号或任务号。TMS 会用三个连字符分隔字段。"""
    out = []
    for v in vehicles:
        out.append(re.compile(
            r"(?:(?<=---)|(?<![A-Za-z0-9_-]))" + re.escape(v) + r"(?:(?=---)|(?![A-Za-z0-9_-]))"
        ))
    for t in tasks:
        out.append(re.compile(r"(?<!\d)" + re.escape(t) + r"(?!\d)"))
    return out


def build_keyword_matchers(keywords) -> list:
    """关键词：大小写不敏感的子串，多个之间是「或」（同义词，如 心跳 / heartbeat）。"""
    return [re.compile(re.escape(k), re.I) for k in (keywords or []) if k]


def cap_entry(text: str) -> str:
    if len(text) <= ENTRY_CHAR_CAP:
        return text
    return text[:ENTRY_CHAR_CAP] + " …[截断]"


# ───────────────────────── 窗口模式 ─────────────────────────

def run_window(a) -> dict:
    start, end = norm_ts(a.start), norm_ts(a.end, is_end=True)
    se, ee = to_epoch(start), to_epoch(end)
    matchers = build_matchers(a.vehicle, a.task)
    must = build_keyword_matchers(getattr(a, "keyword", None))
    anchor = norm_ts(a.anchor) if getattr(a, "anchor", None) else None
    excludes = [] if a.raw else [re.compile(x) for x in DEFAULT_EXCLUDES + list(a.exclude or [])]
    names = plan_sources(a.sources)

    manifest, sources, missing, untimestamped = [], {}, [], []
    unsupported, unscanned, archive_hints = [], [], []
    skipped = 0
    used = 0
    per_source_budgets = []
    t_start = time.time()
    time_budget = float(getattr(a, "time_budget_s", DEFAULT_TIME_BUDGET_S) or DEFAULT_TIME_BUDGET_S)
    for idx, name in enumerate(names):
        # 动态份额：剩余预算 ÷ 剩余来源数。前面来源用不完的，留给后面的来源，不会被浪费
        per_source = max(1, (a.max_bytes - used) // (len(names) - idx))
        per_source_budgets.append({"source": name, "budget": per_source})
        files = select_files(candidate_files(name), se, ee)
        if not files:
            missing.append(name)
            hint = archive_for(module_of_source(name), end)
            if hint:
                archive_hints.append({"source": name, **hint})
            continue
        all_hits = []
        src_total, src_deadline = 0, False  # 该来源的总命中（含每文件中间被省略的）/ 是否因时间预算被截断
        src_near = {"before": None, "after": None}  # 窗口内离时间点最近的命中（跨文件取最近）
        scanned_n, after_n = 0, 0  # 扫描过的文件数 / 其中「整个文件都晚于窗口结束」的数
        for mt, label, path in files:
            if path.endswith(UNSUPPORTED_COMPRESSED):
                unsupported.append({"source": name, "file": path})  # gz/bz2/zip 等：不解压，明说没读
                continue
            if time.time() - t_start > time_budget:
                unscanned.append({"source": name, "file": path})  # 时间预算用尽：不假装读过
                continue
            if not has_timestamp(path):
                if not has_inline_timestamp(path):
                    untimestamped.append({"source": name, "file": path})
                    continue
                # 行首没有时间、行内有（如 DEBUG 行与带时间的报错混排）：只取窗口内带时间的行
                hits, info = scan_inline(path, start, end, matchers, excludes, a.max_hits_per_file,
                                         deadline=t_start + time_budget, must=must, anchor=anchor)
            else:
                hits, info = scan_file(path, start, end, matchers, excludes, a.max_hits_per_file,
                                       deadline=t_start + time_budget, must=must, anchor=anchor)
            scanned_n += 1
            src_total += info["hits_total"]
            src_deadline = src_deadline or info["deadline_hit"]
            if info["nearest_before"] and (src_near["before"] is None or info["nearest_before"] > src_near["before"]):
                src_near["before"] = info["nearest_before"]
            if info["nearest_after"] and (src_near["after"] is None or info["nearest_after"] < src_near["after"]):
                src_near["after"] = info["nearest_after"]
            if info["first_ts"] is not None and info["first_ts"] > end:
                after_n += 1
            if info["first_ts"] is None or info["first_ts"] > end or info["last_ts"] < start:
                skipped += 1  # 文件与窗口不相交
                continue
            manifest.append({
                "source": name,
                "file": path,
                "size": os.path.getsize(path),
                "mtime": fmt_epoch(mt),
                **info,
                "hits": info["hits_total"],
            })
            if info["omitted"] > 0:
                # 单文件内头尾之间被省略的那段：标记放在真实的缺口位置，读的人才不会误以为是连续的
                cut = max(1, a.max_hits_per_file // 2)
                marker = (hits[cut - 1][0],
                          f"{GAP_PREFIX}{info['omitted']} 条命中；{os.path.basename(path)} 内命中过多，此处前后各保留一段]")
                hits = hits[:cut] + [marker] + hits[cut:]
            all_hits += [(ts, label, text) for ts, text in hits]
        # 在线日志全部晚于窗口：窗口早于在线保留期，数据可能只在 log_archive 的归档里
        if scanned_n and after_n == scanned_n:
            hint = archive_for(module_of_source(name), end)
            if hint:
                archive_hints.append({"source": name, **hint})
        all_hits.sort(key=lambda x: x[0])  # 多个 Actor / 多个文件合并后按时间排序

        bodies = [cap_entry(text) for ts, label, text in all_hits]
        budget = max(1, min(per_source, a.max_bytes - used))
        head_part, tail_part = pick_head_tail(bodies, budget)
        real_in = sum(1 for b in bodies if not b.startswith(GAP_PREFIX))
        real_out = sum(1 for b in head_part + tail_part if not b.startswith(GAP_PREFIX))
        entries = list(head_part)
        if len(head_part) + len(tail_part) < len(bodies):  # 回传预算不够：再在头尾之间标出缺口
            entries.append(f"{GAP_PREFIX}{real_in - real_out} 条命中；回传预算不足，已保留窗口开头与结尾]")
        entries += tail_part
        omitted_total = src_total - real_out  # 含各文件内部已省略的 + 预算省略的
        used += sum(len(b) for b in head_part) + sum(len(b) for b in tail_part)
        sources[name] = {"count": src_total, "returned": real_out,
                         "omitted": max(0, omitted_total),
                         "truncated": omitted_total > 0 or src_deadline,
                         "deadline_hit": src_deadline,
                         "entries": entries}
        if anchor:
            sources[name].update(nearest_before=src_near["before"], nearest_after=src_near["after"])

    return {
        "ok": True,
        "mode": "window",
        "window": {"start": start, "end": end},
        "anchor": anchor,
        "selectors": {"vehicle": a.vehicle, "task": a.task, "keyword": list(getattr(a, "keyword", None) or [])},
        "excludes": [x.pattern for x in excludes],
        "sources_requested": names,
        "missing_sources": missing,
        # 选择器下命中为 0 的来源：可能是该平台不记录此标识，也可能是现场格式不同，由工程师判断
        "zero_selector_hits": ([n for n, s in sources.items() if s["count"] == 0] if matchers else []),
        "untimestamped_files": untimestamped,
        "unsupported_files": unsupported,
        "unscanned_files": unscanned,
        "time_budget_exhausted": bool(unscanned),
        "archive_hints": archive_hints,
        "skipped_files": skipped,
        "budgets": per_source_budgets,
        "returned_bytes": used,
        "manifest": manifest,
        "sources": sources,
    }


# ───────────────────────── 快照模式 ─────────────────────────

def _latest_in(name: str, matchers: list, start: str, end: str):
    """在 [start, end] 内找最后一条命中（车态快照取「出事前最近一次」）。返回未截断的完整文本。"""
    best = None
    for mt, label, path in select_files(candidate_files(name), to_epoch(start), to_epoch(end)):
        if not has_timestamp(path):
            continue
        hits, _ = scan_file(path, start, end, matchers, [], DEFAULT_MAX_HITS_PER_FILE, keep_full=True)
        for ts, text in hits:
            if best is None or ts >= best[0]:
                best = (ts, text, path)
    if best is None:
        return None
    return {"ts": best[0], "file": best[2], "full": best[1]}


def run_snapshot(a) -> dict:
    t = norm_ts(a.snapshot_at, is_end=True)
    lb = (datetime.strptime(t, TS_FMT) - timedelta(minutes=a.lookback_min)).strftime(TS_FMT)
    v = a.vehicle[0]
    v_re = re.escape(v)
    # 车态来源有两条：base 的 MQTT state 消息、算法层 DYNAMIC_MAP 的「更新机器人数据」
    mqtt_hit = _latest_in("base.mqtt", [re.compile(r"robot/2\.0/[^/\s]+/" + v_re + r"/state\]")], lb, t)
    dmap_hit = _latest_in("algo:DYNAMIC_MAP", [re.compile(r"更新机器人数据---\{'id': '" + v_re + r"'")], lb, t)

    mqtt_state = None
    if mqtt_hit:
        # 用未截断的完整文本解析，截断只作用于回传的原文
        payload = mqtt_hit["full"].split("/state]", 1)[-1]
        try:
            mqtt_state, _ = json.JSONDecoder().raw_decode(payload.lstrip())
        except ValueError:
            mqtt_state = None  # 解析失败就只回原文，不猜
    return {
        "ok": True,
        "mode": "snapshot",
        "vehicle": v,
        "at": t,
        "lookback_start": lb,
        "found": {"mqtt_state": bool(mqtt_hit), "dynamic_map": bool(dmap_hit)},
        "mqtt_state": ({"ts": mqtt_hit["ts"], "file": mqtt_hit["file"],
                        "parsed": mqtt_state, "raw": cap_entry(mqtt_hit["full"])} if mqtt_hit else None),
        "dynamic_map": ({"ts": dmap_hit["ts"], "file": dmap_hit["file"],
                         "raw": cap_entry(dmap_hit["full"])} if dmap_hit else None),
    }


# ───────────────────────── 最新模式（不需要时间点） ─────────────────────────

LATEST_TAIL_BYTES = 2 << 20      # 每个服务只看最新一个文件的末尾 2MB：要「最后一条」够用，不整文件读
LATEST_KEEP = 8                  # 每个服务回传的最后命中条数


def _latest_group_key(label: str, path: str) -> str:
    """同一个服务归一组：算法层按服务目录（algo:DYNAMIC_MAP 等），其它来源按来源名。"""
    if label == "algo" or label.startswith("algo:"):
        prefix = os.path.basename(os.path.dirname(path)).split("-USPA-LOGS-")[0]
        return f"algo:{prefix}"
    return label


def _tail_entries(path: str, nbytes: int = LATEST_TAIL_BYTES) -> tuple:
    """读文件末尾 nbytes 切成 [(ts, 文本)]（只读）。返回 (条目, 是否只读了末尾)。
    没有时间戳的续行并入前一条；开头没有时间戳的残段丢弃。"""
    size = os.path.getsize(path)
    partial = size > nbytes
    with open(path, "rb") as f:
        if partial:
            f.seek(size - nbytes)
            f.readline()  # 丢弃被切断的半行，此后的位置一定是行首
        data = f.read()
    entries: list = []
    cur: list = []
    cur_ts = None
    for raw in data.decode("utf-8", "replace").splitlines():
        raw = ANSI_RE.sub("", raw)
        m = TS_RE.match(raw)
        if m:
            if cur:
                entries.append((cur_ts, "\n".join(cur)))
            cur, cur_ts = [raw], m.group(1)
        elif cur:
            cur.append(raw)
    if cur:
        entries.append((cur_ts, "\n".join(cur)))
    return entries, partial


def run_latest(a) -> dict:
    """每个服务（来源组）最新一个日志文件的末尾：最后一行日志是什么时候的、最后一次命中（车号 / 任务号 / 关键词）是什么时候。

    不需要时间点，用于「服务是不是还在写日志」「某平台最后一条日志是什么时候」「最近有没有心跳」这类问题。
    最后一行统计不受排除规则影响（它反映的是文件还在不在写）；命中才受排除与选择器约束。
    """
    names = plan_sources(a.sources)
    now = datetime.now()
    matchers = build_matchers(a.vehicle, a.task)
    must = build_keyword_matchers(getattr(a, "keyword", None))
    excludes = [] if a.raw else [re.compile(x) for x in DEFAULT_EXCLUDES + list(a.exclude or [])]
    groups: dict = {}
    missing, unsupported = [], []
    for name in names:
        cands = candidate_files(name)
        if not cands:
            missing.append(name)
        for label, path in cands:
            if not os.path.isfile(path) or path.endswith(SKIP_LOG_SUFFIXES):
                continue
            if path.endswith(UNSUPPORTED_COMPRESSED + (".zst",)):
                unsupported.append({"source": name, "file": path})  # 压缩文件不做末尾读取，列出来说明没看
                continue
            groups.setdefault(_latest_group_key(label, path), []).append((os.path.getmtime(path), path))
    out: dict = {}
    for key, files in sorted(groups.items()):
        mt, path = max(files)  # 每组只看最新一个文件
        entries, partial = _tail_entries(path)
        line_ts = [ts for ts, _ in entries]
        hits = []
        for ts, text in entries:
            if excludes and any(x.search(text) for x in excludes):
                continue
            if matchers and not any(m.search(text) for m in matchers):
                continue
            if must and not any(m.search(text) for m in must):
                continue
            hits.append((ts, text))
        out[key] = {
            "file": path,
            "mtime": fmt_epoch(mt),
            "age_s": max(0, round(now.timestamp() - mt)),
            "last_line_ts": line_ts[-1] if line_ts else None,
            "untimestamped": not line_ts,
            "hits_in_tail": len(hits),
            "last_hit_ts": hits[-1][0] if hits else None,
            "partial": partial,
            "entries": [cap_entry(text) for _, text in hits[-LATEST_KEEP:]],
        }
    return {"ok": True, "mode": "latest", "now": now.strftime(TS_FMT), "groups": out,
            "missing_sources": missing, "unsupported_files": unsupported,
            "selectors": {"vehicle": a.vehicle, "task": a.task, "keyword": list(getattr(a, "keyword", None) or [])},
            "excludes": [x.pattern for x in excludes], "sources_requested": names,
            "tail_bytes": LATEST_TAIL_BYTES}


# ───────────────────────── 入口 ─────────────────────────

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="USP 日志只读抽取（远程执行）")
    p.add_argument("--start", help="窗口开始 YYYY-MM-DD HH:MM[:SS]")
    p.add_argument("--end", help="窗口结束 YYYY-MM-DD HH:MM[:SS]")
    p.add_argument("--vehicle", action="append", default=[], help="车号，可重复，如 XQE-2")
    p.add_argument("--task", action="append", default=[], help="任务号或原子任务号，可重复")
    p.add_argument("--sources", default=DEFAULT_SOURCES,
                   help="逗号分隔: base.task,base.robot,base.web,base.mqtt,base.socket,"
                        "algo,algo:NAME,device,storage,taskflow,map,stderr,all")
    p.add_argument("--snapshot-at", help="快照模式：还原该时刻车辆状态")
    p.add_argument("--lookback-min", type=int, default=10, help="快照向前回看分钟数")
    p.add_argument("--exclude", action="append", default=[], help="额外排除的正则，可重复")
    p.add_argument("--raw", action="store_true", help="不应用默认噪声排除")
    p.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    p.add_argument("--max-hits-per-file", type=int, default=DEFAULT_MAX_HITS_PER_FILE)
    p.add_argument("--time-budget-s", type=float, default=DEFAULT_TIME_BUDGET_S,
                   help="扫描时间预算（秒），用尽后剩余文件不再读，列入 unscanned_files")
    p.add_argument("--keyword", action="append", default=[],
                   help="关键词（子串、不分大小写），可重复；多个之间是或，与车号 / 任务号之间是且")
    p.add_argument("--anchor", help="窗口模式：时间点 YYYY-MM-DD HH:MM[:SS]，报告窗口内离它最近的命中")
    p.add_argument("--latest", action="store_true", help="最新模式：不需要时间点，看每个服务最后一行日志与最后命中")
    p.add_argument("--discover", action="store_true",
                   help="只读盘点：列出 USP 下所有模块的日志文件、时间戳格式与首尾时间（真实现场用它建平台清单）")
    a = p.parse_args(argv)

    t0 = time.time()
    try:
        if a.latest:
            res = run_latest(a)
        elif a.discover:
            res = discover_inventory()
        elif a.snapshot_at:
            if not a.vehicle:
                raise ValueError("快照模式需要 --vehicle")
            res = run_snapshot(a)
        elif a.start and a.end:
            res = run_window(a)
        else:
            raise ValueError("需要 --start/--end（窗口模式）或 --snapshot-at（快照模式）")
    except Exception as e:  # noqa: BLE001 — 失败也要以 JSON 返回，调用方不解析 traceback
        res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    res["elapsed_ms"] = round((time.time() - t0) * 1000)
    sys.stdout.write(json.dumps(res, ensure_ascii=True) + "\n")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

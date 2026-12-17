# -*- coding: utf-8 -*-
"""由禅道导出 TSV 生成 USP 版本功能与问题 KB 文档。"""
import csv, re, os, json

SRC = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(SRC, "out")
HIST = os.path.join(OUT, "版本历史")
os.makedirs(HIST, exist_ok=True)
# 清理上一轮生成的文件，避免旧粒度文件残留
for _d in (OUT, HIST):
    for _old in os.listdir(_d):
        if _old.endswith(".md"):
            try:
                os.remove(os.path.join(_d, _old))
            except OSError:
                pass


def load(name, cols):
    rows = []
    with open(os.path.join(SRC, "zt_%s.tsv" % name), encoding="utf-8") as f:
        r = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE, escapechar="\\")
        next(r)
        for p in r:
            rows.append(dict(zip(cols, p)))
    return rows


BUILD_COLS = ["id", "name", "date", "stories", "bugs", "deleted"]
REL_COLS = ["id", "name", "date", "stories", "bugs", "leftBugs", "deleted"]
STORY_COLS = ["id", "title", "module", "stage", "status", "category", "type",
              "openedDate", "releasedDate", "closedDate"]
BUG_COLS = ["id", "title", "module", "severity", "status", "resolution",
            "openedDate", "resolvedDate", "resolvedBuild"]

builds = load("builds", BUILD_COLS)
releases = load("releases", REL_COLS)
stories = {r["id"]: r for r in load("stories", STORY_COLS)}
bugs = {r["id"]: r for r in load("bugs", BUG_COLS)}


def ids(s):
    return [x for x in re.split(r"[, ]+", s or "") if x.strip().isdigit()]


STAGE_CN = {
    "released": "已发布", "closed": "已关闭", "tested": "测试通过", "testing": "测试中",
    "developed": "已开发", "developing": "开发中", "delivering": "交付中", "delivered": "已交付",
    "projected": "计划中", "planned": "规划中", "wait": "待处理", "reviewing": "评审中",
    "changing": "变更中", "draft": "草稿",
}
RES_CN = {
    "fixed": "已修复", "bydesign": "设计如此", "willnotfix": "不修复", "notrepro": "无法复现",
    "postponed": "延期处理", "duplicate": "重复缺陷", "external": "外部原因", "tostory": "转需求",
}
SEV_CN = {"1": "1-致命", "2": "2-严重", "3": "3-一般", "4": "4-轻微"}

SEMVER = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:_Build_(\d+))?$")


EARLY_NAMES = {
    "调度平台系统V0.1版本B1": "V0.1 早期构建",
    "调度平台系统V0.2版本B1": "V0.2 早期构建",
    "调度平台V1.1版本B1": "V1.1 早期构建",
}


def parse_version(name):
    m = SEMVER.match(name.strip())
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3))), "v%s.%s.%s" % (m.group(1), m.group(2), m.group(3))
    return None, EARLY_NAMES.get(name.strip(), name)


def fmt_date(d):
    return (d or "")[:10]


# ---- 版本归并 ----
versions = {}
for b in builds:
    if b["deleted"] != "0":
        continue
    key, disp = parse_version(b["name"])
    st = ids(b["stories"])
    bg = ids(b["bugs"])
    v = versions.setdefault(disp, {
        "key": key, "name": disp, "builds": [],
        "stories": set(), "bugs": set(), "dates": [],
    })
    v["builds"].append(b)
    v["stories"].update(st)
    v["bugs"].update(bg)
    if b["date"]:
        v["dates"].append(b["date"])

# 正式发布标记：release 名匹配版本
rel_by_ver = {}
for r in releases:
    if r["deleted"] != "0":
        continue
    key, disp = parse_version(r["name"])
    rel_by_ver[disp if key else r["name"]] = r

# 把 release 的需求/bug 也并入同版本
for rname, r in rel_by_ver.items():
    if rname in versions:
        versions[rname]["stories"].update(ids(r["stories"]))
        versions[rname]["bugs"].update(ids(r["bugs"]))
        versions[rname]["release"] = r


def sort_key(v):
    if v["key"]:
        return (1, v["key"])
    d = min(v["dates"]) if v["dates"] else "9999"
    return (0, (d,))


ordered = sorted(versions.values(), key=sort_key)

EXPORT_DATE = "2026-12-07"
# 导出日之后、且没有任何需求/缺陷的空构建（如 v2.12.0）不写入文档
filtered = []
for v in ordered:
    latest = max(v["dates"]) if v["dates"] else ""
    if latest > EXPORT_DATE and not v["stories"] and not v["bugs"]:
        continue
    filtered.append(v)
ordered = filtered

print("versions:", len(ordered))
for v in ordered:
    print("  %-12s builds=%d s=%d b=%d dates=%s" % (
        v["name"], len(v["builds"]), len(v["stories"]), len(v["bugs"]), sorted(v["dates"])[:1]))


# ---- 文档内容 ----
def story_line(sid):
    s = stories.get(sid)
    if not s:
        return None
    stage = STAGE_CN.get(s["stage"], s["stage"] or "未知")
    return "- %s（需求 #%s，%s）" % (s["title"], sid, stage)


def bug_line(bid):
    g = bugs.get(bid)
    if not g:
        return None
    res = RES_CN.get(g["resolution"], g["resolution"] or "")
    sev = SEV_CN.get(g["severity"], g["severity"] or "")
    tag = "，%s" % res if res else ""
    sevtag = "，严重程度 %s" % sev if sev else ""
    return "- %s（Bug #%s%s%s）" % (g["title"], bid, sevtag, tag)


def write_series(filename, title, vs, intro=None):
    # 版本系列文件不写 H1/导语：parser 会把 H1 单独切成一个无内容 chunk。
    # 文件名本身就是页面标题；每个 ## 版本直接成为检索 chunk，标题即版本号。
    lines = []
    for v in vs:
        date = fmt_date(min(v["dates"])) if v["dates"] else ""
        rel = v.get("release")
        suffix = ""
        if date:
            tags = []
            if rel:
                tags.append("正式发布 %s" % fmt_date(rel["date"]))
            if date > EXPORT_DATE:
                tags.append("计划中")
            suffix = "（%s%s）" % (date, "，" + "，".join(tags) if tags else "")

        sl = [story_line(i) for i in sorted(v["stories"], key=lambda x: int(x))]
        sl = [x for x in sl if x]
        fixed_ids = [i for i in v["bugs"] if i in bugs and bugs[i]["resolution"] == "fixed"]
        other_ids = [i for i in v["bugs"] if i in bugs and bugs[i]["resolution"] != "fixed"]
        bl = [bug_line(i) for i in sorted(fixed_ids, key=lambda x: int(x))]
        ol = [bug_line(i) for i in sorted(other_ids, key=lambda x: int(x))]

        lines.append("## %s%s" % (v["name"], suffix))
        lines.append("")
        # 摘要重申版本号 + 数量：版本汇总类查询（「v2.10.3 新增功能」）靠它命中
        lines.append("%s 版本新增 %d 项功能、修复 %d 个问题。" % (
            v["name"], len(sl), len(bl)))
        lines.append("")
        lines.append("### 新增与优化功能（%d）" % len(sl))
        lines.append("")
        lines += sl or ["- 本版本禅道未关联需求记录。"]
        lines.append("")
        lines.append("### 修复的问题（%d）" % len(bl))
        lines.append("")
        lines += bl or ["- 本版本禅道未关联已修复缺陷记录。"]
        lines.append("")
        if ol:
            lines.append("### 其他缺陷处理（%d）" % len(ol))
            lines.append("")
            lines += ol
            lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    with open(os.path.join(HIST, filename), "w", encoding="utf-8") as f:
        f.write(text)
    return len(text)


INTRO = (
    "本文档记录 USP 各版本在禅道中的需求（功能）与缺陷（Bug）清单，用于回答"
    "「某功能从哪个版本开始支持」「某问题在哪个版本修复」这类问题。\n"
    "> 数据口径：需求为禅道构建中关联的需求（括号内为需求编号与当前阶段）；"
    "问题为禅道中解决版本为该构建的缺陷（括号内为 Bug 编号、严重程度与解决方式）。\n"
    "> 注意：禅道只记录已关联到构建的条目，未列出的功能不代表该版本一定不支持；"
    "关键结论请结合现场版本实测确认。"
)

SERIES = []  # 一个版本一个文件
for v in ordered:
    d = fmt_date(min(v["dates"])) if v["dates"] else "0000-00-00"
    SERIES.append(("%s %s 功能与问题.md" % (d, v["name"]),
                   "USP %s 版本功能与问题" % v["name"], [v]))

for fn, title, vs in SERIES:
    n = write_series(fn, title, vs, INTRO)
    print("wrote %s: %d chars, %d versions" % (fn, n, len(vs)))

# ---- 功能首次支持版本索引（一功能一 chunk，标题带版本，专供问答命中）----
story_versions = {}
for v in ordered:
    for sid in v["stories"]:
        story_versions.setdefault(sid, []).append(v)


def vdate(v):
    return fmt_date(min(v["dates"])) if v["dates"] else ""


def vlabel(v):
    d = vdate(v)
    tag = "，计划中" if d and d > EXPORT_DATE else ""
    return "%s（%s%s）" % (v["name"], d, tag)


indexed = []
for sid, vs in story_versions.items():
    if sid not in stories:
        continue
    vs_sorted = sorted(vs, key=sort_key)
    first = vs_sorted[0]
    d = vdate(first)
    planned = bool(d and d > EXPORT_DATE)
    indexed.append((sort_key(first), int(sid), sid, vs_sorted, planned))
indexed.sort()

# 口语别名：把用户常说的说法补进索引正文，桥接「一楼/二楼休息」这类问法。
ALIAS_RULES = [
    (("跨楼层", "跨层"), "不同楼层、上下楼、一楼到二楼、跨层移动"),
    (("自动休息",), "自动回休息点、待机休息、去休息点休息"),
    (("自动充电",), "自动回充、低电量充电、回充电桩"),
    (("电梯",), "乘梯、坐电梯、上下楼"),
    (("库位",), "货位、储位、库位点"),
    (("外设",), "输送线、开门、三色灯、外设设备"),
]


def aliases_for(title):
    out = []
    for keys, alias in ALIAS_RULES:
        if any(k in title for k in keys):
            out.append(alias)
    return "、".join(out)

idx_lines = [
    "# USP 功能首次支持版本索引", "",
    "> 数据来源：禅道构建关联需求，导出日期 2026-12-07。",
    "> 每条标题格式为「功能名称 — 首次支持版本」；版本号按 x.y.z 逐段比较（2.9.0 < 2.10.0 < 2.11.0）。",
    "> 同一需求可能关联多个构建，以最早关联的构建为首次支持版本；标记「计划中」的版本尚未到构建日期。",
    "> 未出现在本索引的功能，说明禅道未把它关联到构建，不代表任何版本都不支持，请以现场实测或产品确认为准。",
    "",
]
for _sk, _sid_int, sid, vs_sorted, planned in indexed:
    s = stories[sid]
    first = vs_sorted[0]
    stage = STAGE_CN.get(s["stage"], s["stage"] or "未知")
    head = "%s — %s %s" % (
        s["title"], first["name"], "计划支持" if planned else "起支持")
    linked = "、".join(vlabel(v) for v in vs_sorted)
    idx_lines.append("## %s" % head)
    idx_lines.append("")
    body = "首次支持版本：%s。需求 #%s，当前阶段：%s。关联构建：%s。" % (
        vlabel(first), sid, stage, linked)
    _alias = aliases_for(s["title"])
    if _alias:
        body += " 口语说法：%s。" % _alias
    idx_lines.append(body)
    idx_lines.append("")
with open(os.path.join(HIST, "USP功能首次支持版本索引.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(idx_lines))
print("wrote feature index: %d entries" % len(indexed))

# ---- 版本速览索引（一版本一 chunk，标题+首句都带版本号，供「vX 更新了什么」命中）----
ver_lines = [
    "# USP 版本速览索引", "",
    "> 数据来源：禅道构建记录，导出日期 2026-12-07。",
    "> 每个版本一条速览：标题为版本号与构建日期，正文列出该版本新增功能与主要修复。",
    "> 详细清单见同目录下对应版本的「功能与问题」文件。",
    "",
]
for v in ordered:
    date = fmt_date(min(v["dates"])) if v["dates"] else ""
    suffix = "（%s）" % date if date else ""
    titles = [stories[i]["title"] for i in sorted(v["stories"], key=lambda x: int(x)) if i in stories]
    fixed = [i for i in v["bugs"] if i in bugs and bugs[i]["resolution"] == "fixed"]
    fixed.sort(key=lambda x: (bugs[x]["severity"] or "9", int(x)))
    bug_titles = [bugs[i]["title"] for i in fixed[:8]]
    body = "%s 版本新增 %d 项功能、修复 %d 个问题。" % (v["name"], len(titles), len(fixed))
    if titles:
        body += "新增功能：" + "；".join(titles) + "。"
    else:
        body += "本版本未关联需求。"
    if bug_titles:
        body += "主要修复：" + "；".join(bug_titles) + "。"
    ver_lines.append("## %s%s" % (v["name"], suffix))
    ver_lines.append("")
    ver_lines.append(body)
    ver_lines.append("")
with open(os.path.join(HIST, "USP版本速览索引.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(ver_lines))
print("wrote version index: %d versions" % len(ordered))

# ---- 版本号速查（一版本一条极短 chunk，专治「vX 更新了什么」被相近版本号抢答）----
quick_lines = []
for v in ordered:
    date = fmt_date(min(v["dates"])) if v["dates"] else ""
    suffix = "（%s）" % date if date else ""
    n_feat = len([i for i in v["stories"] if i in stories])
    n_fix = len([i for i in v["bugs"] if i in bugs and bugs[i]["resolution"] == "fixed"])
    quick_lines.append("## %s%s" % (v["name"], suffix))
    quick_lines.append("")
    quick_lines.append("%s 新增 %d 项功能、修复 %d 个问题。" % (v["name"], n_feat, n_fix))
    quick_lines.append("")
with open(os.path.join(HIST, "USP版本号速查.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(quick_lines))
print("wrote quick version index: %d versions" % len(ordered))

# JSON 备份（供后续工具化用）
dump = []
for v in ordered:
    dump.append({
        "version": v["name"], "dates": sorted(v["dates"]),
        "release": fmt_date(v["release"]["date"]) if v.get("release") else None,
        "stories": [{"id": i, "title": stories[i]["title"], "stage": stories[i]["stage"]}
                    for i in sorted(v["stories"], key=lambda x: int(x)) if i in stories],
        "bugs": [{"id": i, "title": bugs[i]["title"], "severity": bugs[i]["severity"],
                  "resolution": bugs[i]["resolution"]}
                 for i in sorted(v["bugs"], key=lambda x: int(x)) if i in bugs],
    })
with open(os.path.join(SRC, "..", "usp_version_history.json"), "w", encoding="utf-8") as f:
    json.dump(dump, f, ensure_ascii=False, indent=1)
print("wrote json")

#!/usr/bin/env python3
"""AI Review 运行台账生成器（ORS-1149）。

拉取指定时间窗内的 PR 与 AI Review 运行数据（快筛覆盖、深度检视、
红档意见流水），与 docs/ai-review/evaluation.md 的人工判定表融合，
生成/更新 evaluation.md 中的「运行台账」自动区；同时可输出结构化 JSON
并推送到摇人吧后台「AI 检视台账」页面（--json / --push）。

用法（本地，需 gh 已登录）：
  python ledger.py --since 2026-11-23T06:00Z
  python ledger.py --days 4
  python ledger.py --week 2026-12-14                # UTC+8 自然周（周一 00:00 起）
  python ledger.py --weeks 6 --json ledger.json     # 近 6 周（含本周）
  python ledger.py --weeks 6 --push https://<host>/p/api/admin/ai-review/ingest
    （推送 token 取 --token 或环境变量 AI_REVIEW_LEDGER_TOKEN，请求头 X-AI-Review-Token）

口径：
- 快筛自检率 = 有 AI Review run 的 PR / 时间窗内创建的 PR；
- 深度检视 = PR 存在 ors-ai-review:report 报告评论（labeled 或哨兵触发）；
- 意见流水从评论正文解析（层级：快筛/AI）；准确率只统计已判定条目，
  判定来源为 evaluation.md「观察期意见台账」人工表（权威），未匹配的
  条目标「待判定」；PR 评论行尾 ✅/❌ 标记优先（verdict.py / 后台页面回写）。
- 自然周按 UTC+8 周一分界，PR 归入 created_at 所在周。

边界：
- 快筛未命中保持沉默（无评论），覆盖判定依赖 run 记录（分支+时间窗
  匹配，同分支多 PR 按创建时间就近归属，误差可接受）；
- 哨兵触发（历史架构）的 run 挂在 ai-review-go 分支，按 displayTitle
  的 PR#N 归属。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

from ai_review_common import (
    VERDICT_ADOPT_MARK, VERDICT_REJECT_MARK, strip_verdict_marks)

REPO_DEFAULT = "dhualai/OpenRobotService"
EVAL_DEFAULT = os.path.join("docs", "ai-review", "evaluation.md")
MARK_START = "<!-- ledger:auto:start -->"
MARK_END = "<!-- ledger:auto:end -->"
WORKFLOW = "ai-review.yml"
SENTINEL_BRANCH = "ai-review-go"
TZ_CN = timezone(timedelta(hours=8))
GITHUB_WEB = "https://github.com"

RED_TOTAL_RE = re.compile(
    r"🔴 \*\*(?:发现 (\d+) 项必须采纳|规则快筛命中 (\d+) 项高危)")
GREEN_RE = re.compile(r"🟢 \*\*未发现必须采纳的高危改动\*\*")
SENTINEL_PR_RE = re.compile(r"PR#(\d+)")
# 意见条目行：`- \`path\`：...`；行内钉回为 `- 📍 \`path:line\`：...`，
# 未钉回条目为 `- • \`path\`：...`，快筛评论带行号为 `- \`path\`:line：...`
# （三种 bullet + 行号位置差异均需识别，否则会漏 AI 未钉回项/快筛带行号项）
ITEM_RE = re.compile(r"^- (?:[📍•]\s)?`([^`]+)`(?::\d+)?：(.+)$", re.M)
# 人工判定表行：| 日期 | #PR | 级别 | 摘要(可含 ×N) | 判定 | 备注 |
LEDGER_ROW_RE = re.compile(
    r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*#(\d+)\s*\|\s*([^|]*?)\s*\|\s*"
    r"([^|]*?)\s*\|\s*(有效|误报|无法判定|待判定)?[^|]*\|", re.M)
MULTI_RE = re.compile(r"×\s*(\d+)")
# 判定标记尾注：...（@login 12-03）
VERDICT_META_RE = re.compile(r"（@([^\s）]+)\s+(\d{2}-\d{2})）$")
REJECT_REASON_RE = re.compile(r"❌ \*\*不予采纳\*\*：(.*?)（@[^）]*）$")
LINE_SUFFIX_RE = re.compile(r"^(.*?):(\d+)$")
REPORT_SHA_RE = re.compile(r"\*\*PR #\d+\*\*\s*·\s*`([0-9a-f]{7,40})`")


def gh(args):
    r = subprocess.run(["gh"] + args, capture_output=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError("gh %s: %s" % (" ".join(args), r.stderr[:200]))
    return r.stdout


def parse_ts(s):
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_CN)
    return dt


def fmt_ts(dt):
    return dt.astimezone(TZ_CN).strftime("%m-%d %H:%M")


def week_start_for(created_at):
    """PR 归属的自然周（UTC+8 周一），返回 YYYY-MM-DD。"""
    dt = parse_ts(created_at).astimezone(TZ_CN)
    return (dt.date() - timedelta(days=dt.weekday())).isoformat()


def week_bounds(week_str):
    """自然周 YYYY-MM-DD（必须为周一）→ [since, until) 的 UTC ISO 串。"""
    d = date.fromisoformat(week_str)
    if d.weekday() != 0:
        raise ValueError("--week 需为周一日期（YYYY-MM-DD），实际 %s 是周%d"
                         % (week_str, d.weekday() + 1))
    start = datetime(d.year, d.month, d.day, tzinfo=TZ_CN)
    end = start + timedelta(days=7)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return start.astimezone(timezone.utc).strftime(fmt), \
        end.astimezone(timezone.utc).strftime(fmt)


def recent_weeks_bounds(weeks):
    """近 N 个自然周（含本周）→ since；until 为 None（截至当前）。"""
    if weeks < 1:
        raise ValueError("--weeks 需 >= 1")
    today = datetime.now(TZ_CN).date()
    current_monday = today - timedelta(days=today.weekday())
    earliest = current_monday - timedelta(weeks=weeks - 1)
    start = datetime(earliest.year, earliest.month, earliest.day, tzinfo=TZ_CN)
    return start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), None


def _parse_location_line(location):
    m = LINE_SUFFIX_RE.match(location or "")
    if m and "://" not in location:
        return int(m.group(2))
    return None


def parse_report_items(body, default_level="AI"):
    """解析报告/快筛评论里的意见条目（出现顺序）及行尾处置标记。

    level：条目上方最近组标题决定（快筛命中段=快筛，其余=default_level）；
    verdict：verdict.py / 后台回写打的行尾标记（adopt / reject / None）；
    item_index：该评论内意见条目的 1 基序号（与 verdict.py --item 对齐）。
    """
    items = []
    level = default_level
    idx = 0
    for line in body.splitlines():
        t = line.strip()
        if t.startswith("### 🔴 规则快筛命中"):
            level = "快筛"
        elif t.startswith("### 🔴 必须采纳"):
            level = "AI"
        m = ITEM_RE.match(t)
        if m and not m.group(1).startswith("http"):
            idx += 1
            if VERDICT_ADOPT_MARK in t:
                verdict = "adopt"
            elif VERDICT_REJECT_MARK in t:
                verdict = "reject"
            else:
                verdict = None
            by = None
            reason = None
            meta = VERDICT_META_RE.search(m.group(2))
            if meta:
                by = meta.group(1)
            if verdict == "reject":
                rm = REJECT_REASON_RE.search(m.group(2))
                if rm:
                    reason = rm.group(1).strip()
            desc = strip_verdict_marks(m.group(2)).strip()
            items.append({
                "item_index": idx,
                "level": level,
                "path": m.group(1),
                "line": _parse_location_line(m.group(1)),
                "desc": desc[:110],
                "verdict": verdict,
                "verdict_by": by,
                "verdict_reason": reason,
            })
    return items


def fetch_comments(repo, since):
    """按 since 一次分页拉全仓 issue 评论，返回 {PR号: [评论]}。

    用仓库级 `/issues/comments` 接口替代逐 PR 请求（原来每个 PR 1 次 API，
    400+ PR 每次同步要 400+ 次请求，定时自动同步时易撞 GITHUB_TOKEN 限流）。
    PR 的评论也属于 issue comments，由 issue_url 末尾 /issues/<N> 反查 PR 号。
    """
    grouped = {}
    page = 1
    while True:
        raw = gh(["api",
                  "repos/%s/issues/comments?since=%s&per_page=100&page=%d"
                  "&sort=created&direction=asc" % (repo, since, page)])
        batch = json.loads(raw or "[]")
        if not batch:
            break
        for c in batch:
            m = re.search(r"/issues/(\d+)$", c.get("issue_url") or "")
            if not m:
                continue
            grouped.setdefault(int(m.group(1)), []).append(c)
        if len(batch) < 100:
            break
        page += 1
    return grouped


def fetch(since, until=None):
    """拉 PR / runs / 评论，组装成逐 PR 记录。"""
    repo = os.environ.get("LEDGER_REPO", REPO_DEFAULT)
    prs = json.loads(gh([
        "pr", "list", "--repo", repo,
        "--state", "all", "--limit", "1000",
        "--json", "number,title,author,createdAt,mergedAt,state,headRefName,url"]))
    prs = [p for p in prs if p["createdAt"] >= since
           and (until is None or p["createdAt"] < until)]
    prs.sort(key=lambda p: p["createdAt"])

    runs = json.loads(gh([
        "run", "list", "--repo", repo,
        "--workflow", WORKFLOW, "--limit", "1000",
        "--json", "databaseId,createdAt,conclusion,headBranch,displayTitle"]))

    comments_by_pr = fetch_comments(repo, since)

    # 哨兵触发的深度检视（历史架构）：run 挂在 ai-review-go 分支，
    # 按 displayTitle 的 PR#N 归属
    sentinel_map = {}
    for r in runs:
        if r["headBranch"] != SENTINEL_BRANCH or r["conclusion"] != "success":
            continue
        hit = SENTINEL_PR_RE.search(r["displayTitle"] or "")
        if hit:
            n = int(hit.group(1))
            sentinel_map[n] = sentinel_map.get(n, 0) + 1

    out = []
    for p in prs:
        # runs 归属：同分支且落在 [本 PR 创建, 下一个同分支 PR 创建) 窗口内
        lo, branch = parse_ts(p["createdAt"]), p["headRefName"]
        later = [parse_ts(q["createdAt"]) for q in prs
                 if q["headRefName"] == branch and q["createdAt"] > p["createdAt"]]
        hi = min(later) if later else datetime.now(timezone.utc)
        n_runs = sum(1 for r in runs if r["headBranch"] == branch
                     and lo <= parse_ts(r["createdAt"]) < hi)

        comments = comments_by_pr.get(p["number"], [])
        report_comment = None
        quick_comment = None
        for c in comments:
            body = c.get("body") or ""
            if "ors-ai-review:report" in body:
                report_comment = c
            elif "ors-ai-review:quick" in body:
                quick_comment = c
        used = report_comment or quick_comment
        has_report = report_comment is not None
        layer = None
        comment_id = comment_url = report_sha = None
        items = []
        if used is not None:
            layer = "deep" if has_report else "quick"
            comment_id = used.get("id")
            comment_url = used.get("html_url")
            body = used.get("body") or ""
            items = parse_report_items(
                body, default_level="AI" if has_report else "快筛")
            for it in items:
                it["comment_id"] = comment_id
                it["comment_url"] = comment_url
            sha_m = REPORT_SHA_RE.search(body)
            if sha_m:
                report_sha = sha_m.group(1)

        sentinel = sentinel_map.get(p["number"], 0)
        out.append({
            "pr": p["number"],
            "state": p["state"],
            "title": p["title"][:120],
            "url": p.get("url") or "%s/%s/pull/%d" % (GITHUB_WEB, repo, p["number"]),
            "author": p["author"]["login"],
            "created": p["createdAt"],
            "merged_at": p.get("mergedAt"),
            "head_branch": p["headRefName"],
            "week_start": week_start_for(p["createdAt"]),
            "runs": n_runs,
            "report": has_report,
            "sentinel": sentinel,
            "quick_triggered": bool(n_runs > 0 or sentinel > 0),
            "review_layer": layer,
            "comment_id": comment_id,
            "comment_url": comment_url,
            "report_sha": report_sha,
            "items": items,
        })
    return out


def load_verdicts(eval_path):
    """从 evaluation.md 人工表解析判定：{pr_number: {level: [(verdict, n)]}}"""
    text = open(eval_path, encoding="utf-8").read() if os.path.exists(eval_path) else ""
    table_m = re.search(r"## 观察期意见台账(.*?)\n## ", text, re.S)
    body = table_m.group(1) if table_m else text
    verdicts = {}
    for _date, pr, level, summary, verdict in LEDGER_ROW_RE.findall(body):
        if not verdict:
            continue
        d = verdicts.setdefault(int(pr), {})
        lv = "快筛" if ("快筛" in level or "quick" in level.lower()) else "AI"
        m = MULTI_RE.search(summary)
        d.setdefault(lv, []).append(
            (verdict, int(m.group(1)) if m else 1))
    return verdicts


def render(data, since, verdicts):
    now_cn = datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M")
    total = len(data)
    covered = [d for d in data if d["runs"] > 0 or d["sentinel"] > 0]
    deep = [d for d in data if d["report"]]
    items = [(d["pr"], it) for d in data for it in d["items"]]

    # 准确率以人工判定表为权威（按条数 ×N 加权）；流水表仅展示自动提取的意见
    ok = bad = pending = 0
    for d in verdicts.values():
        for rows in d.values():
            for v, n in rows:
                if v == "有效":
                    ok += n
                elif v == "误报":
                    bad += n
                elif v == "待判定":
                    pending += n
    acc = (1.0 * ok / (ok + bad) * 100) if (ok + bad) else None

    # 按天（UTC+8）汇总
    days = {}
    for d in data:
        day = fmt_ts(parse_ts(d["created"]))[:5]
        k = days.setdefault(day, {"prs": 0, "cov": 0, "deep": 0, "items": 0})
        k["prs"] += 1
        k["cov"] += 1 if (d["runs"] > 0 or d["sentinel"] > 0) else 0
        k["deep"] += 1 if d["report"] else 0
        k["items"] += len(d["items"])

    L = []
    L.append("### 📈 运行台账（自动生成，勿手改）")
    L.append("")
    L.append("> 由 `.github/ai-review/scripts/ledger.py` 维护；口径：快筛自检率 ="
             " 有 run 的 PR / 窗内 PR；准确率 = 已判定意见中「有效」占比"
             "（判定以人工台账为准，待判定不计入）；意见处置 = PR 评论行尾"
             " ✅/❌ 标记（`verdict.py` 打标，重复判定以最新为准）。")
    L.append("")
    L.append("| 指标 | 值 |")
    L.append("|---|---|")
    L.append("| 统计窗 | %s 起（%s 生成，共 %d 个 PR） |"
             % (since[:10], now_cn, total))
    L.append("| 快筛自检率 | %d/%d = %d%% |"
             % (len(covered), total,
                round(100.0 * len(covered) / total) if total else 0))
    L.append("| 深度检视（人工打标/哨兵） | %d 个 PR |" % len(deep))
    L.append("| 红档意见 | %d 条（快筛 %d / AI %d） |"
             % (len(items),
                sum(1 for _, it in items if it["level"] == "快筛"),
                sum(1 for _, it in items if it["level"] == "AI")))
    judged = [it for _, it in items if it.get("verdict")]
    n_adopt = sum(1 for it in judged if it["verdict"] == "adopt")
    n_reject = len(judged) - n_adopt
    if items:
        L.append("| 意见处置 | 已判 %d / %d（采纳 %d · 不予采纳 %d） |"
                 % (len(judged), len(items), n_adopt, n_reject))
    if acc is not None:
        L.append("| 准确率（已判定 %d 条） | 有效 %d / 误报 %d = %d%%；待判定 %d 条 |"
                 % (ok + bad, ok, bad, round(acc), pending))
    else:
        L.append("| 准确率 | 暂无已判定意见 |")
    L.append("")
    L.append("**按天（UTC+8）**：")
    L.append("")
    L.append("| 日期 | PR 数 | 快筛触发 | 深度检视 | 红档意见 |")
    L.append("|---|---|---|---|---|")
    for day in sorted(days):
        k = days[day]
        L.append("| %s | %d | %d | %d | %d |"
                 % (day, k["prs"], k["cov"], k["deep"], k["items"]))
    L.append("")
    gap = [d["pr"] for d in data if not (d["runs"] > 0 or d["sentinel"] > 0)]
    if gap:
        L.append("⚠️ 未触发快筛的 PR：%s（多为上线磨合期；近期若出现需排查触发链路）"
                 % "、".join("#%d" % n for n in gap))
        L.append("")
    if items:
        L.append("**意见流水与判定**：")
        L.append("")
        L.append("| PR | 层 | 条目 | 判定 |")
        L.append("|---|---|---|---|")
        for pr, it in items:
            if it.get("verdict"):
                vtxt = ("✅ 采纳" if it["verdict"] == "adopt"
                        else "❌ 不予采纳")
            else:
                rows = verdicts.get(pr, {}).get(it["level"])
                vtxt = " / ".join("%s（×%d）" % (v, n) for v, n in rows) \
                    if rows else "待判定"
            L.append("| #%d | %s | `%s` %s | %s |"
                     % (pr, it["level"], it["path"], it["desc"], vtxt))
        L.append("")
    return "\n".join(L)


def update_eval(eval_path, block):
    if os.path.exists(eval_path):
        text = open(eval_path, encoding="utf-8").read()
    else:
        text = "# AI Review 误报台账（观察期）\n"
    if MARK_START in text and MARK_END in text:
        pre = text[:text.index(MARK_START)]
        post = text[text.index(MARK_END) + len(MARK_END):]
        text = pre + MARK_START + "\n" + block + "\n" + MARK_END + post
    else:
        anchor = "## 观察期意见台账"
        if anchor in text:
            text = text.replace(anchor,
                                MARK_START + "\n" + block + "\n" + MARK_END
                                + "\n\n" + anchor, 1)
        else:
            text += "\n" + MARK_START + "\n" + block + "\n" + MARK_END + "\n"
    with open(eval_path, "w", encoding="utf-8") as f:
        f.write(text)


def build_payload(data, since, until=None):
    """组装推送给后台的结构化台账 payload。"""
    repo = os.environ.get("LEDGER_REPO", REPO_DEFAULT)
    return {
        "repo": repo,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "since": since,
        "until": until,
        "weeks": sorted({d["week_start"] for d in data if d.get("week_start")}),
        "prs": data,
    }


def push_payload(url, token, payload):
    """POST 台账 JSON 到后台 ingest 接口，返回 (status, body)。"""
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=raw, method="POST",
        headers={"Content-Type": "application/json",
                 "X-AI-Review-Token": token or ""})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.read(4000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(2000).decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 599, str(exc)


def main():
    try:   # GBK 控制台打印 emoji 会崩，强制 UTF-8
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None, help="ISO 时间，如 2026-11-23T06:00Z")
    ap.add_argument("--days", type=int, default=4, help="回看天数（默认 4）")
    ap.add_argument("--week", default=None,
                    help="UTC+8 自然周（周一日期 YYYY-MM-DD）")
    ap.add_argument("--weeks", type=int, default=None,
                    help="近 N 个自然周（含本周）")
    ap.add_argument("--eval", default=EVAL_DEFAULT)
    ap.add_argument("--json", dest="json_out", default=None,
                    help="输出结构化台账 JSON 路径")
    ap.add_argument("--push", default=None, metavar="URL",
                    help="推送到后台 ingest 接口的 URL")
    ap.add_argument("--token", default=None,
                    help="推送 token（默认读环境变量 AI_REVIEW_LEDGER_TOKEN）")
    args = ap.parse_args()

    if args.week:
        try:
            since, until = week_bounds(args.week)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    elif args.weeks:
        try:
            since, until = recent_weeks_bounds(args.weeks)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        until = None
        since = args.since or (
            datetime.now(timezone.utc) - timedelta(days=args.days)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

    data = fetch(since, until)
    verdicts = load_verdicts(args.eval)
    block = render(data, since, verdicts)
    update_eval(args.eval, block)
    print(block)

    payload = build_payload(data, since, until)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print("\n[JSON] 已写入 %s（%d 个 PR）" % (args.json_out, len(data)))
    if args.push:
        token = args.token or os.environ.get("AI_REVIEW_LEDGER_TOKEN", "")
        if not token:
            print("缺少推送 token（--token 或 AI_REVIEW_LEDGER_TOKEN）",
                  file=sys.stderr)
            return 2
        status, body = push_payload(args.push, token, payload)
        if status == 200:
            print("[PUSH] 已写入后台：%s" % body[:300])
        else:
            print("[PUSH] 失败（HTTP %s）：%s" % (status, body[:300]),
                  file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

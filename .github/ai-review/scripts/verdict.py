#!/usr/bin/env python3
"""AI Review 意见处置：在 PR 检视报告/快筛评论上打「采纳 / 不予采纳」标记。

用法（本地，gh 已登录；GH_TOKEN 存在时走 API）：
  python verdict.py --pr 607 --list
  python verdict.py --pr 607 --item 1 --adopt
  python verdict.py --pr 607 --item 2 --reject --reason "上游已统一校验"
  python verdict.py --pr 607 --item 1 --adopt --layer quick
  python verdict.py --pr 607 --item 1 --adopt --dry-run

标记直接追加在对应意见行尾，重复判定覆盖旧标记：
  ... ✅ **采纳**（@junlei.zhang 12-03）
  ... ❌ **不予采纳**：原因（@junlei.zhang 12-03）

口径：
- 采纳 = 意见成立且将处理；不予采纳 = 不按意见处理，必须给原因
  （原因可写「误报：...」或「报对但不改：...」，复盘时据此区分）；
- 默认操作深度检视报告（ors-ai-review:report），无报告自动回落快筛
  评论（ors-ai-review:quick），也可用 --layer 显式指定；
- AI 重新检视（synchronize 升级）会整体更新报告评论，旧标记随旧报告
  被覆盖，需按新报告重判；
- ledger.py 解析行尾标记汇总「意见处置」进度，无需二次誊写台账。

安全：仅标准库；token 不落日志；reason 单行化后写入（GitHub 渲染侧
再兜底剥离危险标签）。
"""
import argparse
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from ai_review_common import gh_api, strip_verdict_marks

REPO_DEFAULT = "dhualai/OpenRobotService"
MARKERS = {"deep": "ors-ai-review:report", "quick": "ors-ai-review:quick"}
EXIT_OK, EXIT_ERROR, EXIT_USAGE = 0, 1, 2

# 意见条目行：深度报告 `- \`path\`：...` / 行内钉回 `- 📍 \`path:line\`：...`
ITEM_LINE_RE = re.compile(r"^- (?:📍 )?`([^`]+)`：")

# 分组标题：### 🔴 必须采纳 / **🟡 选择采纳（建议关注）**
SECTION_RE = re.compile(r"^(?:### |\*\*)[🔴🟡🟢]")


def _now_cn():
    return datetime.now(timezone(timedelta(hours=8))).strftime("%m-%d")


def _fetch_comments(repo, pr, token):
    """拉全部 issue 评论（分页），返回 (评论列表, 状态码)。"""
    out, page = [], 1
    while True:
        status, batch = gh_api(
            repo, "issues/%s/comments?per_page=100&page=%d" % (pr, page), token)
        if status != 200 or not isinstance(batch, list):
            return out, status
        out.extend(batch)
        if len(batch) < 100:
            return out, 200
        page += 1


def find_comment(comments, layer):
    """找指定层标记的最新一条评论（sticky 更新语义），找不到返回 None。"""
    marker = MARKERS[layer]
    hit = None
    for c in comments:
        if marker in (c.get("body") or ""):
            hit = c
    return hit


def resolve_comment(comments, layer):
    """按层取评论；deep 缺失时自动回落 quick（返回评论, 实际层）。"""
    hit = find_comment(comments, layer)
    if hit:
        return hit, layer
    if layer == "deep":
        hit = find_comment(comments, "quick")
        if hit:
            return hit, "quick"
    return None, layer


def item_rows(body):
    """意见条目行号列表（0 基，红→黄→绿出现顺序）。"""
    return [i for i, ln in enumerate(body.split("\n"))
            if ITEM_LINE_RE.match(ln.strip())]


def build_tail(kind, reason, by, date):
    if kind == "adopt":
        return " ✅ **采纳**（@%s %s）" % (by, date)
    r = (reason or "").strip().replace("\n", " ")
    return " ❌ **不予采纳**：%s（@%s %s）" % (r, by, date)


def apply_verdict(body, idx, kind, reason, by, date=None):
    """给第 idx（1 基）条意见打标，返回新 body；越界抛 IndexError。"""
    lines = body.split("\n")
    rows = item_rows(body)
    if idx < 1 or idx > len(rows):
        raise IndexError("条目序号 %d 超出范围（共 %d 条）" % (idx, len(rows)))
    pos = rows[idx - 1]
    lines[pos] = (strip_verdict_marks(lines[pos])
                  + build_tail(kind, reason, by, date or _now_cn()))
    return "\n".join(lines)


def list_items(body):
    """列出意见条目：[(序号, 档位 emoji, 行文本)]，供 --list 展示。"""
    out, section = [], ""
    for i, ln in enumerate(body.split("\n")):
        t = ln.strip()
        if SECTION_RE.match(t):
            section = t.strip("*# ").split("（")[0][:16]
        if ITEM_LINE_RE.match(t):
            out.append((len(out) + 1, section or "意见", t))
    return out


def _current_login():
    """判动人：gh 登录名；不可用时 unknown。"""
    try:
        r = subprocess.run(
            ["gh", "api", "user", "--jq", ".login"],
            capture_output=True, encoding="utf-8", errors="replace")
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except OSError:
        pass
    return "unknown"


def _gh_token():
    """token 来源：环境变量 GH_TOKEN → gh CLI 登录态（本地跑用）。"""
    t = os.environ.get("GH_TOKEN", "")
    if t:
        return t
    try:
        r = subprocess.run(["gh", "auth", "token"], capture_output=True,
                           encoding="utf-8", errors="replace")
        if r.returncode == 0:
            return r.stdout.strip()
    except OSError:
        pass
    return ""


def _save_comment(repo, comment_id, body, token):
    status, _ = gh_api(repo, "issues/comments/%d" % comment_id, token,
                       method="PATCH", body={"body": body})
    return status in (200, 201)


def main():
    try:   # GBK 控制台打印 emoji 会崩，强制 UTF-8
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    ap = argparse.ArgumentParser(description="AI 检视意见处置打标")
    ap.add_argument("--pr", default=os.environ.get("PR_NUMBER", ""))
    ap.add_argument("--repo", default=os.environ.get("REPO", REPO_DEFAULT))
    ap.add_argument("--list", action="store_true", help="列出意见条目")
    ap.add_argument("--item", type=int, default=None, help="条目序号（--list 查看）")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--adopt", action="store_true", help="采纳")
    g.add_argument("--reject", action="store_true", help="不予采纳（需 --reason）")
    ap.add_argument("--reason", default=None, help="不予采纳原因（必填 when --reject）")
    ap.add_argument("--layer", choices=("deep", "quick"), default="deep")
    ap.add_argument("--by", default=None, help="判动人（默认 gh 登录名）")
    ap.add_argument("--dry-run", action="store_true", help="只打印新评论体")
    args = ap.parse_args()

    if not args.pr:
        print("缺少 --pr（或环境变量 PR_NUMBER）", file=sys.stderr)
        return EXIT_USAGE
    # 参数互锁先行校验（fail fast，不触网）
    if args.item is None and not args.list:
        print("请用 --item 指定条目（先 --list 查看），或 --list 仅浏览",
              file=sys.stderr)
        return EXIT_USAGE
    if args.item is not None:
        if not args.adopt and not args.reject:
            print("请指定 --adopt 或 --reject", file=sys.stderr)
            return EXIT_USAGE
        if args.reject and not (args.reason or "").strip():
            print("不予采纳必须补充原因：--reason \"...\"", file=sys.stderr)
            return EXIT_USAGE
    token = _gh_token()

    comments, status = _fetch_comments(args.repo, args.pr, token)
    if status != 200:
        print("拉取评论失败：HTTP %s" % status, file=sys.stderr)
        return EXIT_ERROR
    comment, layer = resolve_comment(comments, args.layer)
    if comment is None:
        print("该 PR 无 AI 检视评论（快筛未命中或深度检视未跑）", file=sys.stderr)
        return EXIT_ERROR
    body = comment.get("body") or ""

    if args.list:
        rows = list_items(body)
        if not rows:
            print("评论中未解析到意见条目（可能是 clean 报告）")
            return EXIT_OK
        print("PR #%s · %s 层评论（共 %d 条意见）：" % (args.pr, layer, len(rows)))
        for n, sec, text in rows:
            print("  %2d. [%s] %s" % (n, sec, text[:100]))
        return EXIT_OK

    by = args.by or _current_login()
    try:
        new_body = apply_verdict(
            body, args.item, "adopt" if args.adopt else "reject",
            args.reason, by)
    except IndexError as exc:
        print(str(exc), file=sys.stderr)
        print("提示：先跑 --list 查看条目序号", file=sys.stderr)
        return EXIT_USAGE

    if args.dry_run:
        print(new_body)
        return EXIT_OK
    ok = _save_comment(args.repo, comment["id"], new_body, token)
    if ok:
        print("已标记：%s" % ("✅ 采纳" if args.adopt else "❌ 不予采纳"))
        print("  %s" % comment.get("html_url", ""))
        return EXIT_OK
    print("评论更新失败", file=sys.stderr)
    return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())

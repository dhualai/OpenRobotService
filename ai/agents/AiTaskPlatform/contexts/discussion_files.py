"""讨论区附件的单次归一化、记忆分流和日志上下文。"""

import os
import shutil
from contextlib import contextmanager
from dataclasses import dataclass

from ai.agents.AiTaskPlatform.attachments.utils import attachment_kind, normalize_attachment
from ai.agents.AiTaskPlatform.contexts import build_img_ctx, build_task_ctx
from ai.core.logging import get_logger

logger = get_logger("TASK_AGENT")


@contextmanager
def temporary_logs():
    """附件解压和现场取证共用本轮目录清单，取消、异常、跳过调度也要释放。"""
    dirs = []
    try:
        yield dirs
    finally:
        for directory in dirs:
            shutil.rmtree(directory, ignore_errors=True)


def _quoted_files(quote):
    items = (quote or {}).get("attachments")
    if not items:
        return []
    try:
        from ai.core.task_adapter import normalize_comment_attachments
        return normalize_comment_attachments(items)
    except Exception as exc:
        logger.warning(f"[discuss] 引用附件读取失败: {type(exc).__name__}")
        return []


@dataclass
class DiscussionFiles:
    files: list[dict]
    quoted_paths: set[str]
    kinds: dict[str, str]
    memory: dict[str, dict]
    new: list[dict]

    @classmethod
    def prepare(cls, ctx, quote):
        """quote 只接收入口已验证属于当前工单的公开评论。"""
        by_path, kinds, memory, new = {}, {}, {}, []
        quoted = set()
        memo = getattr(ctx, "attachment_analysis", None) or {}
        for items, is_quote in ((ctx.attachments or [], False), (_quoted_files(quote), True)):
            for raw in items:
                att = normalize_attachment(raw)
                if not att:
                    continue
                key = att["object_path"]
                if is_quote:
                    quoted.add(key)
                if key in by_path:
                    continue
                by_path[key] = att
                kind = kinds[key] = attachment_kind(att["filename"], key)
                rec = memo.get(key) if isinstance(memo, dict) else None
                if isinstance(rec, dict) and rec.get("analyzed"):
                    memory[key] = {"filename": att["filename"], "kind": rec.get("kind") or kind,
                                   "summary": rec.get("summary") or ""}
                else:
                    new.append(att)
        ctx.attachments = list(by_path.values())
        return cls(ctx.attachments, quoted, kinds, memory, new)

    @property
    def images(self):
        return [a for a in self.files if self.kinds[a["object_path"]] == "image"]

    @property
    def known_text(self):
        labels = {"image": "图片", "log": "日志", "doc": "文档"}
        return "\n".join(
            f"- [{labels.get(r['kind'], r['kind'])}] {r['filename']}: {r['summary'] or '（已分析）'}"
            for r in self.memory.values()
        ) or "（无）"

    @property
    def new_text(self):
        return "\n".join(
            f"- {self.kinds[a['object_path']]}: {a['filename']}" for a in self.new
        ) or "（无）"

    def inventory(self, has_logs):
        if not self.files:
            return "工单附件清单：空（没有可下载的文件）"
        rows = [f"工单附件清单（共 {len(self.files)} 个，已从存储读到）："]
        for att in self.files:
            name = att["filename"]
            chat = "对话记录" in name or "chat_record" in name.lower()
            extra = "（摇人吧转工单的聊天记录，不是车端/服务端日志）" if chat else ""
            rows.append(f"- [{self.kinds[att['object_path']]}] {name}{extra}")
        rows.append("其中含可分析的日志文件，应派 log_analyze。" if has_logs else
                    "没有 .log/.zip 等现场日志，不能做日志逐行分析；有文档则应派 attachment_parse 读内容。")
        return "\n".join(rows)

    def memory_updates(self, results):
        """文本提取只供本轮参考。仅持久化能定位到单份附件的分析结论。"""
        updates = {}
        for name in ("image_analyze", "log_analyze"):
            result = results.get(name) or {}
            if not result.get("ok"):
                continue
            summaries = (result.get("meta") or {}).get("attachment_summaries") or {}
            for key, summary in summaries.items():
                if key in self.kinds and isinstance(summary, str) and summary.strip():
                    updates[key] = {"kind": self.kinds[key], "summary": summary.strip()[:800]}
        return updates

    def bind(self, runtime, ctx, task_id, comment_lines, extract_logs):
        # 已解读图片默认复用摘要，历史文档和日志仍提供原件供复查。
        reread = [a for a in self.files if a["object_path"] in self.memory
                  and self.kinds[a["object_path"]] != "image"]
        runtime.update(
            attachments=self.new + reread, all_attachments=self.files, attachment_memory=self.memory,
            task_context=build_task_ctx(
                ctx, discussion="\n".join(comment_lines),
                attachment_summaries=[f"{r['filename']}: {r['summary']}" for r in self.memory.values()],
                project_facts=_log_site_facts(getattr(ctx, "project_id", "") or ""),
            ),
        )
        if not self.files:
            return
        runtime["img_ctx"] = build_img_ctx(ctx)
        sources = runtime["log_sources"] = {}
        for att in self.files:
            try:
                paths, dirs = extract_logs([att], task_id)
                runtime.setdefault("_tmp_dirs", []).extend(dirs or [])
                for path in paths or []:
                    if path:
                        sources.setdefault(path, att["object_path"])
            except Exception as exc:
                logger.warning(f"[discuss] 日志提取失败 task={task_id}: {type(exc).__name__}")
        if sources:
            try:
                from ai.agents.AiTaskPlatform.log_analyzer.sub_agent import order_logs_for_analysis
                unique = {}
                for path in sources:
                    unique.setdefault(os.path.normcase(os.path.abspath(path)), path)
                hint = " ".join(filter(None, [runtime.get("user_query"), ctx.title,
                                              ctx.description, ctx.problem_summary]))
                ordered = order_logs_for_analysis(list(unique.values()), hint)
                if ordered:
                    runtime.update(log_paths=ordered, log_path=ordered[0])
            except Exception as exc:
                logger.warning(f"[discuss] 日志排序失败 task={task_id}: {type(exc).__name__}")


def _log_site_facts(project_id: str) -> str:
    """车型与调度版本。读不到就空着，不阻断讨论。"""
    if not (project_id or "").strip():
        return ""
    try:
        from ai.agents.AiTaskPlatform.capabilities.tools.project_info import site_facts_for_log
        return site_facts_for_log(project_id)
    except Exception as exc:
        logger.warning(f"[discuss] 现场档案读取失败: {type(exc).__name__}")
        return ""

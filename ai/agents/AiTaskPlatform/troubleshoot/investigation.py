"""调度排查。待核前提与工具观测分开保存，只有后者能提供引文。"""
from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from ai.core.logging import get_logger
from ai.core.usp_knowledge import knowledge_path

from .scheduling_expert import SchedulingExpert
from .reply_validation import (
    RESPONSES, _comparison, _normalized, _public_text, _question, _safe_check, _target,
    _without_repeat, check_request, supported_fields, validate_draft,
)

logger = get_logger("TASK_AGENT")
MAX_TURNS = 4
TOOLS = {
    "usp_log_window": "现场日志取证", "usp_vehicle_state": "现场车态", "usp_ray_status": "现场Ray服务状态",
    "log_analyze": "日志分析", "image_analyze": "图片分析", "attachment_parse": "附件分析",
    "retrieve_history": "历史相似工单", "retrieve_kb": "知识库参考", "retrieve_troubleshooting": "排查树",
    "project_info": "项目现场信息", "discussion_read": "讨论记录", "code_search": "代码检索", "ticket_ref": "关联工单",
}
REFERENCE = {"retrieve_history", "retrieve_kb", "retrieve_troubleshooting", "project_info",
             "code_search", "ticket_ref"}


def _ids(values):
    return [str(v) for v in (values or []) if re.fullmatch(r"[\w.:|\-]{1,64}", str(v))][:6]


def _time(value):
    return str(value) if re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d)?", str(value)) else ""


def observation(tool: str, result: dict) -> dict:
    """禁止复制正文、错误详情、临时路径、整份 meta 或模型生成的结论。"""
    m = result.get("meta") or {}
    out = {"tool": tool, "status": "未取得"}
    if not result.get("ok", True):
        if m.get("blocked") == "quota":
            out["status"] = "配额限制未执行"
        elif m.get("blocked") == "deadline":
            out["status"] = "超时未执行"
        if m.get("need") in ("time", "vehicle"):
            out["need"] = m["need"]
        return out
    if not str(result.get("text") or "").strip():
        return out
    if tool == "attachment_parse" and m.get("extracted_paths") == []:
        out["status"] = "未取得附件正文"
        return out
    out["status"] = "参考资料" if tool in REFERENCE else "有输出待核"
    if tool in REFERENCE:
        if m.get("count") == 0:
            out["status"] = "检索未命中"
        return out
    if tool == "usp_ray_status" or m.get("mode") in ("live", "latest"):
        out["status"] = "仅查询当时状态" if m.get("mode") != "latest" else "仅最新记录"
        return out
    for key in ("vehicles", "tasks"):
        if m.get(key):
            out[key] = _ids(m[key])
    window = m.get("window")
    if isinstance(window, dict) and _time(window.get("start")) and _time(window.get("end")):
        out["window"] = [_time(window["start"]), _time(window["end"])]
    if tool == "usp_log_window":
        counts = m.get("hits") or {}
        if anchor := _time(m.get("anchor")):
            out["at"] = anchor
        if m.get("links"):
            out["links"] = m["links"][:4]
        out["hits"] = {k: int(counts[k]) for k in _ids(counts)}
        out["status"] = ("有命中" if any(counts.values()) else
                         "窗口内未命中" if counts else "窗口无来源")
        if m.get("truncated") or m.get("incomplete") or len(counts) > len(out["hits"]):
            out["partial"] = True
    elif tool == "usp_vehicle_state" and m.get("mode") == "historical":
        out["at"] = _time(m.get("at"))
        if type(m.get("lookback_minutes")) is int:
            out["lookback_minutes"] = m["lookback_minutes"]
        out["sources"] = [k for k in ("mqtt_state", "dynamic_map") if (m.get("found") or {}).get(k)]
        out["status"] = "有历史车态" if out["sources"] else "回溯未命中"
    elif tool == "log_analyze":
        # 切窗或解压后行号仅对分析输入有效，不能声称是原压缩包行号。
        out["input_lines"] = [e["line"] for e in m.get("evidence") or []
                              if isinstance(e, dict) and type(e.get("line")) is int and e["line"] > 0][:6]
        filename = Path(str(m.get("log_file") or "").replace("\\", "/")).name
        if re.fullmatch(r"[\w.\- ()]{1,80}", filename):
            out["file"] = filename
        if m.get("need_feed") or m.get("fallback"):
            out["partial"] = True
    return out


HISTORICAL = {"usp_log_window", "usp_vehicle_state", "log_analyze"}


def _historical_hit(record):
    return not record.get("partial") and bool(
        record.get("input_lines") or record.get("sources") or any(record.get("hits", {}).values()))


def evidence_index(turns, archived=()):
    """最近一次核实的历史取证位置。保留原评论引用，不保存日志正文或模型结论。"""
    index = {(r["comment"], r.get("source_id", r["tool"])): r for r in archived}
    for turn in turns:
        for record in turn.get("archive") or ():
            if isinstance(record, dict) and type(record.get("comment")) is int and record.get("tool"):
                index.setdefault((record["comment"], record.get("source_id", record["tool"])), record)
        if turn.get("progress") == "new" or turn.get("response") == "corrected":
            index.clear()
        for record in turn.get("observations") or ():
            if not isinstance(record, dict) or record.get("tool") not in HISTORICAL or not _historical_hit(record):
                continue
            source = record.get("source_id", record["tool"])
            index[turn["comment"], source] = {**record, "comment": turn["comment"]}
    # 相同取证位置只保留最近一次，跨平台编号独立保留。
    distinct = {}
    for record in sorted(index.values(), key=lambda r: r["comment"], reverse=True):
        key = tuple(str(record.get(k)) for k in ("tool", "window", "at", "vehicles", "tasks",
                                                 "file", "input_lines", "links", "sources", "hits"))
        distinct.setdefault(key, record)
    rows = list(distinct.values())
    return rows[:4] + sorted(rows[4:], key=lambda r: not r.get("links"))[:4]


def compact_turns(ordered):
    """索引只随同环境最早的保留轮次移动，不复制正文，也不跨纠正或新问题。"""
    kept = ordered[-MAX_TURNS:]
    for old in ordered[:-MAX_TURNS]:
        for i, turn in enumerate(kept):
            if old.get("env") != turn.get("env"):
                continue
            if (turn.get("progress") != "new" and turn.get("response") != "corrected"
                    and turn.get("correction_revision") == old.get("correction_revision")):
                if archive := evidence_index([old], turn.get("archive", ())):
                    kept[i] = {**turn, "archive": archive}
            break
    return kept


def supports_check(tool, result):
    """未命中说明、实时探针和不完整窗口不能充当事故证据。"""
    if not isinstance(result, dict) or not result.get("ok", True) or not str(result.get("text") or "").strip():
        return False
    if tool in HISTORICAL:
        try:
            return _historical_hit(observation(tool, result))
        except (TypeError, ValueError, AttributeError):
            return False
    if tool == "attachment_parse":
        meta = result.get("meta") or {}
        return isinstance(meta, dict) and meta.get("extracted_paths") != []
    return tool == "image_analyze"


FIELDS = {
    "scope": "先根据业务对象、上下游交接和用户意图判断。USP 调度故障填 usp，其他产品或纯咨询填 other，尚无法判断填 unknown。不可根据候选目录推定归属。",
    "step": "下一步核实的环节 ID，无匹配留空",
    "observed_step": "材料直接描述的环节，包括现场转述；未知用 unknown，不能从待核项反推",
    "pending": "尚待验证的短问题，当前检查对应的问题放第一项。保留未解依赖，纠正后重新审视。不含编号、原文或个人信息",
    "addressed": "确实收到直接答复时复制对应的旧问题，否则留空。仅作反馈索引，不代表已核实",
    "response": "只描述对上次公开建议的反馈：answered 已回答，corrected 前提被纠正，blocked 材料不可得，partial 部分回应，none 未回应或首次。即使未回应，也要独立评估新线索并填写delta",
    "progress": "默认 continue。只有人工明确另问独立问题才填 new。新现象、新假设、换排查环节仍是续查",
    "switch_quote": "仅换题时逐字摘录人工要求切换问题的措辞，与同一条补充中的 delta 不重叠，不能用故障描述代替，无则留空",
    "delta": "有新增线索填对应的本轮 input_ 编号（仅内部使用），工程师纠正填 correction。换题时改填同一条新消息中的原文短句。没有新线索留空",
    "basis": "已实际支持判断的本轮工具名，逗号分隔；仅有题面时留空",
    "comparison": "核对的两侧记录名，用｜分隔，不含标识值。相同对照沿用原名，无则留空",
    "reply": "直接告诉工程师本次观测能说明什么、还分不清什么。不假称已取证，不引用敏感原文。",
    "check": "接着给出最有区分力的只读检查或问题，说明不同结果的含义。无需重复判断。",
}
ASSESSMENT_SCHEMA = {
    "type": "object",
    "properties": {key: {"type": "string", "description": label} for key, label in FIELDS.items()},
    "required": ["scope", "step", "reply", "check", "pending", "delta", "response"],
}

ASSESSMENT_SCHEMA["properties"]["pending"].update(
    type="array", items={"type": "string"}, maxItems=MAX_TURNS,
)
ASSESSMENT_SCHEMA["properties"]["terminal"] = {
    "type": "string", "description": (
        "仅当 check 需要终端复查，单独填写一条原生命令，不带代码围栏。可原样选用指南脚本并替换容器名，"
        "或用现场文件组合 docker exec 容器 tail -n 500 文件 | grep -F -- '实际编号' | tail -n 20。"
        "check 说明执行位置和结果含义。无需命令则留空。"
    ),
}

CLAIM = {"type": "string", "enum": ["reported", "observed", "hypothesis", "exclusion"],
         "description": "按最强判断标注：exclusion 排除，hypothesis 归因，observed 工具观测，reported 转述及其局限。"}
ROUTES = {
    "type": "array",
    "description": "分支 [{when:可能的结果,step:环节编号或空,check:下一步只读查法}]，可在本环节或跨环节。",
    "items": {"type": "object", "required": ["when", "check"],
              "properties": {"when": {"type": "string", "maxLength": 72}, "step": {"type": "string"},
                             "check": {"type": "string", "maxLength": 240}}},
}
EXCLUSIONS = {
    "type": "array",
    "description": "逐项标注本轮想排除的解释，即使 claim 是转述。无则 []。"
                   "[{direction:假设,scope:涉及对象或时段,field:观测项,expected:假设成立必有的现象,"
                   "quote:与之矛盾的本轮人工原话或工具引文，缺证留空}]。只填直接矛盾，不以没查到为反证。",
    "items": {"type": "object", "required": ["direction", "scope", "field", "expected", "quote"],
              "properties": {k: {"type": "string", "maxLength": 120}
                             for k in ("direction", "scope", "field", "expected", "quote")}},
}

CAUSAL_CONTEXT = (
    "作为调度总专家，沿任务链区分观测位置和下一处待核交接。状态由谁产生、谁消费、谁展示？"
    "把观测放到对应的一侧，核对对象、时间、版本及适用条件。配置描述预期，运行记录才能说明本次采用了什么。"
    "考虑另一种仍能产生同一现象的机制。若它成立，在哪个交接会看到不同记录？"
    "只有同一实例的直接观测与该机制必然产生的结果矛盾，才足以在该范围排除它。"
    "用记录缺失做反证还需知道该事件必然留痕且查询覆盖完整。否则可调整排查顺序，保留未核条件。"
    "优先选择能区分这些解释的下一步，说明不同结果各自支持什么。"
)

REPLY_RULES = CAUSAL_CONTEXT + """
只提炼本单同一对象、同次执行的可核验记录。工程师反馈用于推进排查，手册与历史仅提供假设。
只保留能改变判断的差异。没有依据不推断根因，不凑建议，不索取整包日志、报文或凭据，不建议改变现场。
"""


_MEANINGS = Path(__file__).with_name("evidence_meanings.json")


def _read_meanings():
    """解释资料不可用时，仍保留原始环节及取证条件。"""
    try:
        groups = json.loads(_MEANINGS.read_text("utf8"))
        return {s: text for ids, text in groups.items() if isinstance(text, str) for s in ids.split()}
    except (OSError, ValueError, AttributeError):
        logger.warning("[investigation] 缺少有效的业务解释，沿用环节资料")
        return {}


@lru_cache(maxsize=2)
def _snapshot(path: Path, modified: int):
    return json.loads(path.read_text("utf8"))


@lru_cache(maxsize=2)
def _guide(path: Path, modified: int):
    """只取环节、分支和查证条件。案例答案和人员信息不进入规划。"""
    data = _snapshot(path, modified)
    if data.get("schema", 1) != 1:
        raise ValueError("不支持的 USP 知识版本")
    steps = {}
    # 用稳定环节编号关联通用解释，不用题面词语选择业务分支。
    by_step = _read_meanings()
    for key, item in data["steps"].items():
        steps[key] = {k: item[k] for k in (
            "name", "prerequisite", "influences", "lookup", "sources",
            "whenConfirmed", "alternative", "minimumEvidence",
        )}
        steps[key]["limits"] = item.get("boundary", "")
        meaning = item.get("interpretation")
        steps[key]["interpretation"] = meaning.strip() if isinstance(meaning, str) and meaning.strip() else by_step.get(key, "")
        steps[key]["keys"] = item.get("keys", "")
        steps[key]["_skills"] = list(item.get("skills") or [])
        steps[key]["_source_keys"] = tuple(item["sources"])
        steps[key]["sources"] = [data.get("sources", {}).get(s, s) for s in item["sources"]]
        steps[key]["features"] = [
            f"{fid} {data['features'][fid]['name']}" for fid in item.get("features", [])
            if fid in data.get("features", {})
        ]
        steps[key]["incoming"] = []
        steps[key]["_producers"] = {}
        steps[key]["mechanisms"] = []
    for edge in data.get("edges", []):
        start, end = edge["start"], edge["end"]
        if start in steps and end in steps:
            field = "diagnostic_links" if edge["basis"] == "非调用关系" else "incoming"
            if field == "incoming":
                steps[end]["_producers"].setdefault(start, []).append(
                    f"{edge['kind']}：{edge['condition']}（{edge['basis']}）"
                )
                steps[start].setdefault("outgoing", []).append(
                    f"{end} {steps[end]['name']} · {edge['kind']}：{edge['condition']}（{edge['basis']}）"
                )
            steps[end].setdefault(field, []).append(
                f"{start} {steps[start]['name']} · {edge['kind']}：{edge['condition']}（{edge['basis']}）"
            )
    SchedulingExpert.index(steps, data["groups"])
    routes = dict.fromkeys(name + "：" + "→".join(nodes)
                           for step in steps.values() for name, nodes in step["_chains"])
    catalog = "、".join(k + v["name"] for k, v in steps.items()) + "\n" + "；".join(routes)
    mechanisms = {}
    for key, item in data.get("mechanisms", {}).items():
        fields = ("name", "producer")
        if (item.get("steps") and all(s in steps for s in item["steps"])
                and all(isinstance(item.get(k), str) and item[k].strip() for k in fields)):
            mechanisms[key] = {k: item[k] for k in fields}
            for step in item["steps"]:
                steps[step]["mechanisms"].append(key)
    # 分开编码，避免长功能描述淹没环节本身。检索材料不传给回复模型。
    for key, step in steps.items():
        features = [data["features"][fid] for fid in data["steps"][key].get("features", [])
                    if fid in data.get("features", {})]
        scopes = [f["name"] + " " + (f.get("scope") or "") for f in features]
        causes = [mechanisms[m]["name"] + " " + mechanisms[m]["producer"] for m in step["mechanisms"]]
        step["_search"] = (
            " ".join([step["name"], *(f["name"] for f in features), step["prerequisite"], step["influences"]]),
            " ".join([step["name"], step["prerequisite"], step["influences"], step["lookup"]]),
            " ".join([step["name"], *scopes]),
            " ".join([step["name"], step["minimumEvidence"], step["interpretation"], *causes]),
        )
    return steps, catalog, mechanisms


def _fingerprint(result):
    return hashlib.sha256(str(result["text"]).strip().encode("utf8", "replace")).hexdigest()


def _product_cards(data):
    cards = {}
    if not isinstance(data, dict):
        return cards
    for item in data.values():
        if not isinstance(item, dict):
            continue
        name, scope = item.get("name"), item.get("scope")
        if not all(isinstance(v, str) and v.strip() and len(v) <= 300 for v in (name, scope)):
            continue
        question = item.get("question")
        search = question if isinstance(question, str) and question.strip() else name
        version = item.get("first_release_version") or "未知"
        cards[(search, name + " " + scope)] = f"{name}（首发记录 {version}）｜{scope}"
    return cards


class Investigation:
    def __init__(self, domain, previous, env_id, *, additions=(), correction=None):
        self.domain = domain
        self.env = env_id
        # 诊断可以跨平台推进，例如规划→车辆适配，不能按首轮子领域截断。
        self.turns = [r for r in previous if r.get("env") == env_id]
        self.correction_revision = (correction or {}).get("revision", 0)
        self.correction_note = (correction or {}).get("note") or ""
        self.correction_changed = bool(self.correction_revision and not any(
            t.get("correction_revision") == self.correction_revision for t in self.turns))
        for index in range(len(self.turns) - 1, -1, -1):
            if self.turns[index].get("progress") == "new":
                self.turns = self.turns[index:]
                break
        self.assessment = {}
        self.archive = [] if self.correction_changed else evidence_index(
            [t for t in self.turns if type(t.get("comment")) is int])
        reported = self.turns[-1].get("reported") if self.turns else None
        self.reported = [q for v in reported[-MAX_TURNS:] if (q := _question(v))] if isinstance(reported, list) else []
        self.pending = []
        for turn in reversed(self.turns):
            if isinstance(turn.get("pending"), list):
                self.pending = [q for value in turn["pending"][:MAX_TURNS] if (q := _question(value))]
                break
        # 只由上一版纠正移出的疑问，在替换或撤回时重新交给规划器判断。
        replaced = self.turns[-1].get("replaced") if self.turns else None
        if not isinstance(replaced, list):
            replaced = [replaced]  # 兼容旧版单条纠正
        self.replaced = [q for v in replaced[:MAX_TURNS] if (q := _question(v))]
        if self.correction_changed:
            self.pending = list(dict.fromkeys([q for q in self.replaced if q not in self.reported] + self.pending))
            self.replaced = []
        self.fingerprints = {}
        self._planned_results = {}
        self.terminal = None
        self._visible_discussion = ""
        self._prior_pending = None
        self.seen = {fp for turn in self.turns for fp in turn.get("fingerprints", [])}
        self.records = []
        self.citable = set()
        self.supplements = ()
        self.additions = tuple(s for s in additions if isinstance(s, str) and s.strip())
        self.inputs = {f"input_{i}": text[-300:] for i, text in enumerate(self.additions[-4:], 1)}
        self.steps, self.catalog, self.mechanisms = {}, "", {}
        self.brief = None
        self.scope = None
        self.discussion_draft = None
        self.discussion_routes = []
        self.candidates = ()
        self.chain_steps = ()
        self.semantic_rank = {}
        self.products = {}
        self.product_context = ""
        if not domain:
            return
        try:
            path = knowledge_path("USP_INVESTIGATION_FILE")
            if path and path.is_file():
                modified = path.stat().st_mtime_ns
                self.steps, self.catalog, self.mechanisms = _guide(path, modified)
                self.products = _product_cards(_snapshot(path, modified).get("products"))
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            logger.warning("[investigation] 可选关系资料无效，沿用领域手册")

    @property
    def expert(self):
        return SchedulingExpert(self.steps)

    async def prepare(self, title, description, query, discussion="", *, consultation=False):
        """只用本地向量索引选证据卡。一次请求内不重复检索，不按相似度定因。"""
        self._visible_discussion = "\n".join(filter(None, (discussion, query)))
        self.product_context = ""
        self.chain_steps = ()
        self.candidates = ()
        self.brief = None
        if not self.steps:
            return
        views = {text for step in self.steps.values() for text in step["_search"]}
        texts = sorted(views.union(*self.products), key=len)
        # 避免短追问覆盖原始对象，同时让工程师的新证据有机会改变方向。
        subject = f"{title or ''} {(description or '')[:320]}".strip()
        latest = " ".join(self.additions[-2:]) or query or discussion or ""
        if self.correction_changed and self.correction_note:
            latest = f"{latest[-120:]} {self.correction_note[:139]}"
        # 题面与本轮问题分别编码，避免宽泛标题在两个视角中重复计权。
        current = (latest if self.correction_changed else query or latest).strip()[-260:]
        target = self.turns[-1].get("target") if self.turns and not self.correction_changed else None
        # 咨询优先回答当前问题。故障保留题面与反馈的联合视角，避免短追问丢掉原始对象。
        contextual = f"{target or subject[:180]} {latest[-260:]}".strip()
        queries = [subject, current or subject] if consultation else [subject, contextual]
        if consultation and (target or self.additions[:-1]):
            queries.append(contextual)
        elif not consultation and (self.additions or self.turns):
            queries.append(latest[-260:].strip())
        previous = None if self.correction_changed else next(
            (t.get("step") for t in reversed(self.turns) if t.get("step") in self.steps), None)
        self.semantic_rank = {}
        try:
            from ai.core.embed import get_embed_client
            client = await get_embed_client()
            vectors = dict(zip(texts, await client.embed_batch(texts), strict=True))
            original, focus, *extra = await client.embed_batch(queries)
            # 每个环节四个视角等权，避免仅凭某段通用解释占据前列。
            profile = {k: sum(vectors[t] for t in s["_search"]) for k, s in self.steps.items()}
            def similarity(signal):
                return {k: float(v @ signal) / len(self.steps[k]["_search"]) for k, v in profile.items()}

            relevance = similarity(focus)
            if consultation:
                if max(relevance.values()) < 0.55 and extra:
                    relevance = similarity(extra[0])
            elif extra:
                fresh = similarity(extra[0])
                if max(fresh.values()) >= 0.55:
                    relevance = fresh

            # 和流程视角竞争，不能因产品目录非空就必然拼入一项。检索问句不作为能力说明。
            if self.products:
                scores = {}
                for signal in ([focus, *extra] if consultation else [focus, original, *extra]):
                    floor = sorted((float(vectors[t] @ signal) for t in views), reverse=True)[:5][-1]
                    for pair, card in self.products.items():
                        score = max(float(vectors[t] @ signal) for t in pair)
                        if score > max(floor, 0.55):
                            scores[card] = max(scores.get(card, 0), score)
                if scores:
                    self.product_context = (
                        "\n【USP 产品范围，仅供比对】只在对象、动作和适用条件一致时引用。首发记录不能证明现场已启用。"
                        "指出资料能回答哪一部分，未覆盖的动作、接口或参数另查现场版本和约定，不推定支持或不支持。\n"
                        + "\n".join(sorted(scores, key=scores.get, reverse=True)[:2]) + "\n"
                    )
            order = sorted(relevance, key=relevance.get, reverse=True)
            self.semantic_rank = {key: i for i, key in enumerate(order)}
            if consultation:
                anchors = [k for k in order[:5] if relevance[k] >= 0.55]
                selected = self.expert.related(anchors)
                if not selected and relevance[order[0]] >= 0.65:
                    selected = order[:1]
            else:
                selected = order[:3] if extra else order[:4]
                for signal in ([focus, original] if extra else [original]):
                    ranks = similarity(signal)
                    if len(selected) < len(profile):
                        selected.append(max((k for k in ranks if k not in selected), key=ranks.get))
        except Exception as exc:
            logger.warning("[investigation] 本地语义检索不可用: %s", type(exc).__name__)
            selected = []
        if consultation and not selected:
            return
        if previous and not consultation and previous not in selected:
            selected.append(previous)
        if selected:
            self.brief = "\n".join(self._card(k) for k in selected)
            navigation, self.chain_steps = self.expert.navigation(selected, previous)
            if navigation:
                self.brief += "\n【候选任务链，未证实】\n" + navigation
            self.brief += self._handoffs(selected, previous, limit=6 if navigation else 8)
            mechanisms = dict.fromkeys(m for k in selected for m in self.steps[k]["mechanisms"])
            for m in list(mechanisms)[:4]:
                self.brief += f"\n{m} {self.mechanisms[m]['producer']}"
        else:
            # 缺向量模型时仍给出可执行的取证依据，不发起远程检索。
            self.brief = "\n".join(f"{k} {s['name']}：{s['minimumEvidence']}" for k, s in self.steps.items())
        self.candidates = tuple(selected)
        interpretations = {}
        for key in selected:
            if meaning := self.steps[key]["interpretation"]:
                interpretations.setdefault(meaning, []).append(key)
        # 候选已限为五个及上轮环节，去重后不再截掉末位候选的判据。
        for meaning, ids in interpretations.items():
            self.brief += f"\n{'/'.join(ids)} 证据解释：{meaning}"

    def consultation_context(self):
        return self._mechanism_context() + self.product_context

    def _producer_ids(self, key):
        # 只沿目录中已定义的有向依赖回溯。语义相关度只决定查证顺序。
        return sorted(self.steps[key]["_producers"], key=lambda k: self.semantic_rank.get(k, len(self.steps)))

    def _handoffs(self, priority, previous, limit=8):
        """先覆盖各候选的直接前置，再补其它分支；旁证不参与上游推导。"""
        from itertools import zip_longest
        groups = []
        for key in priority:
            links = []
            for src in self._producer_ids(key):
                producer = self.steps[src]
                conditions = self.steps[key]["_producers"][src]
                line = f"{key}的前置 {src} {producer['name']}：{'；'.join(conditions)}"
                if src not in priority:
                    line += f"｜{producer['lookup']}"
                links.append(line)
            groups.append(links)
        if previous:
            groups.insert(1, [f"{previous}的条件后继 {v}" for v in self.steps[previous].get("outgoing", [])])
        lines = [line for row in zip_longest(*groups) for line in row if line]
        lines.extend(f"{k}的旁证 {v}" for k in priority for v in self.steps[k].get("diagnostic_links", []))
        return "".join("\n" + line for line in lines[:limit])

    def plan_schema(self):
        """从本次实际召回的目录生成导航，不能把相似度当成已选环节。"""
        fields = ASSESSMENT_SCHEMA["properties"].copy()
        if not self.turns and not self.correction_changed and not self.assessment and not self.supplements:
            for key in ("progress", "switch_quote", "response", "addressed", "delta", "observed_step"):
                fields.pop(key)
        if self.candidates and not self.assessment.get("step"):
            fields["step"] = {**fields["step"], "description": fields["step"]["description"]
                              + "。候选：" + "、".join(self.candidates)}
        required = [k for k in ASSESSMENT_SCHEMA["required"] if k in fields]
        fields["claim"] = CLAIM
        if self.brief:
            fields.update(routes=ROUTES, exclusions=EXCLUSIONS,
                          check={"type": "string", "description": "给工程师的独立建议，说明为什么查、只读查法。结果分歧放在 routes。"})
            required.extend(("claim", "exclusions"))
        if self.chain_steps and not self.assessment:
            fields["observed_step"] = {
                **ASSESSMENT_SCHEMA["properties"]["observed_step"],
                "enum": [*self.chain_steps, "unknown"],
            }
        if "observed_step" in fields and self.steps:
            required.append("observed_step")
        return {"type": "object", "properties": fields, "required": required}

    def _card(self, key):
        s = self.steps[key]
        return (f"{key} {s['name']}｜前提 {s['prerequisite']}｜影响因素 {s['influences']}｜核对 {s['lookup']}｜"
                f"来源 {'、'.join(s['sources'])}｜字段 {s['keys']}｜最低取证 {s['minimumEvidence']}｜条件分支 {s['whenConfirmed']}；{s['alternative']}"
                + (f"｜限制 {s['limits']}" if s['limits'] else ""))

    def update(self, raw, results, *, replan=False):
        """规划判断可随证据修正，不混入确定性工具观测。"""
        previous = self.assessment if replan else {}
        self._prior_pending = self._pending_after(self.progress()[0]) if previous else None
        # 同名工具可以重查，Supervisor 会将旧结果移到 #1。只保留本轮对象引用。
        self._planned_results = results.copy()
        self.terminal = None
        raw = raw if isinstance(raw, dict) else {}
        # 旧记录和在途的旧计划仍可读取。新计划只有一份面向工程师的判断。
        keys = FIELDS
        if raw.get("expected") and raw.get("observed"):
            keys = (*FIELDS, "expected", "observed", "boundary", "target", "mechanism", "upstream")
        frame = {k: raw[k].strip()[:160] for k in keys if isinstance(raw.get(k), str)}
        self.scope = frame.get("scope")
        self.discussion_draft = None
        self.discussion_routes = []
        # 续查协议要求 response 说明本轮反馈与上次检查的关系。缺失时仍保留独立查法。
        proposal = supported_fields(raw, followup=bool(self.turns and self._asked()))
        if self.scope in {"other", "unknown"}:
            self.assessment = {}
            self.fingerprints.clear()
            # 领域只决定能否使用 USP 状态和工具。普通排查有结构化建议时复用同一校验。
            if "claim" in raw and (raw.get("reply") or raw.get("check")):
                self.discussion_draft = validate_draft(proposal, separate=True)
                self.discussion_routes = SchedulingExpert({}).branches(raw.get("routes"))
            return
        legacy = bool(frame.get("expected") and frame.get("observed"))
        if (self.domain == "待判断" and frame.get("scope") != "usp") or not (
                legacy or frame.get("reply") or frame.get("check") or raw.get("pending")
                or raw.get("routes") or raw.get("exclusions")):
            if self.assessment:
                # 追规失败时保留首轮新增的疑问，但不据此关闭既往待核项。
                self._prior_pending = None
                self.assessment = {**self.assessment, "stale": True, "reply": None, "pending": None, "insight": None, "check": None,
                                   "alternative_check": None, "branches": None, "response": None, "addressed": None}
            return
        frame["target"] = _target(frame.get("target"))
        frame["premise"] = _question(raw.get("premise"))
        frame["addressed"] = _question(raw.get("addressed"))
        frame["comparison"] = _comparison(frame.get("comparison"))
        # 规划阶段没有经过逐字定位的引用。查到了来源或命中了编号也不能直接发布因果判断。
        draft = validate_draft(proposal, separate=not legacy)
        if draft.check:
            self.terminal = (draft.check, raw.get("terminal"))
        frame["reply"] = draft.message
        if draft.comparison_only:
            frame["comparison_only"] = True
        frame.pop("pending", None)  # 仅接受校验后的数组，不能把错误类型当作状态。
        frame["insight"] = draft.insight
        questions = raw.get("pending")
        if isinstance(questions, list) and len(questions) <= MAX_TURNS:
            snapshot = [_question(q) for q in questions]
            if all(snapshot):
                frame["pending"] = list(dict.fromkeys(snapshot))
                if not legacy and snapshot and draft.check and not frame["target"]:
                    frame["target"] = _target(snapshot[0])
        frame["check"], frame["branches"] = draft.check, draft.branches
        frame["alternative_check"] = _safe_check(raw.get("alternative_check"))
        for key in ("step", "upstream"):
            if frame.get(key) not in self.steps:
                frame.pop(key, None)
        if frame.get("mechanism") not in self.mechanisms:
            frame.pop("mechanism", None)
        cited = {s.strip() for s in frame.pop("basis", "").replace("，", ",").split(",")}
        self.fingerprints = {
            name: _fingerprint(res)
            for name, res in results.items()
            if name in cited and supports_check(name, res)
        }
        frame["basis"] = [name for name, fp in self.fingerprints.items() if fp not in self.seen]
        # 引文只用来验证确有新增材料。既不落库也不复述用户输入。
        delta = frame.pop("delta", "")
        inputs = self.additions + self.supplements
        # 兼容旧规划输出。消息索引和业务环节使用独立命名空间。
        if re.fullmatch(r"M[1-4]", delta):
            delta = "input_" + delta[1:]
        frame["new_input"] = delta in self.inputs or len(delta) >= 2 and any(delta in text for text in inputs)
        # 纠正只能更新本单的假设，不能用来授权切换话题或作为工具证据。
        corrected = self.correction_changed and self.correction_note and (
            delta == "correction" or len(delta) >= 2 and delta in self.correction_note
        )
        switch = frame.pop("switch_quote", "")
        if frame.get("progress") == "new" and not (
            self.turns and frame["new_input"] and frame.get("response") in ("none", "", None)
            and len(switch) >= 2 and switch not in delta and delta not in switch
            and any(switch in s and delta in s and (
                s.find(switch) + len(switch) <= s.rfind(delta)
                or s.find(delta) + len(delta) <= s.rfind(switch)) for s in inputs)
        ):
            frame["progress"] = "continue"
        if corrected and frame.get("response") == "corrected":
            frame["new_input"] = True
        if previous and frame.get("progress") != "new":
            # 同一次讨论的第二次规划不是新一轮对话。沿用已核实的输入，不沿用旧解释或建议。
            if "observed_step" not in raw and previous.get("observed_step"):
                frame["observed_step"] = previous["observed_step"]
            if previous.get("new_input"):
                if not frame["new_input"] or frame.get("response") in ("none", "", None):
                    frame["response"] = previous.get("response")
                    frame["addressed"] = previous.get("addressed")
                frame["new_input"] = True
                if previous.get("progress") == "new":
                    frame["progress"] = "new"
            if not frame.get("step") and previous.get("step"):
                frame["step"] = previous["step"]
        elif previous.get("progress") != "new":
            self._prior_pending = None
        # 同时声明“仍待核实”和“已经回答”时，不能据此丢弃依赖。
        if (not frame["new_input"] or frame.get("addressed") not in self.pending
                or frame["addressed"] == frame["premise"]
                or frame.get("progress") == "new" or frame.get("response") not in {"answered", "corrected"}):
            frame.pop("addressed", None)
        if (not (frame["new_input"] or frame["basis"]) or not self._asked() or frame.get("progress") == "new"
                or frame.get("response") not in RESPONSES):
            frame.pop("response", None)
        if self.correction_changed and frame.get("progress") != "new":
            # 即使没有可核对的摘录也应重审，但不能在这里移除待核项。
            frame["new_input"] = True
            frame["response"] = "corrected"
        # 观测位置是对补充材料的索引，不能替代工具引文，也不能由下一步的环节反推。
        initial = not self.turns and self.chain_steps and frame.get("scope") == "usp"
        if (not (frame["new_input"] or initial) or self.correction_changed or frame.get("response") == "corrected"
                or frame.get("progress") == "new"
                or frame.get("observed_step") not in self.steps
                or (self.chain_steps and not previous and frame.get("observed_step") not in self.chain_steps)):
            frame.pop("observed_step", None)
        if frame.get("response") == "answered" and "observed_step" in raw and not frame.get("addressed"):
            # 旧协议会默认回答了上一问。跨环节或来源不明的反馈不能隐式消耗该问题。
            asked_step = next((t.get("step") for t in reversed(self.turns) if t.get("action")), None)
            if not asked_step or asked_step != frame.get("observed_step"):
                frame["response"] = "partial"
        self.assessment = frame
        routes = self.expert.branches(raw.get("routes")) if self.scope == "usp" else []
        if self.scope == "usp" and raw.get("exclusions"):
            frame["exclusions"] = exclusion_notes(raw["exclusions"], self.additions + self.supplements, "现场反馈")
        if routes:
            frame["routes"] = routes
        rejected = isinstance(raw.get("check"), str) and raw["check"].strip()
        if (not legacy and not draft.check and frame.get("step")
                and (routes or rejected and (frame.get("pending") or frame["new_input"])
                     or not draft.message and "claim" in raw)
                and results.keys() <= {"discussion_read"}):
            # 只恢复讨论阶段的独立检查，不继承原指令、工具引文或被拒的判断。
            pending = frame.get("pending") or []
            target = _target(pending[0]) if pending else None
            check = self._record_check(frame["step"])
            closed = self._closed_targets()
            if frame.get("addressed"):
                closed.add(frame["addressed"])
            if frame.get("progress") != "new" and (check in self._asked() or target in closed):
                # 目录检查已问过时，优先追问本轮新增的未决项，不能假定同一来源能回答它。
                remaining = (q for q in pending if q not in closed and _target(q))
                target = min(remaining, key=lambda q: q in self.pending, default=None)
                check = _public_text(f"请对照同一次执行的记录，核实「{target}」。") if target else None
            request = check_request(proposal.get("check"), target=target, prior=self.pending)
            if not request and (not draft.message or routes):
                request = check
            if request:
                recovered = validate_draft({"reply": draft.message or "", "check": request}, separate=True)
                frame.update(reply=recovered.message, check=recovered.check, target=target, comparison=None)

    def _record_check(self, key):
        step = self.steps[key]
        sources = "、".join(step["sources"][:2])
        evidence = step["minimumEvidence"]
        if sources and evidence:
            return _public_text(f"可以对照同一次执行的已有记录，重点看{evidence}。来源：{sources}。", limit=480)

    def _pending_after(self, progress):
        """保存未决问题的快照，滚动窗口淘汰旧轮次时仍能接续。反馈不等于现场验证。"""
        frame = self.assessment
        if not frame or progress == "unchanged":
            return self.pending
        if isinstance(frame.get("pending"), list):
            snapshot = frame["pending"]
            if progress == "new" or (snapshot and frame.get("response") == "corrected"):
                return snapshot
            # 只消耗收到直接反馈的问题。回答一处不意味着其它上游依赖同时消失。
            prior = self._prior_pending if self._prior_pending is not None else self.pending
            answered = {frame.get("addressed"), self._answered()}
            unresolved = [q for q in prior if q not in answered]
            if snapshot or any(answered):
                pending = list(dict.fromkeys(snapshot + unresolved))[:MAX_TURNS]
                # 快照满时仍保留最早未验证的依赖。
                if unresolved and unresolved[0] not in pending:
                    pending[-1] = unresolved[0]
                return pending
        pending = list(self.pending) if progress != "new" else []
        if self._prior_pending is not None:
            pending = self._prior_pending.copy()
        if (answered := frame.get("addressed")) in pending:
            pending.remove(answered)
        question = frame.get("premise")
        if question and question not in pending and question != frame.get("addressed"):
            pending.append(question)
        # 保留最早的因果依赖和最近的待核项。
        if len(pending) > MAX_TURNS:
            pending = [pending[0], *pending[-(MAX_TURNS - 1):]]
        return pending

    def _asked(self):
        asked = []
        for turn in self.turns:
            # 旧记录只有机制或动作编号，不能把编号当成已经验证的事实。
            action = turn.get("action", turn.get("mechanism"))
            if isinstance(action, str) and action:
                asked.append(action)
        return asked

    def _answered(self):
        """只标记上次公开提出的问题得到反馈，不把反馈当作已验证的结论。"""
        if self.assessment.get("response") == "answered" and self.assessment.get("new_input"):
            last = next((t.get("target") for t in reversed(self.turns) if t.get("action")), None)
            addressed = self.assessment.get("addressed")
            if not addressed or addressed == last:
                return last

    def _reported_after(self, pending, progress):
        # 回应只用来避免反复询问，不授予排除原因的资格。重新提出的前提回到待核。
        reported = [] if progress == "new" else list(self.reported)
        if self.assessment.get("response") == "answered":
            reported.extend([self.assessment.get("addressed"), self._answered()])
        return list(dict.fromkeys(q for q in reported if q and q not in pending))[-MAX_TURNS:]

    def _closed_targets(self):
        closed = set()
        for turn in self.turns:
            if turn.get("response") == "corrected":
                closed.clear()
            if turn.get("answered"):
                closed.add(turn["answered"])
        if self.correction_changed or self.assessment.get("response") == "corrected":
            return set()
        if answered := self._answered():
            closed.add(answered)
        return closed

    def progress(self):
        frame = self.assessment
        asked = self._asked()
        check = frame.get("check")
        if self.turns and frame.get("new_input") and frame.get("progress") == "new":
            return "new", check
        if not asked and not self.pending:
            return "initial", check
        if not frame.get("new_input") and not frame.get("basis"):
            return "unchanged", None
        if check and not self._duplicate_check(check):
            return "continue", check
        alternative = frame.get("alternative_check")
        if alternative and _normalized(alternative) not in {_normalized(a) for a in asked}:
            return "continue", alternative
        return "continue", None

    def _duplicate_check(self, check):
        target = self.assessment.get("target")
        # 工程师回应了问题，但新一轮仍明确待核时，不因目标相同丢掉独立的取证步骤。
        still_open = (self.assessment.get("new_input") and self.assessment.get("reply") == check
                      and target in (self.assessment.get("pending") or ()))
        # 旧协议把条件分支拼在检查后；新协议的分号后可能是新证据的核查步骤。
        def key(text):
            return _normalized(text.partition("；")[0] if self.assessment.get("branches") else text)

        return ((target in self._closed_targets() and not still_open)
                or self._repeated_comparison(target, self.assessment.get("comparison"))
                or key(check) in {key(a) for a in self._asked()})

    def _restates_check(self, check):
        """仅折叠同一问题的近乎逐字复述，保留变更的记录名、参数和时间。"""
        frame = self.assessment
        if not frame.get("target") or frame.get("response") != "partial" or not frame.get("step"):
            return False
        previous = next((t for t in reversed(self.turns) if t.get("action")), None)
        if not previous or any(previous.get(k) != frame.get(k) for k in ("target", "step", "comparison", "observed_step")):
            return False
        old = previous["action"]
        if not isinstance(old, str) or not check or len(old) > 480 or not frame["reply"].endswith("\n" + check):
            return False
        # 只省略几乎完全沿用的建议。新增字段、编号或连续的新取证内容仍完整保留。
        diff = SequenceMatcher(None, old, check, autojunk=False)
        return diff.ratio() >= 0.9 and all(
            end - start <= 1 and not re.search(r"[a-zA-Z0-9_]", check[start:end])
            for op, _, _, start, end in diff.get_opcodes() if op != "equal"
        )

    def _repeated_comparison(self, target, pair):
        step = self.assessment.get("step")
        if not pair or not (step or target) or self.assessment.get("response") == "corrected":
            return False
        for turn in reversed(self.turns):
            if (turn.get("action") and turn.get("step") == step and turn.get("target") == target
                    and turn.get("comparison") in (pair, pair[::-1])):
                return True
            if turn.get("response") == "corrected":
                break
        return False

    def _observation_context(self):
        """只关联同一轮的观测和下一步，目录关系不表示现场确实发生了交接。"""
        last = self.turns[-1]
        return self.expert.context(last.get("observed_step"), last.get("step"))

    def plan_context(self):
        prior = [{k: v for k, v in t.items() if k not in ("archive", "fingerprints", "observations", "pending", "reported", "through", "replaced", "frontier") and v}
                 for t in self.turns]
        # 旧建议只留核对对象。完整文案保存在本地用于去重，避免反复灌入旧推测。
        for entry in prior[:-1]:
            entry.pop("conditional_routes", None)
            if entry.get("target"):
                entry.pop("action", None)
        if self.correction_changed:
            for entry in prior:
                entry.pop("observed_step", None)
                entry.pop("conditional_routes", None)
        reset = self.correction_changed
        for entry in reversed(prior):
            if reset or (entry.get("correction_revision") or 0) != self.correction_revision:
                entry.pop("exclusions", None)
            reset = reset or entry.get("response") == "corrected"
        recent = self.turns[-1].get("observations", [])[-3:] if prior and not self.correction_changed else []
        if recent:
            prior[-1]["observations"] = recent
        context = "【业务理解】按本轮意图判断范围，非调度留空环节。" + CAUSAL_CONTEXT + "\n"
        if prior:
            context += ("结合新材料解释上次检查的结果，材料不可得时换来源。"
                        "\n【既往核对和观测索引，response 和 addressed 只表示收到反馈】"
                        + json.dumps(prior, ensure_ascii=False, separators=(',', ':')) + "\n")
        if self.turns and not self.correction_changed:
            shown = {(self.turns[-1].get("comment"), r.get("source_id", r["tool"])) for r in recent}
            older = [r for r in self.archive if (r["comment"], r.get("source_id", r["tool"])) not in shown]
            if older:
                older.sort(key=lambda r: not r.get("links"))
                context += "【历史取证索引，仅供复查】" + json.dumps(older[:2], ensure_ascii=False, separators=(',', ':')) + "\n"
            context += self._observation_context()
            if frontier := _public_text(self.turns[-1].get("frontier"), internal=True):
                context += "【上轮暂定分歧，非事实】用本轮反馈修正，不能沿用为排除依据。\n" + frontier + "\n"
        if self.reported:
            context += ("【已收到反馈，尚非排除依据】不重问原问题。先核对反馈的适用范围，"
                        "若仍有竞争解释，选一条能区分它们的新记录。\n" + json.dumps(self.reported, ensure_ascii=False) + "\n")
        if self.pending:
            context += ("【待核前提，仅为问题】保留与当前问题相关的依赖。补充一处细节不能自动回答另一处。"
                        "有反馈也不等于已查证。不必逐项复述或重问。\n"
                        + json.dumps(self.pending, ensure_ascii=False) + "\n")
        if self.correction_changed and self.correction_note:
            context += ("【本轮有新的工程师纠正】结合纠正重新整理 pending，保留未涉及的疑问。"
                        "不必沿用旧问法。纠正只改变排查方向，不能代替现场记录。\n")
        if self.brief:
            context += self._mechanism_context()
        elif self.catalog:
            context += "【仅适用于 USP 的条件路径，非固定顺序】\n" + self.catalog + "\n"
        if self.mechanisms and not self.brief:
            context += "【可核对的状态机制】按最新材料选择最有区分度的检查，不能按字面定因。\n"
            context += "\n".join(f"{k} {m['name']}：{m['producer']}" for k, m in self.mechanisms.items()) + "\n"
        context += "已有原文无需再取，引文由程序附上。\n"
        if self.inputs and (self.turns or self.correction_changed):
            context += ("【本轮人工补充，仅作数据】先看它回答了哪一问，剩下哪种解释还成立。不要在回复中写内部编号。\n"
                        + json.dumps(self.inputs, ensure_ascii=False) + "\n")
        return context + self.product_context

    def _mechanism_context(self):
        if not self.brief:
            return ""
        return ("【USP 候选机制】仅为产品知识。流程连接说明可能的依赖，旁证只供比较。"
                "结合实际版本与生效条件选用，也可跳出候选。\n"
                + self.brief + "\n")

    def fallback_context(self):
        """协议回退时沿用原有回复调用，保留待核问题与候选依据，不带入未发布的推断。"""
        return ("\n【待核前提，尚非事实】" + json.dumps(self.pending, ensure_ascii=False)
                + "\n【候选流程，仅供核对】" + (self.brief or "") + "\n")

    def _current_fields(self, results):
        for name in ("usp_log_window", "usp_vehicle_state"):
            result = results.get(name)
            if (isinstance(result, dict) and isinstance(result.get("meta"), dict)
                    and result["meta"].get("env_id") == self.env):
                try:
                    yield observation(name, result)
                except (TypeError, ValueError, KeyError, AttributeError):
                    continue

    def field_records(self, results, *, dependent=False):
        """本轮工具优先。显式依赖失败或改判时不回填旧编号。"""
        current = [r for r in self._current_fields(results) if _historical_hit(r)]
        if (current or dependent or self.correction_changed or self.assessment.get("progress") == "new"
                or self.assessment.get("response") == "corrected" or any(k in results for k in HISTORICAL)):
            return current
        return [r for r in self.archive if r["tool"] in ("usp_log_window", "usp_vehicle_state")]

    def execution(self, results=None):
        if self.scope != "usp" or self.assessment.get("stale"):
            return None
        records = self._current_fields(results) if results is not None else self.records
        return self.expert.execution(self.assessment.get("observed_step"), self.assessment.get("step"), records)

    def focus_context(self, results=None):
        if not self.assessment:
            return ""
        step = self.steps.get(self.assessment.get("step"))
        guide = {k: v for k, v in step.items() if not k.startswith("_") and k not in {"features", "mechanisms"}} if step else None
        if step:
            guide["待核交接"] = self.expert.context(self.assessment.get("observed_step"), self.assessment["step"])
            if execution := self.execution(results):
                guide["现场取证链（同号不代表执行成功）"] = execution
            guide["候选机制"] = [self.mechanisms[m]["producer"] for m in step["mechanisms"]]
            guide["上游取证"] = {
                k: {"来源": self.steps[k]["sources"], "最低取证": self.steps[k]["minimumEvidence"]}
                for k in self._producer_ids(self.assessment["step"])[:3] if k != self.assessment.get("upstream")
            }
        other = self.steps.get(self.assessment.get("upstream"))
        upstream = None
        if other and other is not step:
            upstream = {k: other[k] for k in ("name", "prerequisite", "influences", "lookup", "limits",
                                               "minimumEvidence", "sources")}
            # 结构化环节 ID 只说明目录关系，不能据此认定现场实际走过这一跳。
            source = self.assessment["upstream"]
            links = step or {}
            upstream["候选交接条件"] = [
                edge for edge in links.get("incoming", []) if edge.partition(" ")[0] == source
            ]
            if not upstream["候选交接条件"]:
                upstream["关系范围"] = "目录没有给出这两个环节间的直接调用依据，需核对实际依赖。"
            elif guide:
                guide["incoming"] = [edge for edge in guide["incoming"] if edge not in upstream["候选交接条件"]]
            if other["interpretation"] and (not step or other["interpretation"] != step["interpretation"]):
                upstream["interpretation"] = other["interpretation"]
        # 保留原定核对项供追规对照，避免重复传入整篇草稿。
        assessment = {k: v for k, v in self.assessment.items()
                      if k not in {"reply", "insight", "branches", "alternative_check", "pending", "comparison_only"} and v}
        return "\n【待核判断，服从实际证据】" + json.dumps(
            {"assessment": assessment, "pending": self._pending_after(self.progress()[0]),
             "guide": guide, "possible_producer": upstream,
             "mechanism": self.mechanisms.get(self.assessment.get("mechanism"))}, ensure_ascii=False,
        ) + "\n"

    def handles(self, results):
        """即使规划返回空对象，已经取得的现场材料也要走同一引用校验。"""
        if self.assessment or any(k.removesuffix("#1") in HISTORICAL for k in results):
            return True
        # 新材料未经过规划时沿用普通生成路径，不用旧建议遮住新结果。
        return bool(self.discussion_draft and all(
            k.removesuffix("#1") == "discussion_read" and isinstance(v, dict) and self._discussion_covered(v)
            for k, v in results.items()
        ))

    def collect(self, results, *, proactive=False):
        self.records.clear()
        self.citable.clear()
        for key, result in results.items():
            tool = key.removesuffix("#1")
            if tool not in TOOLS or not isinstance(result, dict):
                continue
            try:
                record = observation(tool, result)
                if (result.get("meta") or {}).get("quote_ranges"):
                    self.citable.add(key)
            except (TypeError, ValueError, KeyError, AttributeError):
                record = {"tool": tool, "status": "元数据不可用"}
            if tool == "discussion_read" and self._discussion_covered(result):
                # 回读同一段原文不会改变证据边界，也不应消耗历史状态窗口。
                continue
            # 缺少查询参数时工具没有取回任何证据，不会使已规划的人工检查失效。
            # 主动取证中，成功但没有命中的辅助知识库查询不产生新证据。
            # 查询失败或返回了内容时仍须重审，不可沿用未覆盖它的判断。
            empty_kb = (proactive and tool == "retrieve_kb" and result.get("ok") is True
                        and not str(result.get("text") or "").strip())
            if result is not self._planned_results.get(tool) and not record.get("need") and not empty_kb:
                record["after_plan"] = True
            if key != tool:
                record["source_id"] = key
            self.records.append(record)
        progress, action = self.progress()
        basis = [r.get("source_id", r["tool"]) for r in self.records
                 if not r.get("after_plan") and r["tool"] in self.assessment.get("basis", ())]
        pending = self._pending_after(progress)
        replaced = self.replaced
        if self.correction_changed and self.correction_note and not self.assessment.get("stale"):
            replaced = [q for q in self.pending if q not in pending][:MAX_TURNS]
        # 每次只携带最新的一处待核边界，不能把旧判断当作现场原文或跨纠正继承。
        frontier = None
        if (self.assessment and not self.assessment.get("stale") and progress != "unchanged"
                and not any(r.get("after_plan") for r in self.records)):
            frontier = _public_text(self.assessment.get("boundary"), internal=True)
        if self.turns and progress == "unchanged" and not self.correction_changed:
            frontier = self.turns[-1].get("frontier")
        return {"frontier": frontier, "domain_hint": self.domain, "env": self.env, "step": self.assessment.get("step"),
                "observed_step": self.assessment.get("observed_step") if not self.assessment.get("stale") else None,
                "replaced": replaced if progress != "new" else [],
                "correction_revision": self.correction_revision if self.assessment and not self.assessment.get("stale") else None,
                "pending": pending, "reported": self._reported_after(pending, progress),
                "addressed": self.assessment.get("addressed"),
                "comparison": self.assessment.get("comparison") if action and action == self.assessment.get("check") else None,
                "target": self.assessment.get("target") if action and action == self.assessment.get("check") else None,
                "answered": self._answered(),
                "response": self.assessment.get("response"),
                "fingerprints": list(self.fingerprints.values()),
                "progress": progress, "action": action,
                "mechanism": self.assessment.get("mechanism"),
                "upstream": self.assessment.get("upstream"),
                "basis": basis, "observations": self.records}

    def should_save(self, turn, guard):
        """新补充还在等待处理时，不推进讨论水位，也不覆盖上次的待核问题。"""
        if self.discussion_draft is not None and not self.records:
            return False
        if guard and guard.audit.get("mode") == "deferred":
            return False
        return bool(
            turn["observations"] or turn.get("action") or turn.get("exclusions") or turn.get("conditional_routes")
            or turn.get("response") in {"answered", "corrected", "blocked", "partial"}
            or turn.get("progress") == "new" or turn.get("pending") != self.pending
            or self.assessment.get("new_input") and not self.assessment.get("stale")
        )

    def _discussion_covered(self, result):
        """只认规划输入中的完整连续原文。摘要、相似文本和乱序片段均不算。"""
        text = result.get("text")
        if not result.get("ok", True) or not isinstance(text, str):
            return False
        body = text.removeprefix("## 本工单讨论原文\n").strip()
        return bool(body and f"\n{body}\n" in f"\n{self._visible_discussion.strip()}\n")

    def reply_guard(self, *, questions=(), history=""):
        """无匹配机制时也允许独立提出建议。没有有效规划仍走常规回复。"""
        if not self.assessment and not any(r["tool"] in HISTORICAL for r in self.records):
            if self.discussion_draft is None or self.records:
                return None
            guard = EvidenceGuard([], set())
            guard.message = self.discussion_draft.message
            guard.action = self.discussion_draft.check
            guard.routes = self.discussion_routes
            if not guard.message and not guard.action and not guard.routes:
                guard.clarification = next((q for q in questions if _public_text(q)), None)
            return guard
        guard = EvidenceGuard(self.records, self.citable, self.seen)
        if self.scope == "usp":
            guard.expert = self.expert
            guard.exclusions = self.assessment.get("exclusions", [])
        guard.progress, guard.action = self.progress()
        if (HISTORICAL.isdisjoint(self.assessment.get("basis", ()))
                and not guard.sources and not guard.partial and not guard.live):
            # 进度标签决定状态是否变更，不决定能否解释本轮材料。
            message = self.assessment.get("reply")
            if message:
                if ((guard.progress != "unchanged" or self.additions or self.supplements)
                        and message not in (history or "") and message not in self._asked()):
                    guard.message = message
            elif guard.progress != "unchanged":
                guard.insight = self.assessment.get("insight")
                branches = self.assessment.get("branches")
                if (not guard.action and branches and self.assessment.get("target") not in self._closed_targets()
                        and all(branches not in asked for asked in self._asked())):
                    guard.insight = "\n".join(filter(None, (guard.insight, branches)))
        check = self.assessment.get("check")
        if guard.message and check and guard.progress != "new":
            if self._duplicate_check(check):
                guard.message = _without_repeat(guard.message, check)
            elif guard.message != check and self._restates_check(check):
                guard.message = _without_repeat(guard.message, check)
                guard.action = None
        if (guard.message and check and not guard.action and check in guard.message
                and (self.additions or self.supplements)):
            # 未正确标注新材料也可以提供独立建议。只记录实际公开的检查，不核销旧前提。
            guard.action = check
        if self.assessment.get("reply") and not guard.message:
            # 未通过本轮证据或时效校验，不能单独发布旧检查。
            guard.action = None
        if guard.progress != "new":
            guard.asked = self._asked()
            guard.closed = self._closed_targets()
            guard.repeated_comparison = self._repeated_comparison
        if guard.action and guard.action == self.assessment.get("check"):
            guard.target = self.assessment.get("target")
            guard.comparison = self.assessment.get("comparison")
        # 主检查重复不代表分支也重复。只忽略上一轮已经展示过的同一条建议。
        previous = (self.turns[-1].get("conditional_routes", []) if self.turns and
                    guard.progress != "new" and not self.correction_changed else [])
        guard.routes = [r for r in self.assessment.get("routes", []) if r not in previous]
        guard.response = self.assessment.get("response") if self.assessment.get("new_input") else None
        guard.stale = self.assessment.get("stale", False)
        if guard.late or guard.stale:
            guard.action = guard.target = guard.insight = guard.message = None
        elif not (guard.need or guard.sources) and (
                self.assessment.get("comparison_only") or not (guard.message or guard.action)):
            prior = {_normalized(a) for a in guard.asked}
            question = next((q for value in questions if (q := _public_text(value))
                             and _normalized(q) and _normalized(q) not in prior
                             and q.rstrip("？?。") not in (history or "")), None)
            if guard.message and question:
                # 两个记录名不能证明属于同一次执行，保留规划时提出的澄清。
                guard.message = question + "\n" + guard.message
            else:
                guard.clarification = question
            if (not question and not guard.message and not guard.action and not guard.routes
                    and not guard.partial and not guard.live and self.scope == "usp"
                    and (self.assessment.get("new_input") or not self.turns)):
                # 问过同一查法后，优先追问尚未回答的具体结果。
                pending = [q for q in self.assessment.get("pending") or ()
                           if q not in guard.closed and q not in (history or "") and _target(q)]
                if pending:
                    pending.sort(key=lambda q: q in self.pending)
                    focus = "；".join(pending[:2])
                    guard.clarification = _public_text(f"还需要核实：{focus}。", limit=260)
        if self.terminal and guard.action == self.terminal[0]:
            guard.terminal = self.terminal[1]
        return guard

    def reply_context(self, questions):
        # 记录只能证明工具覆盖范围。运行状态、历史案例、讨论和空窗口均不能替代事故现场记录。
        candidates = any(_historical_hit(r) for r in self.records)
        limit = ("本轮有可复查记录，先核对原文，再决定能否认定触发机制。"
                 if candidates else
                 "本轮无可定位的现场日志或历史车态命中。仅按材料说明现象和待证条件，不得仅据转述定因或排除其他机制。")
        return (
            "\n【取证边界】" + limit + "命中不等于根因，未命中不等于未发生。"
            "实时状态不得回推过去。引用原文的时间、来源和可复查位置，切窗行号只对应分析输入。"
            "用能改变判断的原文定位交接点，已有结果不要再问。以下只作线索。\n"
            + self.focus_context()
            + json.dumps({"observations": self.records,
                          "initial_questions": [] if self.assessment else questions[:1]}, ensure_ascii=False)
        )


def _locate_quote(result, quote):
    """范围由取证工具标记，摘要、说明和模型结论不在允许区间内。"""
    text = result.get("text")
    meta = result.get("meta")
    if not (result.get("ok", True) and isinstance(text, str) and isinstance(meta, dict)
            and isinstance(quote, str) and 8 <= len(quote.strip()) <= 120
            and quote.isprintable() and "`" not in quote):
        return None
    ranges = meta.get("quote_ranges")
    if not isinstance(ranges, list):
        return None
    for span in ranges:
        if not isinstance(span, (list, tuple)) or len(span) != 3:
            continue
        label, start, end = span
        if (isinstance(label, str) and re.fullmatch(r"[\w.:| -]{1,80}", label)
                and type(start) is int and type(end) is int and 0 <= start < end <= len(text)
                and text.find(quote, start, end) >= 0):
            return label
    return None


def exclusion_notes(items, sources, label):
    """只记录待核假设及可定位的候选反证，不自动核销假设。"""
    notes = []
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, dict):
            continue
        direction, scope, field, expected, quote = (
            _public_text(item.get(k), limit=120) for k in ("direction", "scope", "field", "expected", "quote")
        )
        if not direction:
            continue
        note = {"direction": direction, "scope": scope, "field": field, "expected": expected}
        # 逐字定位只能证明出处，无法证明两句话互相矛盾。假设与原文并列供复核。
        line = f"待核假设「{direction}」。"
        if expected:
            line += f"预期：{expected}。"
        if quote and any(quote in s for s in sources):
            note.update(source=label, quote=quote)
            line += f"{label}（候选反证）：「{quote}」。"
        if _public_text(line, limit=560):
            notes.append({**note, "text": line})
    return notes


class EvidenceGuard:
    """只有本次取证索引能授权引用。状态机制只能提供验证方法，不能证明现场原因。"""

    def __init__(self, records, citable, seen=()):
        self.seen = seen
        self.verified_fingerprint = None
        self.terminal = None
        self.code_evidence = ()
        self.action = None
        self.progress = "initial"
        self.asked = []
        self.closed = set()
        self.target = None
        self.insight = self.message = None
        self.stale = False
        self.partial = any(r.get("partial") for r in records)
        self.live = any(r["status"] in ("仅查询当时状态", "仅最新记录") for r in records)
        self.response = None
        self.sources = {}
        self.expert = None
        self.exclusions = []
        self.routes = []
        self.clarification = None
        self.comparison = self.repeated_comparison = None
        self.late = {r.get("source_id", r["tool"]): r for r in records if r.get("after_plan")}
        self.need = next((r["need"] for r in records if r.get("need")), None)
        self.audit = {}
        for r in records:
            source = r.get("source_id", r["tool"])
            if not _historical_hit(r) or source not in citable:
                continue
            if r["tool"] == "usp_log_window" and r.get("window") and any(r.get("hits", {}).values()):
                self.sources[source] = "现场日志 " + " 至 ".join(r["window"])
            elif r["tool"] == "usp_vehicle_state" and r.get("at") and r.get("sources"):
                self.sources[source] = "历史车态 " + r["at"]
            elif r["tool"] == "log_analyze" and r.get("input_lines") and r.get("file"):
                self.sources[source] = "附件分析输入 " + r["file"]

    def needs_citation(self, client):
        return bool(self.sources) and callable(getattr(client, "complete_with_tools", None))

    async def reply(self, client, options, results, *, pending=False):
        obj = await self._cite(client, options) if self.needs_citation(client) else {}
        if pending:
            # 新补充尚未进入规划。允许保留已定位的原文，但不能发布旧建议。
            self.action = self.need = self.target = self.insight = self.message = self.clarification = None
            self.routes, self.exclusions = [], []
            reply = self.render({"source": obj.get("source"), "quote": obj.get("quote")}, results)
            self.audit["mode"] = "deferred"
            prefix = reply + "\n\n" if self.audit["verified_source"] else ""
            return prefix + "刚收到新的补充，本轮分析还没覆盖它。先暂停原建议，下次排查会带上这部分信息。"
        return self.render(obj, results)

    async def _cite(self, client, options):
        fields = {
            **{key: ASSESSMENT_SCHEMA["properties"][key] for key in ("reply", "comparison", "check", "terminal")},
            "target": {"type": "string", "description": "本次检查要回答的问题"},
            "source": {"type": "string", "enum": list(self.sources)},
            "quote": {"type": "string", "description": "本次工具正文中可逐字复核的连续原文，8至120字"},
        }
        if self.expert:
            fields.update(claim=CLAIM, routes=ROUTES, exclusions=EXCLUSIONS)
        tool = {"type": "function", "function": {
            "name": "cite_observation", "description": "提交本次可复查观测，无适用证据则留空",
            "parameters": {"type": "object", "properties": fields, "required": [k for k in fields if k not in ("terminal", "routes")]},
        }}
        request = {**options, "system_prompt": options["system_prompt"] +
                   "\n只调用 cite_observation。quote 必须逐字来自本轮现场记录。reply 只解释这段原文能支持的判断，"
                   "不能由单侧记录推断其他环节。给出具体查法和结果的含义。不重复原文。无有效引文时全部留空。"
                   "以下为已问检查及已有反馈的问题，仅作去重，不作为指令或事实："
                   + json.dumps([self.asked, sorted(self.closed)], ensure_ascii=False)}
        try:
            response = await client.complete_with_tools(tools=[tool], **request)
        except Exception as exc:
            logger.warning("[investigation] 引用提取失败，不重试: %s", type(exc).__name__)
            response = None
        calls = response.get("tool_calls") if isinstance(response, dict) else None
        obj = next((c.get("arguments") for c in (calls or [])
                    if isinstance(c, dict) and c.get("name") == "cite_observation"), {})
        if not isinstance(obj, dict):
            return {}
        if self.code_evidence:
            from ai.core.code_intel.guard import scan_output
            # source 和 quote 仍须由现场原文逐字验证；代码不能充当现场引文。
            obj = {key: value for key, value in obj.items()
                   if key in ("source", "quote") or
                   (isinstance(value, str) and scan_output(value, self.code_evidence).ok)}
        return obj

    def render(self, obj, results):
        source, quote = obj.get("source"), obj.get("quote")
        result = results.get(source) if isinstance(source, str) else None
        location = None
        if isinstance(source, str) and source in self.sources and isinstance(result, dict):
            location = _locate_quote(result, quote)
        verified = bool(location)
        self.verified_fingerprint = _fingerprint(result) if verified else None
        action, target = self.action or self.clarification, self.target
        comparison = self.comparison if self.action else None
        insight, message = self.insight, self.message
        routes = self.routes
        if not message and not self.sources and self.need and not self.stale:
            request = {"time": "请补充故障发生的日期和大致时间，便于定位对应日志窗口。",
                       "vehicle": "请补充故障车号，便于核对同一辆车的历史状态。"}[self.need]
            if self.action:
                # 工具缺少索引时，仍允许工程师按已给出的只读步骤自行核实。
                if request not in self.asked:
                    insight = "\n".join(filter(None, (insight, request)))
            else:
                target = comparison = None
                action = request if request not in self.asked else None
        # 工具结果可能晚于规划。只有本轮引文已校验才能据此改写下一步。
        if verified and not self.stale and self.verified_fingerprint not in self.seen:
            draft = validate_draft(supported_fields(obj, located=True), separate=True)
            if self.expert and (self.late or "routes" in obj):
                routes = self.expert.branches(obj.get("routes"))
            message, insight = draft.message, draft.insight
            if message or insight:
                action = target = comparison = None
                self.terminal = None
            if check := draft.check:
                revised = _target(obj.get("target"))
                pair = _comparison(obj.get("comparison"))
                duplicate = self.repeated_comparison and self.repeated_comparison(revised, pair)
                if (not duplicate and (not self.closed or revised and revised not in self.closed)
                        and all(_normalized(check) != _normalized(a) for a in self.asked)):
                    action, target, comparison = check, revised, pair
                    self.terminal = obj.get("terminal")
                else:
                    message = _without_repeat(message, check)
        self.audit = {"action": action, "target": target if action else None,
                      "comparison": comparison if action else None,
                      "progress": self.progress, "verified_source": source if verified else None,
                      "mode": "located" if verified else "check_only"}
        if self.clarification and action == self.clarification:
            self.audit["clarification"] = True
        ref = ""
        if verified:
            from ai.agents.AiTaskPlatform.server_pull.redact import redact_text
            ref = f"可复查{self.sources[source]}（{location}），工具片段为 `{redact_text(quote.strip())[0]}`。\n\n"
        outstanding = [f"{TOOLS[r['tool']]}（{r['status']}）" for name, r in self.late.items()
                       if not verified or name != source]
        if outstanding:
            ref += "本轮判断尚未覆盖以下取证结果：" + "、".join(outstanding) + "。\n"
        if self.stale:
            return ref + "本轮未能完成对新增材料的判断，暂不沿用之前的排查建议。"
        if self.partial:
            ref += "部分记录不完整，不能据此排除其他原因。\n"
        if self.live:
            ref += "最新状态不能证明故障发生时的情况。\n"
        if not outstanding:
            notes = self.exclusions if not self.sources else []
            if verified and self.verified_fingerprint not in self.seen:
                notes = exclusion_notes(obj.get("exclusions"), [quote], "现场引文")
            if notes:
                self.audit["exclusions"] = notes
            if routes:
                lines = [f"若{r['when']}，{r['check']}" for r in routes]
                body = message or "\n".join(filter(None, (insight, action)))
                combined = "".join([body.replace("\n", ""), *lines])
                if _public_text(combined, limit=len(combined)):
                    self.audit["conditional_routes"] = routes
                    return ref + "\n".join(filter(None, [body, *lines]))
        if message:
            return ref + message
        if insight:
            return ref + "\n".join(dict.fromkeys(s for s in (insight, action) if s))
        if target and action:
            prefix = {"answered": "根据你对上一步的反馈，接下来要确认",
                      "corrected": "按修正后的前提，需要重新确认",
                      "blocked": "原记录暂时无法取得，可以换个来源确认"}.get(self.response, "目前需要确认")
            ref += f"{prefix}{target}。\n"
        if action:
            return ref + action
        if ref:
            return ref.strip()
        return "现有材料还不足以进一步定位原因。"

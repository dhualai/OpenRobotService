"""
双树派单历史评测：拿历史已处理工单（title/description + 项目）跑双树派单，和实际处理人对比。

为什么单独一个脚本（而不是复用旧的 run_eval.py）：
    - run_eval.py 评估的是旧流水线（部门路由 + 排名）。这里评估的是双树派单（primary 模式）。
    - 除了 Top1，还看「候选召回」（真实处理人有没有进候选），因为召回不够时，再怎么重排都救不回来。
    - 保存每条工单点亮的技能树叶子，供 suggest_tree_calibration.py 做技能树负责人校准。

指标（见 compute_metrics）：
    - top1：预测指派人 == 真实处理人
    - candidate_recall：真实处理人在候选名单里（含最终预测）
    - high_conf_wrong：置信度 >= 0.85 但派错（衡量置信度有没有区分度）
    - pred_never_truth：预测给了「历史上从没处理过任何工单」的人（多半是误报：占位账号、不在该队列里的人）
    - 无 LLM 参照：标题描述最近邻投票的 Top1 / 召回（knn_baseline，leave-one-out）

注意：真实处理人是人工派单的结果，同类问题里几个人可以互换，Top1 会低估实际可用度；
并且这份数据是调度团队的队列，车端、硬件的差异在里面验证不了。

用法（仓库根目录）：
    .venv/Scripts/python.exe ai/agents/AiDiagnosisPlatform/assigner/eval/run_dual_tree_history_eval.py --limit 20
    .venv/Scripts/python.exe ai/agents/AiDiagnosisPlatform/assigner/eval/run_dual_tree_history_eval.py \\
        --baseline ai/agents/AiDiagnosisPlatform/assigner/eval/data/dual_tree_eval_baseline.json
会调用真实 LLM，约 300 条 / 6 并发 / 8 分钟。
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import contextvars
import json
import math
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

_project_root = Path(__file__).resolve().parents[5]
for _p in (str(_project_root), str(_project_root / "backend")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

DATA_DIR = Path(__file__).parent / "data"
DATASET_FILE = DATA_DIR / "eval_dataset.json"
HIGH_CONF = 0.85


# ───────────────────────── 纯函数（可单测，不依赖 LLM / DB）─────────────────────────

def clean_text(value: Any) -> str:
    """去掉评论/描述里的 HTML 标签并压缩空白。"""
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def compute_metrics(rows: List[dict], high_conf: float = HIGH_CONF) -> Dict[str, Any]:
    """rows 每条至少含 truth / pred / conf / cands（候选姓名列表）。"""
    n = len(rows)
    answered = [r for r in rows if r.get("pred")]
    truth_names = {r["truth"] for r in rows if r.get("truth")}

    top1 = sum(1 for r in answered if r["pred"] == r["truth"])
    recall = sum(
        1 for r in answered
        if r["pred"] == r["truth"] or r["truth"] in (r.get("cands") or [])
    )
    high_conf_wrong = sum(
        1 for r in answered
        if r["pred"] != r["truth"] and (r.get("conf") or 0) >= high_conf
    )
    pred_never_truth = sum(1 for r in answered if r["pred"] not in truth_names)

    per_person: Dict[str, List[int]] = collections.defaultdict(lambda: [0, 0])
    for r in answered:
        per_person[r["truth"]][1] += 1
        per_person[r["truth"]][0] += int(r["pred"] == r["truth"])

    history_added_rows = sum(1 for r in rows if r.get("history_added"))
    picked_history_only = sum(
        1 for r in answered if r["pred"] in (r.get("history_added") or [])
    )
    picked_history_only_correct = sum(
        1 for r in answered
        if r["pred"] in (r.get("history_added") or []) and r["pred"] == r["truth"]
    )

    return {
        "n": n,
        "history_added_rows": history_added_rows,
        "picked_history_only": picked_history_only,
        "picked_history_only_correct": picked_history_only_correct,
        "answered": len(answered),
        "no_result": n - len(answered),
        "top1": top1,
        "top1_rate": top1 / n if n else 0.0,
        "candidate_recall": recall,
        "candidate_recall_rate": recall / n if n else 0.0,
        "high_conf_wrong": high_conf_wrong,
        "pred_never_truth": pred_never_truth,
        "per_person": {k: tuple(v) for k, v in per_person.items()},
    }


def knn_baseline(dataset: List[dict], k: int = 5) -> Dict[str, Any]:
    """无 LLM 参照：标题+描述字符二元组 TF-IDF，leave-one-out 最近邻投票。"""
    rows = [d for d in dataset if d.get("assignee_name")]
    n = len(rows)
    if n < 3:
        return {"n": n, "top1_rate": 0.0, "top3_rate": 0.0}

    def grams(d: dict) -> collections.Counter:
        s = clean_text((d.get("title") or "") + " " + (d.get("description") or ""))
        return collections.Counter(s[i:i + 2] for i in range(len(s) - 1))

    docs = [grams(d) for d in rows]
    df: collections.Counter = collections.Counter()
    for g in docs:
        df.update(g.keys())
    vecs = [{t: c * math.log((n + 1) / (df[t] + 1)) for t, c in g.items()} for g in docs]
    norms = [math.sqrt(sum(x * x for x in v.values())) or 1.0 for v in vecs]
    truth = [d["assignee_name"] for d in rows]

    def cos(i: int, j: int) -> float:
        a, b = vecs[i], vecs[j]
        if len(a) > len(b):
            a, b = b, a
        return sum(x * b.get(t, 0.0) for t, x in a.items()) / (norms[i] * norms[j])

    top1 = top3 = 0
    for i in range(n):
        sims = sorted(((cos(i, j), j) for j in range(n) if j != i), reverse=True)[:k]
        vote: collections.Counter = collections.Counter()
        for s, j in sims:
            vote[truth[j]] += s
        ranked = [name for name, _ in vote.most_common(3)]
        top1 += bool(ranked) and ranked[0] == truth[i]
        top3 += truth[i] in ranked
    return {"n": n, "top1_rate": top1 / n, "top3_rate": top3 / n}


def format_report(metrics: Dict[str, Any], knn: Optional[Dict[str, Any]] = None,
                  baseline: Optional[Dict[str, Any]] = None) -> str:
    def pct(x: float) -> str:
        return f"{x:.1%}"

    def delta(key: str) -> str:
        if not baseline:
            return ""
        d = metrics[key] - baseline[key]
        return f"  (较基线 {d:+.1%})" if key.endswith("_rate") else f"  (较基线 {d:+d})"

    lines = [
        f"样本数 {metrics['n']}，出结果 {metrics['answered']}，无结果 {metrics['no_result']}",
        f"Top1 命中            {metrics['top1']}/{metrics['n']} = {pct(metrics['top1_rate'])}{delta('top1_rate')}",
        f"候选召回(真人在候选内) {metrics['candidate_recall']}/{metrics['n']} = {pct(metrics['candidate_recall_rate'])}{delta('candidate_recall_rate')}",
        f"高置信(>={HIGH_CONF})但派错  {metrics['high_conf_wrong']}{delta('high_conf_wrong')}",
        f"预测给历史上从未处理过工单的人 {metrics['pred_never_truth']}{delta('pred_never_truth')}",
    ]
    if metrics.get("history_added_rows"):
        lines.append(
            f"历史相似补进候选的工单 {metrics['history_added_rows']} 条；"
            f"最终选中「仅历史命中」的人 {metrics['picked_history_only']} 条，其中对 {metrics['picked_history_only_correct']} 条"
        )
    if knn:
        lines.append(
            f"[参照·无LLM最近邻] Top1 {pct(knn['top1_rate'])}，Top3 召回 {pct(knn['top3_rate'])}（n={knn['n']}）"
        )
    return "\n".join(lines)


# ───────────────────────── 跑双树（需要 LLM 与本地库）─────────────────────────

def load_dataset(path: Path = DATASET_FILE) -> List[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                return v
    return data if isinstance(data, list) else []


# 当前正在评测的工单 id：离线历史库用它排除工单自己（leave-one-out）
_CURRENT_EVAL_TICKET: contextvars.ContextVar[str] = contextvars.ContextVar("eval_ticket", default="")


class DatasetHistoryRetriever:
    """评测用的离线历史库：数据集里的历史工单 + 真实 embedding，放内存里，不碰 Qdrant。

    接口和 RetrievalService.retrieve_dispatch_history 一致，检索时排除当前工单自己，
    避免「拿答案当线索」。文本构造和线上入库/查询共用 build_dispatch_ticket_text。
    """

    def __init__(self, rows: List[dict], embed, name_to_id: Optional[Dict[str, str]] = None):
        # 数据集里的 assigned_to 是 wechat 类 ID，和工程师池的本地 users.id 对不上，
        # 所以按「最终处理人姓名」映射到本地工程师 ID（线上入库用的就是本地 ID）；映射不到的人不进库。
        self._name_to_id = name_to_id
        if name_to_id is None:
            self._rows = [r for r in rows if r.get("assigned_to")]
        else:
            self._rows = [r for r in rows if r.get("assignee_name") in name_to_id]
        self._embed = embed
        self._vecs: Any = None
        self._cache: Dict[str, Any] = {}

    @staticmethod
    def _doc_text(row: dict) -> str:
        from ai.agents.AiDiagnosisPlatform.assigner.recall.dispatch_text import build_dispatch_ticket_text

        meta = row.get("metadata_info") if isinstance(row.get("metadata_info"), dict) else {}
        return build_dispatch_ticket_text(
            clean_text(row.get("title")) or "测试工单",
            clean_text(row.get("description")) or "测试描述",
            (meta.get("robot_type") or meta.get("robotType") or None),
            (meta.get("fault_code") or meta.get("faultCode") or None),
        )

    async def _embed_cached(self, text: str):
        if text not in self._cache:
            self._cache[text] = await self._embed(text)
        return self._cache[text]

    async def build(self, concurrency: int = 8) -> None:
        import numpy as np

        sem = asyncio.Semaphore(concurrency)

        async def one(row):
            async with sem:
                return await self._embed_cached(self._doc_text(row))

        vecs = await asyncio.gather(*[one(r) for r in self._rows])
        mat = np.asarray([np.asarray(v, dtype="float32") for v in vecs])
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        self._vecs = mat / np.where(norms == 0, 1.0, norms)

    async def retrieve_dispatch_history(self, query: str, top_k: int = 10, score_threshold=None) -> List[dict]:
        import numpy as np

        q = np.asarray(await self._embed_cached(query), dtype="float32")
        q = q / (np.linalg.norm(q) or 1.0)
        sims = self._vecs @ q
        me = _CURRENT_EVAL_TICKET.get()
        out: List[dict] = []
        for idx in np.argsort(-sims):
            row = self._rows[int(idx)]
            if me and str(row["ticket_id"]) == me:
                continue
            score = float(sims[int(idx)])
            if score_threshold is not None and score < score_threshold:
                break
            meta = row.get("metadata_info") if isinstance(row.get("metadata_info"), dict) else {}
            out.append({
                "engineer_id": (
                    self._name_to_id[row["assignee_name"]] if self._name_to_id is not None else row["assigned_to"]
                ),
                "score": score,
                "title": clean_text(row.get("title")),
                "description": clean_text(row.get("description")),
                "modules": [], "task_type": "",
                "fault_code": meta.get("fault_code") or "",
                "robot_type": meta.get("robot_type") or "",
                "closed_at": "",              # 评测不做时间衰减：数据集是同一时期的历史
                "ticket_id": str(row["ticket_id"]),
                "feed_type": "normal", "rejected_id": "", "reason": "",
            })
            if len(out) >= top_k:
                break
        return out


def _extract_trace(profile: Optional[dict]) -> Dict[str, Any]:
    dual = (profile or {}).get("dual_tree") or {}
    events = dual.get("events") or []
    history = dual.get("history") or {}
    return {
        "history_added": history.get("added") or [],
        "history_hits": history.get("hits") or [],
        "domains": dual.get("domains") or "",
        "lit_leaves": [
            {"id": str(e.get("node_id")), "name": e.get("node_name"), "parent": e.get("parent_name")}
            for e in events
            if e.get("tree") == "技能" and e.get("state") == "点亮" and e.get("node_name")
        ],
        "sides": dual.get("sides") or [],
        "timings_ms": dual.get("timings_ms") or {},
    }


async def _run_one(sem: asyncio.Semaphore, flow: Any, engineers: list, row: dict) -> dict:
    from ai.agents.AiDiagnosisPlatform.assigner.schemas import TicketContext

    meta = row.get("metadata_info") if isinstance(row.get("metadata_info"), dict) else {}
    ctx = TicketContext(
        id=f"eval_{row['ticket_id']}",
        title=clean_text(row.get("title")) or "测试工单",
        problem_description=clean_text(row.get("description")) or "测试描述",
        status="new",
        project_name=row.get("project_name") or None,
        robot_type=(meta.get("robot_type") or meta.get("robotType") or None),
        fault_code=(meta.get("fault_code") or meta.get("faultCode") or None),
    )
    out = {
        "ticket_id": row["ticket_id"],
        "title": ctx.title,
        "desc": ctx.problem_description[:200],
        "project": row.get("project_name") or "",
        "truth": row.get("assignee_name"),
        "pred": None, "conf": None, "decision_type": None, "reasoning": None,
        "cands": [], "domains": "", "lit_leaves": [], "error": None,
    }
    async with sem:
        _CURRENT_EVAL_TICKET.set(str(row["ticket_id"]))
        try:
            res = await flow.aassign(ctx, engineers)
        except Exception as e:  # 单条失败不影响整体
            out["error"] = repr(e)
            return out
    out.update({
        "pred": res.engineer_name,
        "conf": res.confidence_score,
        "decision_type": res.decision_type,
        "reasoning": res.reasoning,
        "cands": [c.get("name") or c.get("engineer_name") for c in (res.candidates or []) if c][:10],
    })
    out.update(_extract_trace(res.profile))
    return out


async def run_eval(
    dataset: List[dict],
    concurrency: int,
    history: str = "dataset",
    history_rows: Optional[List[dict]] = None,
    perf_override: Optional[Dict[str, Any]] = None,
) -> List[dict]:
    """history：dataset=用数据集自身建离线历史库（leave-one-out）；off=关闭历史这一路；qdrant=走线上向量库。

    history_rows：离线历史库用的完整数据集（不受 --limit 影响）；缺省用 dataset。
    """
    from ai.agents.AiDiagnosisPlatform.assigner import ensure_dispatch_ready, load_engineers

    engineers = load_engineers()
    if not engineers:
        raise RuntimeError("工程师画像为空，请检查 users 表人员数据是否就绪")
    flow = ensure_dispatch_ready()
    sem = asyncio.Semaphore(max(1, concurrency))

    patches = []
    if perf_override:
        from ai.agents.AiDiagnosisPlatform.assigner.settings import DUAL_TREE_PERF_DEFAULTS

        merged_perf = {**DUAL_TREE_PERF_DEFAULTS, **perf_override}
        patches.append(patch(
            "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter._perf_params",
            lambda config: dict(merged_perf),
        ))
    if history == "off":
        async def _empty(ticket, config=None):
            return {}, []

        patches.append(patch(
            "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter._recall_history", _empty
        ))
    elif history == "dataset":
        from ai.core import get_retrieval_service

        svc = await get_retrieval_service()
        await svc._ensure_clients()
        retriever = DatasetHistoryRetriever(
            history_rows or dataset, svc._embed_client.embed,
            name_to_id={e.name: e.id for e in engineers},
        )
        await retriever.build()

        async def _get_retriever(self):
            return retriever

        patches.append(patch(
            "ai.agents.AiDiagnosisPlatform.assigner.recall.history_recall.HistoryRecall._get_retriever",
            _get_retriever,
        ))
        # 纠错对按本地 tasks 表 id 反查，和数据集里的工单 id 不是一回事，评测里不用，免得串号
        patches.append(patch(
            "ai.agents.AiDiagnosisPlatform.assigner.sync.reassign_stats.load_correction_pairs",
            lambda ids: [],
        ))

    for p in patches:
        p.start()
    try:
        return await asyncio.gather(*[_run_one(sem, flow, engineers, row) for row in dataset])
    finally:
        for p in patches:
            p.stop()


def _parse_perf_override(raw: str) -> Optional[Dict[str, Any]]:
    """--perf-json 支持两种写法：key=value,key2=value2（推荐，PowerShell 下不用转义）或 JSON 对象。"""
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("{"):
        return json.loads(text)
    out: Dict[str, Any] = {}
    for part in text.split(","):
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        low = val.strip().lower()
        if low in ("true", "false"):
            out[key.strip()] = low == "true"
        else:
            try:
                out[key.strip()] = int(val)
            except ValueError:
                out[key.strip()] = val.strip()
    return out or None


def main() -> None:
    ap = argparse.ArgumentParser(description="双树派单历史评测")
    ap.add_argument("--dataset", default=str(DATASET_FILE))
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条（0=全部）")
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument(
        "--history", choices=["dataset", "off", "qdrant"], default="dataset",
        help="历史相似工单这一路：dataset=用数据集建离线历史库(leave-one-out，默认)；off=关闭；qdrant=线上向量库",
    )
    ap.add_argument(
        "--perf-json", default="",
        help='覆盖双树性能开关做 A/B，例如 \'{"merge_judge_weigh": true}\'（默认读 config.yaml）',
    )
    ap.add_argument(
        "--llm-cache-file", default="",
        help="LLM 调用的磁盘缓存(jsonl)。调参重跑时，提示词没变的步骤(判领域/叶子权重/选部门)直接复用，只重算变化的步骤；"
             "改了树、提示词或模型后请换文件或删除",
    )
    ap.add_argument("--output", default="", help="结果 JSON 路径，默认 data/dual_tree_eval_<时间>.json")
    ap.add_argument("--baseline", default="", help="与某次结果对比的 JSON 路径")
    args = ap.parse_args()

    full_dataset = [d for d in load_dataset(Path(args.dataset)) if d.get("assignee_name")]
    dataset = full_dataset[: args.limit] if args.limit else full_dataset
    print(f"评测 {len(dataset)} 条工单，并发 {args.concurrency}，历史相似={args.history}……")

    from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.llm_cache import LLM_CACHE

    if args.llm_cache_file:
        loaded = LLM_CACHE.use_disk(args.llm_cache_file)
        print(f"LLM 磁盘缓存：{args.llm_cache_file}（已载入 {loaded} 条）")

    t0 = time.time()
    perf_override = _parse_perf_override(args.perf_json)
    rows = asyncio.run(run_eval(
        dataset, args.concurrency, args.history,
        history_rows=full_dataset, perf_override=perf_override,
    ))
    print(f"LLM 缓存统计：{LLM_CACHE.stats()}")
    out_path = Path(args.output) if args.output else DATA_DIR / f"dual_tree_eval_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")

    metrics = compute_metrics(rows)
    baseline_metrics = None
    if args.baseline:
        baseline_metrics = compute_metrics(json.loads(Path(args.baseline).read_text(encoding="utf-8")))
    print(format_report(metrics, knn_baseline(dataset), baseline_metrics))
    print(f"耗时 {time.time() - t0:.0f}s，结果已保存：{out_path}")


if __name__ == "__main__":
    main()

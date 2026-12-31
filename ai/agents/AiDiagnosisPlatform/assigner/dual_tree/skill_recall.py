"""技能语义只提供职责证据，不改变领域或授予人员职责。"""

import asyncio

import numpy as np

from ai.core.logging import get_logger
from .catalog import SkillLeaf

logger = get_logger(__name__)
_index_lock = asyncio.Lock()
_index = None


async def _skill_matrix(client, texts):
    """只保留当前目录。并发首单共用一次建索引，题面不写入技能索引。"""
    global _index
    async with _index_lock:
        if _index is None or _index[0] is not client or _index[1] != texts:
            matrix = np.asarray(await client.embed_batch(texts, normalize=True))
            if matrix.ndim != 2 or len(matrix) != len(texts) or not np.isfinite(matrix).all():
                raise ValueError("无效的技能向量")
            _index = (client, texts, matrix)
        return _index[2]


async def recall_skills(ticket: dict, leaves: list[SkillLeaf]) -> list[str]:
    title = ticket.get("title") or ""
    body = ticket.get("problem_description") or ""
    model = ticket.get("robot_type") or ""
    evidence = "\n".join((model, title, body))
    # 完整型号可同时对应多个厂家，不按前缀决定归属，也不受向量截断影响。
    exact = [leaf.id for leaf in leaves if leaf.matching_models(evidence)]
    if not leaves or not evidence.strip():
        return exact
    try:
        from ai.core.embed import get_embed_client

        client = await get_embed_client()
        # 复用 EmbedClient 的文本缓存，职责或车型变化时只重算变更项。
        docs = [
            f"{leaf.name} {leaf.description or leaf.anchor} {' '.join(leaf.vehicle_models)}"
            for leaf in leaves
        ]
        # 长职责里的单项操作容易被其他业务稀释，分句召回后仍携带完整职责解释边界。
        parts = [(i, sentence.strip()) for i, leaf in enumerate(leaves)
                 for sentence in leaf.description.split("。") if sentence.strip()]
        query = f"{title} {model} {body[:600]}".strip()
        matrix = await _skill_matrix(client, [*docs, *(part for _, part in parts)])
        query_vector = await client.embed(query, normalize=True)
        sims = matrix @ query_vector
        if len(sims) != len(leaves) + len(parts) or not np.isfinite(sims).all():
            return exact
        full = sims[:len(leaves)]
        best = full.copy()
        for (i, _), score in zip(parts, sims[len(leaves):]):
            best[i] = max(best[i], score)
        scores = (full + best) / 2
        top = np.argsort(-scores, kind="stable")[:6]
        return list(dict.fromkeys(exact + [leaves[i].id for i in top if scores[i] > 0]))
    except Exception as exc:
        logger.warning(f"技能向量不可用，保留完整目录和车型专项 ({type(exc).__name__})")
        return exact

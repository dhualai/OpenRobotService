"""AI 单测通用替身。每个用例自行创建实例，避免共享状态。"""

import json
from types import SimpleNamespace


class _Vector:
    def __init__(self, v):
        self._v = v

    def tolist(self):
        return self._v


class FakeEmbed:
    async def embed(self, text):
        return _Vector([0.1] * 8)

    async def get_dimension(self):
        return 8


class FakeSearchResult:
    def __init__(self, rid, title, *, vector_score=0.0, sparse_score=0.0, domain="", sub_domain=""):
        self.id = rid
        self.title = title
        self.vector_score = vector_score
        self.sparse_score = sparse_score
        self.domain = domain
        self.sub_domain = sub_domain


def platform_with_retriever(calls, ret):
    from ai.agents.AiDiagnosisPlatform.pipeline import AiDiagnosisPlatform

    p = AiDiagnosisPlatform()

    async def retrieve_domain_dual(query, domain, top_k=8, query_filter=None):
        calls.append({"query": query, "domain": domain, "top_k": top_k, "filter": query_filter})
        return ret() if callable(ret) else ret

    p._retriever = SimpleNamespace(retrieve_domain_dual=retrieve_domain_dual)
    return p


class FakeMemoryManager:
    def __init__(self, mem):
        self._mem = mem

    async def get_memory(self, session_id):
        return self._mem


def ticket_json(**extra) -> str:
    payload = {
        "title": "激光传感器故障",
        "type": "problem",
        "priority": "中",
        "description": "传感器无数据，需排查。",
    }
    payload.update(extra)
    return json.dumps(payload, ensure_ascii=False)


class FakeComment:
    """替身：只需要 created_by / content 两个属性。"""

    def __init__(self, created_by, content="正文"):
        self.created_by = created_by
        self.content = content

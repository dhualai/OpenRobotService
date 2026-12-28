"""调度总专家：从目录编排候选任务链，给同一次规划提供跨平台核对依据。"""
from itertools import pairwise


class SchedulingExpert:
    """目录表示产品机制；选中某条路线或某个取证来源不证明现场走过它。"""

    def __init__(self, steps):
        self.steps = steps

    @staticmethod
    def index(steps, groups):
        # 路线也可能只表示对照关系。只索引逐跳存在有向业务依赖的连续段。
        for step in steps.values():
            step["_chains"] = []
        for group in groups.values():
            for name, ids in group["routes"]:
                segment = []
                for key in ids.split() + [None]:
                    if segment and segment[-1] not in steps.get(key, {}).get("_producers", {}):
                        if len(segment) > 1:
                            chain = (name, tuple(segment))
                            for node in segment:
                                steps[node]["_chains"].append(chain)
                        segment = []
                    if key in steps:
                        segment.append(key)

    def shortlist(self, candidates, previous):
        """相关环节共同出现的路线优先；同分按召回顺序，限制上下文大小。"""
        chains = dict.fromkeys(route for k in candidates for route in self.steps[k]["_chains"])

        def score(route):
            nodes = route[1]
            return (sum(k in nodes for k in candidates), previous in nodes,
                    sum(len(candidates) - i for i, k in enumerate(candidates) if k in nodes))

        if not chains:
            return []
        ranked = sorted(chains, key=score, reverse=True)
        anchor = next((r for r in ranked if candidates[0] in r[1]), ranked[0])
        # 第二条链必须能解释同一环节的分支、上轮待核交接或多个一致线索。
        remaining = [r for r in ranked if r != anchor and (
            candidates[0] in r[1] or previous in r[1] or score(r)[0] > 1)]
        if not remaining:
            return [anchor]
        second = next((r for r in remaining if previous in r[1] and previous not in anchor[1]), remaining[0])
        return [anchor, second]

    def related(self, candidates):
        """按已校验的有向业务链补齐交接，孤立的相似项不参与扩展。"""
        routes = dict.fromkeys(r for k in candidates for r in self.steps[k]["_chains"])
        weights = {k: len(candidates) - i for i, k in enumerate(candidates)}
        supported = [nodes for _, nodes in routes if len(weights.keys() & set(nodes)) >= 2]
        if not supported:
            return []
        nodes = max(supported, key=lambda route: sum(weights.get(k, 0) for k in route))
        anchors = [k for k in candidates if k in nodes]
        positions = [nodes.index(k) for k in anchors]
        span = nodes[min(positions):max(positions) + 1]
        # 两条链均有依据时保留另一个高位线索，再从主查点向外补交接。
        other = [k for k in candidates[:2] if k not in nodes and any(k in r for r in supported)]
        bridge = sorted(span, key=lambda k: abs(nodes.index(k) - positions[0]))
        return list(dict.fromkeys([*anchors[:2], *other, *anchors, *bridge]))[:4]

    def _platforms(self, key):
        # 目录的来源标签指向取证平台，和责任技能分开，不能据此归责。
        return list(dict.fromkeys(s.partition(" · ")[0] for s in self.steps[key]["sources"]))

    def navigation(self, candidates, previous):
        routes = self.shortlist(candidates, previous)
        lines = []
        keys = dict.fromkeys(candidates)
        for name, nodes in routes:
            keys.update(dict.fromkeys(nodes))
            lines.append(name + "：" + " → ".join(
                f"{k} {self.steps[k]['name']}（{'/'.join(self._platforms(k))}）" for k in nodes))
        return "\n".join(lines), tuple(keys)

    def decision(self, observed, focus):
        """输出查证范围，供运行轨迹与下一轮使用。没有观测时不猜起点。"""
        if not isinstance(focus, str) or focus not in self.steps:
            return None
        if not isinstance(observed, str) or observed not in self.steps:
            observed = None
        step = self.steps[focus]
        result = {"focus": focus, "observed": observed, "sources": step["sources"],
                  "skills": step["_skills"], "platforms": self._platforms(focus),
                  "observed_platforms": self._platforms(observed) if observed else [], "paths": []}
        if not observed or observed == focus:
            return result
        paths = {}
        for src, dst in ((observed, focus), (focus, observed)):
            if src in self.steps[dst]["_producers"]:
                paths[src, dst] = None
        for _, nodes in step["_chains"]:
            if observed in nodes:
                left, right = sorted((nodes.index(observed), nodes.index(focus)))
                paths[nodes[left:right + 1]] = None
        result["paths"] = [list(path) for path in paths]
        return result

    def branches(self, focus, routes):
        """结果是假设。只允许沿当前环节的真实相邻依赖查证，不从旁证或相似度推导交接。"""
        from .reply_validation import _public_text

        if not isinstance(focus, str) or focus not in self.steps or not isinstance(routes, list):
            return []
        branches = []
        for route in routes[:2]:
            if not isinstance(route, dict):
                continue
            dest = route.get("step")
            if not isinstance(dest, str) or dest not in self.steps or dest == focus:
                continue
            step = self.steps[dest]
            if dest not in self.steps[focus]["_producers"] and focus not in step["_producers"]:
                continue
            condition = _public_text(route.get("when"), limit=72)
            if not condition or any(c in condition for c in "。！？；;"):
                continue
            if any(b["when"] == condition or b["step"] == dest for b in branches):
                continue
            if step["minimumEvidence"] and _public_text(f"若{condition}，核对{step['minimumEvidence']}。", limit=240):
                branches.append({"when": condition, "step": dest})
        return branches

    def execution(self, observed, focus, records):
        """目录只决定核对顺序；现场只标记可定位的日志和编号，缺记录不推断失败。"""
        from .field_links import log_sources

        decision = self.decision(observed, focus)
        if not decision:
            return None
        paths = decision["paths"]
        nodes = paths[0] if len(paths) == 1 else list(dict.fromkeys(filter(None, (decision["observed"], focus))))
        checks = {key: log_sources(self.steps, key, None) for key in nodes}
        coverage, links = {}, []
        for row in records:
            source_id = row.get("source_id", row["tool"])
            if row["tool"] == "usp_vehicle_state" and row.get("at"):
                for source in row.get("sources", ()):
                    key = {"mqtt_state": "base.mqtt", "dynamic_map": "algo:DYNAMIC_MAP"}[source]
                    coverage.setdefault(key, []).append([source_id, 1, False])
            if row["tool"] != "usp_log_window":
                continue
            for src, count in row.get("hits", {}).items():
                coverage.setdefault(src, []).append([source_id, count, bool(row.get("partial"))])
            for edge in row.get("links", []):
                if edge["next_source"] != edge["source"]:
                    links.append({"取证": source_id, "来源": [edge["source"], edge["entry"]],
                                  "关联": [edge["origin"], edge["seed"], edge["kind"], edge["id"]],
                                  "查证端": edge["next_source"], "同类型同号条目": edge.get("next_entry")})
        if not coverage and not links:
            return None
        steps = {}
        for key, sources in checks.items():
            rows = [item for src in sources for item in coverage.get(src, ())]
            if not rows:
                status = "尚无对应记录"
            elif any(count and not partial for _, count, partial in rows):
                status = "来源有命中，执行待核"
            elif any(partial for _, _, partial in rows):
                status = "记录不完整"
            else:
                status = "所查窗口未命中"
            steps[key] = {"来源": sources, "取证": status}
        return {"环节": steps, "来源覆盖[工具,命中数,不完整]": coverage, "编号关联": links}

    def context(self, observed, focus):
        decision = self.decision(observed, focus)
        if not decision or not decision["observed"] or observed == focus:
            return ""
        lines = [f"【反馈涉及 {observed}，待核 {focus}】"]
        if not decision["paths"]:
            lines.append("目录无直接交接依据。")
        for path in decision["paths"][:2]:
            lines.append("→".join(path) + " 的待核条件：" + "；".join(
                "、".join(self.steps[dst]["_producers"][src]) for src, dst in pairwise(path)))
        return "\n".join(lines) + "\n"

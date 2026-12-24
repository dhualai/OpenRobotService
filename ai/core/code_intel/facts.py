"""源码事实抽取（只进模型内部证据，绝不直接输出给用户）。

支持 Python AST（枚举/常量/默认值/字段/映射/接口路由）与 TS/TSX/JS 正则
抽取；其余文本走行级事实抽取（错误码/配置/字段）。抽取结果仅保留结构化
事实 + 少量内部上下文片段（后续由输出守卫拦截泄漏）。
"""
from __future__ import annotations

import ast
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .exclusions import sanitize_secret_text

_MAX_VALUE_CHARS = 320
_MAX_SNIPPET_CHARS = 500

# inline comment：不在引号内的 # 注释（简化处理，够用）
_COMMENT_RE = re.compile(r"#\s*(.+?)\s*$")


def _short_value(value: Any) -> str:
    if isinstance(value, (dict, list, tuple, set)):
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except Exception:  # noqa: BLE001
            text = str(value)
    else:
        text = str(value)
    text = text.replace("\n", " ").strip()
    if len(text) > _MAX_VALUE_CHARS:
        text = text[:_MAX_VALUE_CHARS - 1] + "…"
    return text


def _literal(node: ast.AST) -> Tuple[bool, Any]:
    """尽量把 AST 节点转成字面值（支持简单负号/None/bool）。"""
    try:
        return True, ast.literal_eval(node)
    except Exception:  # noqa: BLE001
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            ok, v = _literal(node.operand)
            if ok and isinstance(v, (int, float)):
                return True, -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.Name) and node.id in ("True", "False", "None"):
            return True, {"True": True, "False": False, "None": None}[node.id]
        return False, None


def _line_comment(lines: List[str], lineno: int) -> str:
    if lineno < 1 or lineno > len(lines):
        return ""
    line = lines[lineno - 1]
    if "#" not in line:
        return ""
    # 避免把字符串里的 # 当注释：取最后一个不在引号里的 #
    quote = None
    cut = -1
    for i, ch in enumerate(line):
        if ch in ("'", '"'):
            if quote == ch:
                quote = None
            elif quote is None:
                quote = ch
        elif ch == "#" and quote is None:
            cut = i
            break
    if cut < 0:
        return ""
    c = line[cut + 1:].strip()
    return c[:120]


def _preceding_comment(lines: List[str], lineno: int, max_lines: int = 2) -> str:
    out: List[str] = []
    i = lineno - 2
    while i >= 0 and len(out) < max_lines:
        s = lines[i].strip()
        if s.startswith("#"):
            c = s.lstrip("#").strip()
            if c:
                out.append(c)
            i -= 1
        else:
            break
    return " / ".join(reversed(out))[:120]


def _snippet(lines: List[str], lineno: int, radius: int = 1) -> str:
    start = max(0, lineno - 1 - radius)
    end = min(len(lines), lineno + radius)
    text = "\n".join(lines[start:end])
    text = sanitize_secret_text(text)
    if len(text) > _MAX_SNIPPET_CHARS:
        text = text[:_MAX_SNIPPET_CHARS]
    return text


def _classify_constant(path: str, name: str, value: Any, comment: str = "") -> str:
    low_path = path.lower()
    n = (name or "").upper()
    if any(k in low_path for k in ("error_code", "errorcode", "error_msg", "error_message", "errcode", "api_response")):
        if isinstance(value, (int, float)) and (name.isupper() or "ERROR" in n or "ERR" in n or "CODE" in n):
            return "error_code"
        if "ERROR" in n or "ERR" in n or "CODE" in n:
            return "error_code"
    if any(k in n for k in ("DEFAULT", "DEFAULTS")):
        return "default"
    if any(k in low_path for k in ("config", "settings", "parameter", "const")):
        return "config"
    if isinstance(value, dict):
        return "mapping"
    # 中文错误提示常量
    if isinstance(value, str) and re.search(r"[\u4e00-\u9fff]", value) and any(
            k in low_path for k in ("error", "msg", "message", "response")):
        return "error_message"
    return "constant"


def _extract_dict_entries(path: str, var_name: str, node: ast.Dict, lines: List[str], lineno: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for k_node, v_node in zip(node.keys, node.values):
        if k_node is None:
            continue
        ok1, k = _literal(k_node)
        ok2, v = _literal(v_node)
        if not ok1:
            continue
        val = v if ok2 else _short_value(ast.unparse(v_node) if hasattr(ast, "unparse") else "")
        kind = "mapping"
        ks = str(k)
        if k_node.lineno and _classify_constant(path, var_name, val) == "error_code":
            kind = "error_code"
        elif isinstance(val, (int, float)) and (ks.isupper() or "CODE" in ks.upper() or "ERR" in ks.upper()):
            kind = "error_code"
        elif isinstance(val, str) and re.search(r"[\u4e00-\u9fff]", val) and any(
                x in path.lower() for x in ("error", "msg", "message", "i18n", "locale", "translat")):
            kind = "error_message"
        out.append({
            "kind": kind,
            "key": ks,
            "name": f"{var_name}.{ks}",
            "value": _short_value(val),
            "label": "",
            "line": getattr(k_node, "lineno", lineno),
            "symbol": var_name,
        })
        if len(out) >= 60:
            break
    return out


def extract_facts_from_python(source: str, path: str, symbol: str = "") -> List[Dict[str, Any]]:
    lines = source.split("\n")
    facts: List[Dict[str, Any]] = []
    try:
        tree = ast.parse(source)
    except Exception:  # noqa: BLE001
        return extract_line_facts(source, path)

    def add(kind: str, key: str, value: Any, lineno: int, symbol: str = "",
            name: str = "", label: str = "") -> None:
        if len(facts) >= 260:
            return
        key = str(key or "").strip()
        if not key:
            return
        facts.append({
            "kind": kind,
            "key": key,
            "name": name or key,
            "value": _short_value(value),
            "label": (label or "")[:160],
            "line": int(lineno or 0),
            "symbol": symbol or "",
            "path": path,
        })

    def _is_enum_class(node: ast.ClassDef) -> bool:
        for b in node.bases:
            nm = b.id if isinstance(b, ast.Name) else (b.attr if isinstance(b, ast.Attribute) else "")
            if nm in ("Enum", "IntEnum", "StrEnum", "Flag", "IntFlag") or nm.endswith("Enum"):
                return True
        return node.name.endswith("Enum") or node.name in ("ErrorCode",)

    _top_ids = {id(n) for n in tree.body}
    # 类：枚举/dataclass/DTO/配置类
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            is_enum = _is_enum_class(node)
            cls_low = node.name.lower()
            dto_like = any(k in cls_low for k in ("dto", "vo", "request", "response", "model", "schema", "param", "config"))
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    for tgt in stmt.targets:
                        if not isinstance(tgt, ast.Name):
                            continue
                        ok, val = _literal(stmt.value)
                        if not ok:
                            if isinstance(stmt.value, ast.Dict):
                                facts.extend(_extract_dict_entries(path, f"{node.name}.{tgt.id}", stmt.value, lines, stmt.lineno))
                            continue
                        comment = _line_comment(lines, stmt.lineno) or _preceding_comment(lines, stmt.lineno)
                        if is_enum:
                            kind = "enum"
                            if any(k in path.lower() for k in ("error", "errcode", "response")) and isinstance(val, int):
                                kind = "error_code"
                            add(kind, tgt.id, val, stmt.lineno, symbol=node.name,
                                name=f"{node.name}.{tgt.id}", label=comment)
                        else:
                            kind = _classify_constant(path, tgt.id, val, comment)
                            if dto_like and kind == "constant":
                                kind = "default"
                            add(kind, tgt.id, val, stmt.lineno, symbol=node.name,
                                name=f"{node.name}.{tgt.id}", label=comment)
                elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    fname = stmt.target.id
                    if stmt.value is not None:
                        ok, val = _literal(stmt.value)
                        if ok:
                            comment = _line_comment(lines, stmt.lineno) or _preceding_comment(lines, stmt.lineno)
                            kind = "field" if (dto_like or is_enum) else _classify_constant(path, fname, val, comment)
                            if is_enum:
                                kind = "enum"
                            add(kind, fname, val, stmt.lineno, symbol=node.name,
                                name=f"{node.name}.{fname}", label=comment)
                        else:
                            # Field(default=..., description=...)
                            call = stmt.value
                            if isinstance(call, ast.Call):
                                default_val, desc = _parse_field_call(call)
                                if default_val is not None:
                                    add("default" if any(k in fname.lower() for k in ("default", "timeout", "limit", "enable")) else "field",
                                        fname, default_val, stmt.lineno, symbol=node.name,
                                        name=f"{node.name}.{fname}", label=desc)
                    else:
                        # 纯字段声明（无默认值）：仍记录字段存在，value 记类型
                        ann = ast.unparse(stmt.annotation) if hasattr(ast, "unparse") else ""
                        add("field", fname, ann, stmt.lineno, symbol=node.name,
                            name=f"{node.name}.{fname}", label=_line_comment(lines, stmt.lineno))
            # 路由装饰器（FastAPI/Flask/Flask-RESTX）
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call):
                    fn = dec.func
                    attr = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                    if attr in ("route", "get", "post", "put", "delete", "patch"):
                        if dec.args:
                            ok, path_val = _literal(dec.args[0])
                            if ok:
                                methods = attr.upper()
                                for kw in dec.keywords:
                                    if kw.arg == "methods":
                                        okm, mv = _literal(kw.value)
                                        if okm:
                                            methods = ",".join(str(x).upper() for x in mv) if isinstance(mv, (list, tuple)) else str(mv)
                                add("api", str(path_val), methods, dec.lineno, symbol=node.name,
                                    name=f"{node.name}:{methods}", label="")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and id(node) in _top_ids:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for tgt in targets:
                if not isinstance(tgt, ast.Name):
                    continue
                name = tgt.id
                val_node = node.value
                if val_node is None:
                    continue
                ok, val = _literal(val_node)
                comment = _line_comment(lines, node.lineno) or _preceding_comment(lines, node.lineno)
                if ok:
                    kind = _classify_constant(path, name, val, comment)
                    add(kind, name, val, node.lineno, symbol=name, name=name, label=comment)
                elif isinstance(val_node, ast.Dict):
                    facts.extend(_extract_dict_entries(path, name, val_node, lines, node.lineno))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # 路由装饰器（FastAPI/Flask/Flask-RESTX）——函数级（类级另处理）
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call):
                    fn = dec.func
                    attr = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                    if attr in ("route", "get", "post", "put", "delete", "patch") and dec.args:
                        ok, path_val = _literal(dec.args[0])
                        if ok:
                            methods = attr.upper()
                            for kw in dec.keywords:
                                if kw.arg == "methods":
                                    okm, mv = _literal(kw.value)
                                    if okm:
                                        methods = ",".join(str(x).upper() for x in mv) if isinstance(mv, (list, tuple)) else str(mv)
                            add("api", str(path_val), methods, dec.lineno, symbol=node.name,
                                name=f"{node.name}:{methods}", label="")
            doc = (ast.get_docstring(node) or "").split("\n")[0][:160] if ast.get_docstring(node) else ""
            if not node.name.startswith("_"):
                add("function", node.name, f"line {node.lineno}", node.lineno,
                    symbol=node.name, name=node.name, label=doc)
    return facts


def _is_inside_class(tree: ast.AST, target: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for child in ast.walk(node):
                if child is target:
                    return True
    return False


def _parse_field_call(call: ast.Call) -> Tuple[Optional[Any], str]:
    default_val = None
    desc = ""
    for kw in call.keywords:
        if kw.arg == "default":
            ok, v = _literal(kw.value)
            if ok:
                default_val = v
        elif kw.arg in ("description", "title", "help"):
            ok, v = _literal(kw.value)
            if ok and isinstance(v, str):
                desc = v[:120]
    if default_val is None and call.args:
        ok, v = _literal(call.args[0])
        if ok:
            default_val = v
    return default_val, desc


_TS_ENUM_RE = re.compile(r"(?:export\s+)?(?:const\s+)?enum\s+(\w+)\s*\{([^}]*)\}", re.S)
_TS_IFACE_RE = re.compile(r"(?:export\s+)?(?:interface|type)\s+(\w+)\s*(?:=\s*)?\{([^}]*)\}", re.S)
_TS_VAR_RE = re.compile(r"(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*([^;\n]+)", re.S)
_TS_LINE_ENTRY_RE = re.compile(r"^\s*(['\"]?[\w\u4e00-\u9fff.\-]+['\"]?)\s*[:=]\s*(.+?),?\s*(?://\s*(.*))?$")


def extract_facts_from_ts(source: str, path: str) -> List[Dict[str, Any]]:
    lines = source.split("\n")
    facts: List[Dict[str, Any]] = []

    def add(kind: str, key: str, value: Any, lineno: int, symbol: str = "",
            name: str = "", label: str = "") -> None:
        if len(facts) >= 260:
            return
        facts.append({
            "kind": kind, "key": str(key), "name": name or str(key),
            "value": _short_value(value), "label": label[:160],
            "line": lineno, "symbol": symbol, "path": path,
        })

    for m in _TS_ENUM_RE.finditer(source):
        name = m.group(1)
        line_no = source[:m.start()].count("\n") + 1
        body = m.group(2)
        base_line = source[:m.start(2)].count("\n") + 1
        for i, raw in enumerate(body.split("\n")):
            entry = raw.strip().rstrip(",")
            if not entry or entry.startswith("//"):
                continue
            em = re.match(r"(\w+)\s*=\s*(.+?)(?://\s*(.*))?$", entry)
            if em:
                add("enum", em.group(1), em.group(2).strip().rstrip(",;"), base_line + i,
                    symbol=name, name=f"{name}.{em.group(1)}", label=(em.group(3) or "").strip())
            else:
                nm = re.match(r"(\w+)\s*(?://\s*(.*))?$", entry)
                if nm:
                    add("enum", nm.group(1), nm.group(1), base_line + i,
                        symbol=name, name=f"{name}.{nm.group(1)}", label=(nm.group(2) or "").strip())
    for m in _TS_IFACE_RE.finditer(source):
        name = m.group(1)
        base_line = source[:m.start(2)].count("\n") + 1
        for i, raw in enumerate(m.group(2).split("\n")):
            s = raw.strip().rstrip(",;")
            if not s or s.startswith("//") or s.startswith("*") or s.startswith("/*"):
                continue
            fm = re.match(r"(\w+)\??\s*:\s*([^;]+?)(?://\s*(.*))?$", s)
            if fm:
                add("field", fm.group(1), fm.group(2).strip(), base_line + i,
                    symbol=name, name=f"{name}.{fm.group(1)}", label=(fm.group(3) or "").strip())
    for m in _TS_VAR_RE.finditer(source):
        name = m.group(1)
        val = m.group(2).strip()
        line_no = source[:m.start()].count("\n") + 1
        if len(val) > 200:
            continue
        if val.startswith(("{", "[")):
            # 对象/数组常量由行级抽取补充，避免整块 JSON 进事实
            continue
        kind = _classify_constant(path, name, val)
        add(kind, name, val.rstrip(",;"), line_no, symbol=name, name=name,
            label=_line_comment(lines, line_no))
    if not facts:
        return extract_line_facts(source, path)
    return facts


_SUBSCRIPT_ASSIGN_RE = re.compile(
    r"^\s*(?:[\w.]+)?\[\s*['\"]([\w.\-]+)['\"]\s*\]\s*=\s*(.+?)\s*(?:#\s*(.*))?$"
)


def extract_inline_assignment_facts(source: str, path: str, max_facts: int = 80) -> List[Dict[str, Any]]:
    """抽取 `obj["key"] = value` / `edge["avoidMap"] = 31` 这类字段赋值事实。"""
    out: List[Dict[str, Any]] = []
    for i, raw in enumerate(source.split("\n"), 1):
        if len(out) >= max_facts:
            break
        s = raw.strip()
        m = _SUBSCRIPT_ASSIGN_RE.match(s)
        if not m:
            continue
        key, val, label = m.group(1), m.group(2).strip().rstrip(",;"), (m.group(3) or "").strip()
        if len(val) > 160 or not key:
            continue
        kind = "mapping" if any(k in path.lower() for k in (
            "adapter", "mapper", "convert", "compare", "mapping", "translate")) else _classify_constant(path, key, val, label)
        out.append({
            "kind": kind, "key": key, "name": key, "value": val,
            "label": label[:120], "line": i, "symbol": "", "path": path,
        })
    return out


def extract_line_facts(source: str, path: str) -> List[Dict[str, Any]]:
    """通用行级事实抽取：赋值/冒号映射/JSON/YAML 行。"""
    lines = source.split("\n")
    facts: List[Dict[str, Any]] = []
    for i, line in enumerate(lines, 1):
        if len(facts) >= 260:
            break
        s = line.strip()
        if not s or s.startswith(("//", "#", "/*", "*", "<!--", "import ", "from ")):
            continue
        if len(s) > 400:
            continue
        # JSON / YAML / TS 对象键值： "key": value
        m = re.match(r'^["\']?([\w\u4e00-\u9fff.\-]+)["\']?\s*:\s*(.+?),?\s*(?://\s*(.*))?$', s)
        if m:
            key, val, label = m.group(1), m.group(2).strip(), (m.group(3) or "").strip()
            if len(val) > 160:
                continue
            if val.startswith(("{", "[", "(")):
                continue
            kind = _classify_constant(path, key, val, label)
            if re.fullmatch(r"\d{3,}", val) and any(k in path.lower() for k in ("error", "code", "response")):
                kind = "error_code"
            facts.append({
                "kind": kind, "key": key, "name": key, "value": val.rstrip(",;"),
                "label": label[:160], "line": i, "symbol": "", "path": path,
            })
            continue
        # 赋值：NAME = value
        m = re.match(r'^([A-Za-z_][\w.\-]*)\s*[:=]\s*([\'"]?.+?[\'"]?)\s*,?\s*(?://\s*(.*))?$', s)
        if m:
            key, val, label = m.group(1), m.group(2).strip(), (m.group(3) or "").strip()
            if len(val) > 160 or val.startswith(("{", "[", "(")):
                continue
            kind = _classify_constant(path, key, val, label)
            facts.append({
                "kind": kind, "key": key, "name": key, "value": val.rstrip(",;"),
                "label": label[:160], "line": i, "symbol": "", "path": path,
            })
    return facts


def extract_file_facts(source: str, path: str) -> List[Dict[str, Any]]:
    low = (path or "").lower()
    facts: List[Dict[str, Any]] = []
    if low.endswith(".py"):
        facts = extract_facts_from_python(source, path)
    elif low.endswith((".ts", ".tsx", ".js", ".jsx", ".vue")):
        facts = extract_facts_from_ts(source, path)
    if facts:
        # Python/TS 文件补充对象字段赋值事实（如 adapter 里 edge["avoidMap"] = 31）
        inline = extract_inline_assignment_facts(source, path)
        if inline:
            seen = {(f.get("key"), f.get("value"), f.get("line")) for f in facts}
            for f in inline:
                sig = (f.get("key"), f.get("value"), f.get("line"))
                if sig not in seen:
                    facts.append(f)
                    seen.add(sig)
        return facts
    return extract_line_facts(source, path)


def extract_facts_around_lines(
    source: str,
    path: str,
    line_numbers: Iterable[int],
    *,
    radius: int = 3,
) -> List[Dict[str, Any]]:
    """只对命中行附近抽事实（大型 JSON/文档/未知文件用）。"""
    lines = source.split("\n")
    facts: List[Dict[str, Any]] = []
    seen = set()
    for ln in sorted(set(int(x) for x in line_numbers if x)):
        start = max(1, ln - radius)
        end = min(len(lines), ln + radius)
        for i in range(start, end + 1):
            s = lines[i - 1].strip()
            if not s or s.startswith(("//", "#", "/*", "*")):
                continue
            # 用单行临时抽取
            for f in extract_line_facts(s, path):
                f["line"] = i
                key = (f.get("key"), f.get("value"), i)
                if key not in seen:
                    seen.add(key)
                    facts.append(f)
    return facts


def fact_matches_terms(fact: Dict[str, Any], terms: Iterable[str]) -> bool:
    hay = " ".join(str(fact.get(k, "")) for k in ("key", "name", "symbol", "value", "label")).lower()
    for t in terms or []:
        tl = str(t or "").strip().lower()
        if tl and tl in hay:
            return True
    return False


def filter_facts_by_domain(facts: List[Dict[str, Any]], domain: str) -> List[Dict[str, Any]]:
    d = str(domain or "").strip().lower()
    if not d:
        return facts
    mapping = {
        "enum": {"enum"}, "枚举": {"enum"},
        "error": {"error_code", "error_message"}, "error_code": {"error_code"},
        "errorcode": {"error_code"}, "errcode": {"error_code"}, "错误码": {"error_code"},
        "error_message": {"error_message", "error_code"}, "错误提示": {"error_message", "error_code"},
        "default": {"default"}, "defaults": {"default"}, "默认值": {"default"},
        "config": {"config", "default"}, "配置": {"config", "default"}, "配置项": {"config", "default"},
        "field": {"field", "dto"}, "dto": {"dto", "field"}, "字段": {"field", "dto"},
        "table": {"field", "dto", "mapping"}, "表字段": {"field", "dto"},
        "mapping": {"mapping"}, "映射": {"mapping"}, "适配": {"mapping"},
        "constant": {"constant", "config", "default"}, "常量": {"constant", "config"},
        "api": {"api"}, "route": {"api"}, "接口": {"api"},
        "function": {"function"}, "symbol": {"function"}, "函数": {"function"},
    }
    kinds = mapping.get(d)
    if not kinds:
        return facts
    return [f for f in facts if f.get("kind") in kinds]

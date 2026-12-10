# -*- coding: utf-8 -*-
"""自动发布说明生成脚本回归测试：7 天窗口 / 内部改动过滤 / LLM 输出解析 / 渲染兼容。

运行：仓库根目录 `python -m pytest deploy/tests -q`
不依赖网络：LLM 调用一律 monkeypatch，不发真实请求。
"""
import json
from datetime import datetime, timedelta, timezone

import gen_release_notes as grn
import notify

# 基准时间取「跑测试的那一刻」，不要写死日期：main() 里做窗口过滤用的是真实
# 当前时间，写死会让整套用例在 7 天后集体变红，而且失败现场伪装成「LLM 失败」
# 或「LLM 输出不可用」，排查时完全看不出是时间漂移。
NOW = datetime.now(timezone.utc)


def _iso(delta_days):
    return (NOW - timedelta(days=delta_days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pr(number, title, merged_days_ago=1.0, labels=None):
    return {
        "number": number,
        "title": title,
        "mergedAt": _iso(merged_days_ago),
        "labels": labels or [],
    }


def _write_prs(tmp_path, prs):
    import json
    p = tmp_path / "prs.json"
    p.write_text(json.dumps(prs, ensure_ascii=False), encoding="utf-8")
    return str(p)


# ---------- 7 天窗口 ----------

def test_window_keeps_last_seven_days(tmp_path):
    prs = [
        _pr(1, "feat: 窗口内的功能", 0.5),
        _pr(2, "feat: 刚好 7 天内", 6.9),
        _pr(3, "feat: 超过 7 天", 7.1),
        _pr(4, "feat: 很久以前", 30),
    ]
    got = grn.load_prs(_write_prs(tmp_path, prs), now=NOW)
    assert [p["number"] for p in got] == [1, 2]


def test_window_ignores_missing_or_bad_time(tmp_path):
    prs = [
        {"number": 1, "title": "feat: 缺 mergedAt"},
        {"number": 2, "title": "feat: 时间非法", "mergedAt": "not-a-date"},
        {"number": 3, "title": "feat: 正常", "mergedAt": _iso(1)},
    ]
    got = grn.load_prs(_write_prs(tmp_path, prs), now=NOW)
    assert [p["number"] for p in got] == [3]


def test_load_prs_tolerates_missing_or_broken_file(tmp_path):
    assert grn.load_prs(str(tmp_path / "nope.json"), now=NOW) == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert grn.load_prs(str(bad), now=NOW) == []
    obj = tmp_path / "obj.json"
    obj.write_text('{"number": 1}', encoding="utf-8")
    assert grn.load_prs(str(obj), now=NOW) == []


# ---------- 内部改动过滤 ----------

def test_filters_non_user_facing_prefixes():
    for title in ("chore: 清理脚本", "docs: 补文档", "ci: 调流水线",
                  "refactor: 拆函数", "test: 加用例", "build: 升依赖",
                  "style: 格式化", "revert: 撤销某改动"):
        assert grn.is_user_facing({"title": title}) is False, title


def test_keeps_feat_fix_and_plain_chinese_titles():
    for title in ("feat: 新功能", "fix(ORS-1): 修问题",
                  "feat(scope)!: 破坏性变更", "把首页公告改成置顶"):
        assert grn.is_user_facing({"title": title}) is True, title


def test_filters_skip_labels_regardless_of_shape():
    assert grn.is_user_facing(
        {"title": "feat: x", "labels": [{"name": "skip-release-notes"}]}) is False
    assert grn.is_user_facing({"title": "feat: x", "labels": ["dependencies"]}) is False
    assert grn.is_user_facing({"title": "feat: x", "labels": [{"name": "frontend"}]}) is True


def test_dedupes_same_number_and_title(tmp_path):
    prs = [_pr(1, "feat: 同一条", 1), _pr(1, "feat: 同一条", 1)]
    got = grn.load_prs(_write_prs(tmp_path, prs), now=NOW)
    assert len(got) == 1


def test_load_prs_preserves_context_and_module_hints(tmp_path):
    pr = _pr(1, "feat: 工单协商", 1)
    pr["body"] = "工单详情增加重新协商按钮"
    pr["files"] = ["frontend/src/pages/tasks/TaskDetailPage.tsx"]
    got = grn.load_prs(_write_prs(tmp_path, [pr]), now=NOW)
    assert got[0]["body"] == "工单详情增加重新协商按钮"
    assert got[0]["module_hints"] == ["系统任务"]


def test_enrich_pr_files_uses_safe_argv_and_refreshes_hints(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return grn.subprocess.CompletedProcess(cmd, 0, stdout=(
            '{"body":"工单详情新增按钮","url":"https://example/pr/123",'
            '"files":["frontend/src/pages/tasks/TaskDetailPage.tsx"]}'))

    monkeypatch.setattr(grn.subprocess, "run", fake_run)
    prs = [{"number": 123, "files": [], "module_hints": []}]
    assert grn.enrich_pr_files(prs) == 1
    assert prs[0]["module_hints"] == ["系统任务"]
    cmd, kwargs = calls[0]
    assert cmd[:3] == ["gh", "pr", "view"] and "123" in cmd
    assert kwargs["check"] is False and kwargs["timeout"] == grn.PR_API_TIMEOUT
    assert "shell" not in kwargs


# ---------- LLM 输出解析 ----------

def _entry(module="系统任务", change_type="新增功能", text="新增甲",
           verification="系统任务 → 工单详情"):
    return {"module": module, "type": change_type,
            "text": text, "verification": verification}


def _payload(items):
    return json.dumps({"items": items}, ensure_ascii=False)


def test_parse_llm_json_plain_and_fenced():
    items = [_entry(), _entry(module="后台管理", change_type="BUG 修复",
                              text="修复丙", verification="后台管理 → 数据导入")]
    expected = {
        "系统任务": ["【功能】新增甲｜验证：系统任务 → 工单详情"],
        "后台管理": ["【修复】修复丙｜验证：后台管理 → 数据导入"],
    }
    plain = _payload(items)
    assert grn.parse_llm_json(plain) == expected
    fenced = "好的，结果如下：\n```json\n" + plain + "\n```\n以上。"
    assert grn.parse_llm_json(fenced) == expected


def test_parse_llm_json_rejects_unknown_groups_and_bad_shapes():
    assert grn.parse_llm_json('{"新增功能": ["旧三分类不再接受"]}') == {}
    assert grn.parse_llm_json(_payload([_entry(module="虚构菜单")])) == {}
    assert grn.parse_llm_json(_payload([_entry(change_type="重构")])) == {}
    assert grn.parse_llm_json(_payload([_entry(verification="")])) == {}
    assert grn.parse_llm_json("完全不是 JSON") == {}
    assert grn.parse_llm_json("") == {}
    assert grn.parse_llm_json(None) == {}


def test_parse_llm_json_cleans_dedupes_and_caps_total():
    items = [_entry(text="- 1. 含 `代码` 的条目", verification="系统任务 → 工单详情")]
    items.append(_entry(text="含 代码 的条目", verification="系统任务 → 工单详情"))
    items.extend(_entry(module=grn.RELEASE_MODULES[i % 4], text=f"第{i}条")
                 for i in range(20))
    groups = grn.parse_llm_json(_payload(items))
    flattened = [item for values in groups.values() for item in values]
    assert len(flattened) == grn.MAX_TOTAL_ITEMS
    assert len(set(flattened)) == len(flattened)
    assert groups["系统任务"][0] == "【功能】含 代码 的条目｜验证：系统任务 → 工单详情"


def test_parse_llm_json_caps_each_module():
    groups = grn.parse_llm_json(_payload([_entry(text=f"第{i}条") for i in range(20)]))
    assert len(groups["系统任务"]) == grn.MAX_ITEMS_PER_GROUP


def test_clean_item_truncates_and_flattens():
    assert grn.clean_item("第一行\n第二行") == "第一行 第二行"
    assert len(grn.clean_item("长" * 200)) == grn.MAX_ITEM_CHARS
    assert grn.clean_item(123) == ""


# ---------- 渲染与 notify 解析兼容 ----------

def test_render_markdown_is_parseable_by_notify(tmp_path):
    groups = {
        "系统任务": ["【功能】新增甲｜验证：系统任务 → 工单详情"],
        "后台管理": ["【修复】修复丙｜验证：后台管理 → 数据导入"],
    }
    md = grn.render_markdown(groups)
    p = tmp_path / "RELEASE_NOTES.md"
    p.write_text(md, encoding="utf-8")
    assert notify.parse_release_notes(str(p)) == list(groups.items())


def test_render_markdown_skips_empty_groups(tmp_path):
    groups = {"后台管理": ["【修复】修复丙｜验证：后台管理 → 数据导入"]}
    md = grn.render_markdown(groups)
    p = tmp_path / "RELEASE_NOTES.md"
    p.write_text(md, encoding="utf-8")
    assert notify.parse_release_notes(str(p)) == list(groups.items())


# ---------- 退出码与写盘 ----------

def test_main_skips_without_api_key(tmp_path, monkeypatch):
    monkeypatch.delenv("RELEASE_LLM_API_KEY", raising=False)
    out = tmp_path / "out.md"
    prs = _write_prs(tmp_path, [_pr(1, "feat: x", 1)])
    assert grn.main(["--prs", prs, "--out", str(out)]) == 2
    assert not out.exists()


def test_main_skips_when_no_pr_in_window(tmp_path, monkeypatch):
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    out = tmp_path / "out.md"
    prs = _write_prs(tmp_path, [_pr(1, "feat: 太老了", 30)])
    assert grn.main(["--prs", prs, "--out", str(out)]) == 2
    assert not out.exists()


def test_main_returns_1_when_llm_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    monkeypatch.setattr(grn, "call_llm", lambda *a, **kw: "")
    out = tmp_path / "out.md"
    prs = _write_prs(tmp_path, [_pr(1, "feat: x", 1)])
    assert grn.main(["--prs", prs, "--out", str(out)]) == 1
    assert not out.exists()


def test_main_returns_2_when_llm_output_unusable(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    unusable = '{"重构": ["不算数"]}'
    monkeypatch.setattr(grn, "call_llm", lambda *a, **kw: unusable)
    out = tmp_path / "out.md"
    prs = _write_prs(tmp_path, [_pr(1, "feat: x", 1)])
    assert grn.main(["--prs", prs, "--out", str(out)]) == 2
    assert not out.exists()
    # 0 条时必须把原始响应片段打进日志：是格式漂移还是字段缺失，只看
    # 「未产出有效条目」一句永远在猜（同 #392「响应格式异常」教训）。
    logged = capsys.readouterr().out
    assert "响应片段" in logged and unusable in logged


def test_main_writes_file_on_success(tmp_path, monkeypatch):
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    monkeypatch.setattr(grn, "call_llm", lambda *a, **kw: _payload([
        _entry(),
        _entry(module="后台管理", change_type="BUG 修复",
               text="修复丙", verification="后台管理 → 数据导入"),
    ]))
    out = tmp_path / "out.md"
    prs = _write_prs(tmp_path, [_pr(1, "feat: 甲", 1), _pr(2, "fix: 丙", 2)])
    assert grn.main(["--prs", prs, "--out", str(out)]) == 0
    groups = notify.parse_release_notes(str(out))
    assert groups == [
        ("系统任务", ["【功能】新增甲｜验证：系统任务 → 工单详情"]),
        ("后台管理", ["【修复】修复丙｜验证：后台管理 → 数据导入"]),
    ]
    assert "自动生成" in out.read_text(encoding="utf-8")


# ---------- 地址与 SSRF 校验 ----------

def test_chat_endpoint_appends_v1_once():
    assert grn.chat_endpoint("https://api.deepseek.com") == \
        "https://api.deepseek.com/v1/chat/completions"
    assert grn.chat_endpoint("https://yitongapi.com/v1/") == \
        "https://yitongapi.com/v1/chat/completions"
    assert grn.chat_endpoint("") == "https://api.deepseek.com/v1/chat/completions"


def test_validate_endpoint_rejects_internal_and_plain_http():
    grn.validate_endpoint("https://api.deepseek.com/v1/chat/completions")   # 公网 https 放行
    for bad in ("http://api.deepseek.com/v1/chat/completions",
                "https://127.0.0.1/v1/chat/completions",
                "https://10.0.0.8/v1/chat/completions",
                "https://192.168.1.2/v1/chat/completions",
                "file:///etc/passwd"):
        try:
            grn.validate_endpoint(bad)
        except ValueError:
            continue
        raise AssertionError(f"应拒绝：{bad}")


# ---------- LLM 调用与输出预算 ----------

class _FakeResp:
    def __init__(self, payload, content_type="application/json"):
        self._raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.headers = {"Content-Type": content_type}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_call_llm_flags_empty_content_instead_of_silent_fallback(monkeypatch, capsys):
    """推理模型预算耗尽时 finish_reason=length 且 content 为空。

    这种「HTTP 200 但没有正文」的失败必须留痕，否则线上表现只是悄悄回退人工版，
    排查时看不出任何线索。
    """
    sent = []

    def fake_urlopen(req, timeout=None):
        sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeResp({"choices": [{"message": {"content": ""},
                                       "finish_reason": "length"}]})

    monkeypatch.setattr(grn.urllib.request, "urlopen", fake_urlopen)
    assert grn.call_llm("p", api_key="k", base_url="https://api.deepseek.com") == ""
    out = capsys.readouterr().out
    assert "content 为空" in out and "length" in out
    # 预算要盖得住推理模型的 reasoning_tokens（曾因 1500 全部被 reasoning 吃掉而永远拿不到正文）
    assert sent[0]["max_tokens"] == grn.MAX_TOKENS >= 8000
    # 既然判定是预算不够，就不能拿同样的预算原样重发一遍
    assert sent[-1]["max_tokens"] > sent[0]["max_tokens"]


def test_call_llm_grows_budget_and_recovers(monkeypatch, capsys):
    """预算被 reasoning 吃光后放大 max_tokens 重试，第二次拿到正文就该成功。"""
    budgets = []

    def fake_urlopen(req, timeout=None):
        budgets.append(json.loads(req.data.decode("utf-8"))["max_tokens"])
        if len(budgets) == 1:
            return _FakeResp({"choices": [{"message": {"content": "",
                                                       "reasoning_content": "想很久"},
                                           "finish_reason": "length"}]})
        return _FakeResp({"choices": [{"message": {"content": '{"新增功能": ["甲"]}'},
                                       "finish_reason": "stop"}]})

    monkeypatch.setattr(grn.urllib.request, "urlopen", fake_urlopen)
    assert grn.call_llm("p", api_key="k", base_url="https://api.deepseek.com") == \
        '{"新增功能": ["甲"]}'
    assert budgets == [grn.MAX_TOKENS, min(grn.MAX_TOKENS * 4, grn.MAX_TOKENS_CAP)]
    assert "放大 max_tokens" in capsys.readouterr().out


def test_call_llm_logs_snippet_for_non_json_response(monkeypatch, capsys):
    """只报「响应格式异常」等于没有线索：必须打出 Content-Type 与响应体片段。"""
    def fake_urlopen(req, timeout=None):
        return _FakeResp(b"<html><body>blocked by proxy</body></html>",
                         content_type="text/html")

    monkeypatch.setattr(grn.urllib.request, "urlopen", fake_urlopen)
    assert grn.call_llm("p", api_key="topsecret-key",
                        base_url="https://api.deepseek.com") == ""
    out = capsys.readouterr().out
    assert "响应不是 JSON" in out and "text/html" in out and "blocked by proxy" in out
    # 日志片段不得泄露密钥
    assert "topsecret-key" not in out


def test_default_model_is_not_reasoning():
    """默认模型必须能直接出正文。

    推理模型会把输出预算先花在 reasoning_tokens 上：实测 72 条 PR 时
    max_tokens=4000 仍拿不到 content，整批静默回退人工版。
    """
    assert grn.DEFAULT_MODEL == "deepseek-chat"


def test_call_llm_returns_content_on_success(monkeypatch):
    def fake_urlopen(req, timeout=None):
        return _FakeResp({"choices": [{"message": {"content": '{"新增功能": ["甲"]}'},
                                       "finish_reason": "stop"}]})

    monkeypatch.setattr(grn.urllib.request, "urlopen", fake_urlopen)
    assert grn.call_llm("p", api_key="k", base_url="https://api.deepseek.com") == \
        '{"新增功能": ["甲"]}'


def test_prompt_includes_context_and_capacity_limits():
    """提示词必须携带归属证据，并明确全篇与单模块容量。"""
    prompt = grn.build_prompt([{
        "number": 1, "title": "feat: x", "body": "工单详情新增按钮",
        "files": ["frontend/src/pages/tasks/TaskDetailPage.tsx"],
        "module_hints": ["系统任务"],
    }])
    assert f"全篇最多 {grn.MAX_TOTAL_ITEMS} 条" in prompt
    assert f"每模块最多 {grn.MAX_ITEMS_PER_GROUP} 条" in prompt
    assert "工单详情新增按钮" in prompt
    assert "frontend/src/pages/tasks/TaskDetailPage.tsx" in prompt
    assert "verification 必填" in prompt


# ---------- 视觉边界哨兵 ----------

def test_worst_case_notes_still_render_as_image():
    """12 条长描述 + 长验证入口 + 4 个模块仍须落在图片 2MB / 高度限制内。"""
    pytest = __import__("pytest")
    pytest.importorskip("PIL")
    import notify_image

    item = ("这是一个非常长的功能描述文字用来测试最坏情况下的换行与图片体积，"
            "再补一些字凑满四十个字符上限") * 2
    item = item[:grn.MAX_ITEM_CHARS - 1]
    verification = "后台管理 → 更多功能 → 数据资源 → 数据导入 → 二维码导入 → 扫描二维码"
    per_group = grn.MAX_TOTAL_ITEMS // len(grn.RELEASE_MODULES)
    groups = {name: [f"【功能】{item}{i}{grn.VERIFY_SEPARATOR}{verification}"
                     for i in range(per_group)]
              for name in grn.RELEASE_MODULES}
    ctx = {
        "ok": True, "title": "部署成功", "env_name": "prod", "env_label": "生产",
        "components": "all", "git_ref": "dev", "sha": "abcdef12",
        "actor": "tester", "event": "手动触发", "elapsed": "2 分 10 秒",
        "release_date": "2026-10-21",
        "release_notes": [(k, v) for k, v in groups.items()],
        "layout": "release",
        "run_url": "https://github.com/example/actions/runs/1",
    }
    png = notify_image.render_png(ctx)
    assert png[:4] == b"\x89PNG"
    assert len(png) <= 2 * 1024 * 1024


def test_key_problem_accepts_clean_key():
    """正常 Key 不该被拦。"""
    assert grn._key_problem("sk-0123456789abcdef") == ""
    assert "空" in grn._key_problem("")


def test_call_llm_rejects_non_ascii_key_before_sending(monkeypatch, capsys):
    """Key 混进全角空格时必须当场说清楚，不能让它退化成一个编码报错。

    线上真事：Secret 值开头带了两个非 ASCII 字符，Authorization 头编不出来，
    报 `'latin-1' codec can't encode characters in position 7-8`，又因为是
    ValueError 子类被归到「响应格式异常」，连查两轮才定位到 Secret 本身。
    """
    def boom(*args, **kwargs):
        raise AssertionError("Key 不可用时不该发请求")

    monkeypatch.setattr(grn.urllib.request, "urlopen", boom)
    assert grn.call_llm("p", api_key="\u3000\u3000sk-abc",
                        base_url="https://api.deepseek.com") == ""
    out = capsys.readouterr().out
    assert "非 ASCII" in out and "RELEASE_LLM_API_KEY" in out
    # 日志只报字符位置，不回显 Key 内容
    assert "sk-abc" not in out


def test_call_llm_rejects_key_with_padding(monkeypatch, capsys):
    """首尾带空格同样会让服务端判成无效 Key，提前报出来比等 401 省事。"""
    def boom(*args, **kwargs):
        raise AssertionError("Key 不可用时不该发请求")

    monkeypatch.setattr(grn.urllib.request, "urlopen", boom)
    assert grn.call_llm("p", api_key=" sk-abc\n",
                        base_url="https://api.deepseek.com") == ""
    assert "空白" in capsys.readouterr().out


# ---------- 「上次发布以来」窗口 ----------

def test_window_since_overrides_days(tmp_path):
    """给了 since 就只收该时间之后的 PR，不再按 7 天算。

    生产发布间隔常常超过一周（也常常只有几天），固定天数要么漏改动、要么把上次
    已经发过的内容重复列一遍。
    """
    prs = [
        _pr(1, "feat: 上次发布之后", 1),
        _pr(2, "feat: 上次发布之前但不满 7 天", 5),
        _pr(3, "feat: 很久以前", 40),
    ]
    got = grn.load_prs(_write_prs(tmp_path, prs), now=NOW,
                       since=NOW - timedelta(days=3))
    assert [p["number"] for p in got] == [1]


def test_main_passes_since_to_window(tmp_path, monkeypatch):
    """--since 要真正影响送进 LLM 的候选集，而不只是改日志。"""
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    captured = {}

    def fake(prompt, **kwargs):
        captured["prompt"] = prompt
        return _payload([_entry(text="只有新功能")])

    monkeypatch.setattr(grn, "call_llm", fake)
    prs = _write_prs(tmp_path, [
        _pr(1, "feat: 上次发布后的功能", 1),
        _pr(2, "feat: 上次发布前的功能", 4),
    ])
    out = tmp_path / "out.md"
    since = (NOW - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert grn.main(["--prs", prs, "--out", str(out), "--since", since]) == 0
    assert "只有新功能" in out.read_text(encoding="utf-8")
    assert "上次发布后的功能" in captured["prompt"]
    assert "上次发布前的功能" not in captured["prompt"]


def test_main_falls_back_to_days_when_since_invalid(tmp_path, monkeypatch, capsys):
    """--since 传了垃圾值不能把发行说明搞没，退回 7 天并留一行日志。"""
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    monkeypatch.setattr(grn, "call_llm", lambda *a, **kw: _payload([_entry(text="x")]))
    prs = _write_prs(tmp_path, [_pr(1, "feat: 一周内", 5)])
    out = tmp_path / "out.md"
    assert grn.main(["--prs", prs, "--out", str(out), "--since", "昨天"]) == 0
    assert out.exists()
    assert "--since 无法解析" in capsys.readouterr().out


def test_window_until_drops_prs_not_in_deploy_branch(tmp_path):
    """until 之后合并的 PR 不在本次部署的代码里，不能列进发行说明。

    生产部署的是 dev，数据源是 test：test 上刚合、还没走 test→dev 的 PR 一旦被
    统计，卡片就会播报根本没上线的功能。
    """
    prs = [
        _pr(1, "feat: 已进 dev", 6),
        _pr(2, "feat: 还在 test 上", 1),
    ]
    since = NOW - timedelta(days=7)
    until = NOW - timedelta(days=3)          # dev 最后一次变更
    got = grn.load_prs(_write_prs(tmp_path, prs), now=NOW, since=since, until=until)
    assert [p["number"] for p in got] == [1]


def test_main_passes_until_to_window(tmp_path, monkeypatch, capsys):
    """--until 要真正截断候选集，并在日志/Markdown 里写清区间。"""
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    captured = {}

    def fake(prompt, **kwargs):
        captured["prompt"] = prompt
        return _payload([_entry(text="已上线")])

    monkeypatch.setattr(grn, "call_llm", fake)
    prs = _write_prs(tmp_path, [
        _pr(1, "feat: 已进 dev", 6),
        _pr(2, "feat: 还在 test 上", 1),
    ])
    out = tmp_path / "out.md"
    since = (NOW - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    until = (NOW - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert grn.main(["--prs", prs, "--out", str(out),
                     "--since", since, "--until", until]) == 0
    assert "还在 test 上" not in captured["prompt"]
    assert "已进 dev" in captured["prompt"]
    assert "期间" in out.read_text(encoding="utf-8")


def test_main_warns_when_window_is_empty(tmp_path, monkeypatch, capsys):
    """dev 自上次发布后没新合并时窗口为空，要明说，别让人以为脚本坏了。"""
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    monkeypatch.setattr(grn, "call_llm", lambda *a, **kw: _payload([_entry(text="x")]))
    prs = _write_prs(tmp_path, [_pr(1, "feat: 旧功能", 30)])
    out = tmp_path / "out.md"
    since = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    until = (NOW - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert grn.main(["--prs", prs, "--out", str(out),
                     "--since", since, "--until", until]) == 2
    assert "窗口为空" in capsys.readouterr().out


# ---------- 拓扑窗口（ancestor shas） ----------

def _sha(n):
    return f"{n:040x}"


def _pr_m(number, title, oid, merged_days_ago=1.0):
    pr = _pr(number, title, merged_days_ago)
    pr["mergeCommit"] = {"oid": oid}
    return pr


def test_ancestor_window_uses_merge_commit_not_time(tmp_path):
    """拓扑判据优先于时间戳：merge commit 在集合内就保留，哪怕时间被卡在边界外。

    线上实证（run 48207702923）：GitHub 标记 PR merged 比创建 merge commit 晚
    1~2 秒，「合并后马上部署」时最后一条 PR 被 until=HEAD committer date 的闭
    区间上界排除，窗口算出 0 条直接退回兜底内容。
    """
    inside, outside = _sha(0xA1), _sha(0xB2)
    prs = [
        _pr_m(1, "feat: 拓扑内但时间在边界外", inside, 1),
        _pr_m(2, "fix: 拓扑外", outside, 1),
    ]
    got = grn.load_prs(_write_prs(tmp_path, prs), now=NOW,
                       until=NOW - timedelta(seconds=2), ancestors={inside})
    assert [p["number"] for p in got] == [1]


def test_ancestor_window_beats_time_window_bounds(tmp_path):
    """时间窗口参数在拓扑模式下完全不参与判断：时间窗外的照样留，窗内的照样丢。"""
    inside, outside = _sha(0xC3), _sha(0xD4)
    prs = [
        _pr_m(1, "feat: 很久以前但拓扑内", inside, 30),
        _pr_m(2, "feat: 刚合并但拓扑外", outside, 0.1),
    ]
    got = grn.load_prs(_write_prs(tmp_path, prs), now=NOW, ancestors={inside})
    assert [p["number"] for p in got] == [1]


def test_ancestor_empty_set_is_empty_window(tmp_path, capsys):
    """空集合 = 上次部署点之后没有新提交，窗口就是空的，绝不能退回 7 天——
    那会把上次已经发布过的内容重复播报。"""
    prs = [_pr_m(1, "feat: 上次已发布", _sha(0xE5), 1)]
    got = grn.load_prs(_write_prs(tmp_path, prs), now=NOW, ancestors=set())
    assert got == []
    assert "缺 mergeCommit" not in capsys.readouterr().out


def test_ancestor_missing_mergecommit_excluded_with_log(tmp_path, capsys):
    """缺 mergeCommit 字段的条目在拓扑模式下只能排除，并留一行计数日志。"""
    prs = [
        _pr_m(1, "feat: 正常", _sha(0xF6), 1),
        {"number": 2, "title": "feat: 缺 mergeCommit", "mergedAt": _iso(1)},
        {"number": 3, "title": "feat: mergeCommit 为 null",
         "mergedAt": _iso(1), "mergeCommit": None},
    ]
    got = grn.load_prs(_write_prs(tmp_path, prs), now=NOW, ancestors={_sha(0xF6)})
    assert [p["number"] for p in got] == [1]
    assert "2 条 PR 缺 mergeCommit" in capsys.readouterr().out


def test_load_ancestor_shas_states(tmp_path):
    """三种状态：路径空 → None；文件不存在 → None（退回时间窗口）；正常 → 小写集合。"""
    assert grn.load_ancestor_shas("") is None
    assert grn.load_ancestor_shas(str(tmp_path / "nope.txt")) is None
    p = tmp_path / "ancestor_shas.txt"
    p.write_text(f"{_sha(1).upper()}\n\n  {_sha(2)}  \n", encoding="utf-8")
    assert grn.load_ancestor_shas(str(p)) == {_sha(1), _sha(2)}


def test_main_prefers_ancestor_window_over_time(tmp_path, monkeypatch, capsys):
    """--ancestor-shas 文件可用时按拓扑过滤：1 秒边界上的 PR 不再被丢掉。"""
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    captured = {}

    def fake(prompt, **kwargs):
        captured["prompt"] = prompt
        return _payload([_entry(text="刚上线")])

    monkeypatch.setattr(grn, "call_llm", fake)
    # mergedAt 比 until 晚 2 秒，复现「合并后马上部署」被闭区间上界排除的事故
    until = (NOW - timedelta(seconds=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    merged_at = (NOW - timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    pr = _pr_m(663, "feat(ORS-1332): 合并后马上部署的功能", _sha(0x663), 1)
    pr["mergedAt"] = merged_at
    prs = _write_prs(tmp_path, [pr])
    sha_file = tmp_path / "ancestor_shas.txt"
    sha_file.write_text(_sha(0x663), encoding="utf-8")
    out = tmp_path / "out.md"
    assert grn.main(["--prs", prs, "--out", str(out), "--until", until,
                     "--ancestor-shas", str(sha_file)]) == 0
    assert "刚上线" in out.read_text(encoding="utf-8")
    assert "拓扑窗口" in capsys.readouterr().out


def test_main_falls_back_to_time_when_ancestor_unreadable(
        tmp_path, monkeypatch, capsys):
    """拓扑窗口文件读不到（冷启动/旧 plan）时退回时间窗口，行为不劣化。"""
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    captured = {}

    def fake(prompt, **kwargs):
        captured["prompt"] = prompt
        return _payload([_entry()])

    monkeypatch.setattr(grn, "call_llm", fake)
    prs = _write_prs(tmp_path, [
        _pr(1, "feat: 时间窗内", 1),
        _pr(2, "feat: 时间窗外", 30),
    ])
    out = tmp_path / "out.md"
    since = (NOW - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert grn.main(["--prs", prs, "--out", str(out), "--since", since,
                     "--ancestor-shas", str(tmp_path / "nope.txt")]) == 0
    assert "退回时间窗口" in capsys.readouterr().out
    assert "时间窗内" in captured["prompt"]
    assert "时间窗外" not in captured["prompt"]


def test_main_ancestor_empty_window_returns_2(tmp_path, monkeypatch):
    """空拓扑窗口 = 部署分支没新提交：0 条走既有回退路径，不写文件。"""
    monkeypatch.setenv("RELEASE_LLM_API_KEY", "k")
    monkeypatch.setattr(grn, "call_llm", lambda *a, **kw: _payload([_entry()]))
    prs = _write_prs(tmp_path, [_pr_m(1, "feat: 上次已发布", _sha(0x77), 1)])
    sha_file = tmp_path / "ancestor_shas.txt"
    sha_file.write_text("", encoding="utf-8")
    out = tmp_path / "out.md"
    assert grn.main(["--prs", prs, "--out", str(out),
                     "--ancestor-shas", str(sha_file)]) == 2
    assert not out.exists()


# ---------- workflow 哨兵：拓扑窗口不得被 shallow fetch 截断 ----------

def test_workflow_no_shallow_fetch_before_release_window():
    """哨兵：deploy-split.yml 代码行里不得再出现 `git fetch --depth`。

    run 48499332789 实证：plan 的 Validate 步骤为取 commit_msg 执行的
    `git fetch --depth 1` 在 checkout fetch-depth: 0 之后运行，会把
    origin/<分支> 的视图重新截成 1 层（写 .git/shallow），后续
    `Resolve release window` 的 rev-list 只能看见顶端 1 个提交、退出码 0
    （不触发失败告警），18 个提交的窗口静默缩水成 1 个，发行说明漏掉
    全部积压 PR。注释里可以保留旧写法说明历史，代码行里绝不允许。
    """
    from pathlib import Path
    workflow = (Path(__file__).resolve().parents[2]
                / ".github/workflows/deploy-split.yml")
    text = workflow.read_text(encoding="utf-8")
    code = "\n".join(ln for ln in text.splitlines()
                     if not ln.strip().startswith("#"))
    assert "--depth" not in code
    # 防御自检必须存在，且在 rev-list 之前：发现 shallow 残留先补全历史
    assert "git fetch --unshallow" in code
    assert code.index("git fetch --unshallow") < code.index("git rev-list")

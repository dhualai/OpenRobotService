"""ORS-1250 语言指令 + 中文提问覆盖浏览器语言（1210 生产实锤：中文问题被答成英/西/日）。"""

from ai.agents.AiDiagnosisPlatform.pipeline import (
    _language_directive,
    _query_is_chinese,
)


def test_chinese_query_overrides_non_chinese_browser_language():
    directive = _language_directive("en", "如何配置定时充电策略？")
    assert "中文" in directive
    assert "English" not in directive


def test_english_query_keeps_browser_language():
    directive = _language_directive("en", "How to configure scheduled charging?")
    assert "English" in directive


def test_zh_or_empty_language_keeps_default_behavior():
    assert _language_directive("") == ""
    assert _language_directive("zh-CN", "如何配置") == ""


def test_query_is_chinese_detection():
    assert _query_is_chinese("如何配置定时充电策略")
    assert _query_is_chinese("USP 2.10.3 怎么升级")
    assert not _query_is_chinese("How to configure charging")
    assert not _query_is_chinese("XNA")

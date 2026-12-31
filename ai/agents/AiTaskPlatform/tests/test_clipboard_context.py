"""讨论区 #clipboard(N行) / 普通 .txt 附件：Agent 要能读到 txt 原文。

前端超长粘贴会把正文替换为 #clipboard(N行)，原文存 clipboard(N行).txt 附件；
txt 内容可能是日志、文档或普通文本，attachment_parse 应按文本读取原文，
而不是只抽 ERROR 行。
"""

import asyncio

from ai.agents.AiTaskPlatform.attachments import parser as P
from ai.agents.AiTaskPlatform.capabilities.tools.attachment_parse import (
    AttachmentParseCapability,
)
from ai.agents.AiTaskPlatform.contexts import comments


def _txt_file(tmp_path, name="clipboard(3行).txt", content="第一行\n第二行\n第三行"):
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return {"filename": name, "path": str(p)}


def test_parser_reads_txt_as_plain_text(tmp_path):
    att = _txt_file(tmp_path, content="配置说明\n这一行不是报错\n结束")
    analysis = asyncio.run(P.parse_attachments([att]))
    assert "配置说明" in analysis.log_summary
    assert "这一行不是报错" in analysis.log_summary


def test_parser_keeps_log_like_txt_content(tmp_path):
    """粘贴内容本身是日志时，普通行也不能被 `_extract_log_errors` 丢光。"""
    att = _txt_file(
        tmp_path,
        name="clipboard(3行).txt",
        content="2026-12-20 10:00:00 INFO start\n2026-12-20 10:00:01 ERROR boom\n2026-12-20 10:00:02 INFO end",
    )
    analysis = asyncio.run(P.parse_attachments([att]))
    assert "INFO start" in analysis.log_summary
    assert "INFO end" in analysis.log_summary
    assert "ERROR boom" in analysis.log_summary


def test_attachment_parse_returns_txt_beyond_500_chars(tmp_path):
    body = "开头\n" + ("中间内容" * 200) + "\n结尾标记"
    att = _txt_file(tmp_path, content=body)
    res = asyncio.run(AttachmentParseCapability().run(attachments=[att]))
    assert "开头" in res.text
    assert "结尾标记" in res.text


def _image_att():
    return {"filename": "shot.png", "path": "helpdesk-comment/tmp/shot.png", "desc": "报错弹窗：连接超时"}


def test_image_only_comment_rendered_with_attachment_summary():
    rows = [{"author": "张三", "content": "", "attachments": [_image_att()]}]
    rendered = comments.render_comment_lines(rows)
    assert len(rendered) == 1
    assert "附图片 1 张" in rendered[0]
    assert "shot.png" in rendered[0]
    assert "报错弹窗：连接超时" in rendered[0]


def test_quoted_image_only_comment_uses_context_window(monkeypatch):
    # 纯图片引用没有正文，取上下文前会先回查被引用的评论。
    monkeypatch.setattr(comments, "load_quoted_comment", lambda cid: {"id": cid, "content": ""})
    monkeypatch.setattr(
        comments,
        "load_comment_context",
        lambda cid, k=5: [
            {
                "id": 4,
                "author": "张三",
                "content": "",
                "attachments": [_image_att()],
            }
        ],
    )
    block = comments.format_quoted_comment_block(
        {"reply_to": 4, "quoted_comment": {"id": 4, "author": "张三", "content": ""}},
        k=1,
    )
    assert "▶ [张三]" in block
    assert "shot.png" in block
    assert "报错弹窗：连接超时" in block


def test_quoted_image_only_comment_fallback_path(monkeypatch):
    monkeypatch.setattr(comments, "load_comment_context", lambda cid, k=5: [])
    monkeypatch.setattr(
        comments,
        "load_quoted_comment",
        lambda cid: {
            "id": 4,
            "author": "张三",
            "content": "",
            "attachments": [_image_att()],
        },
    )
    block = comments.format_quoted_comment_block({"reply_to": 4}, k=1)
    assert "[张三]" in block
    assert "shot.png" in block

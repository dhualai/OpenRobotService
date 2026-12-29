"""知识库图片在任务 Agent 回复里的 URL 改写与兜底。"""

from ai.agents.AiTaskPlatform.handlers.discuss_flow import _fix_reply_kb_images
from ai.core.kb_retrieval import format_docs, rewrite_kb_images
from ai.core.retrieval import RetrievalResult


def _result():
    return RetrievalResult(
        id="c1",
        score=1.0,
        title="库位采集",
        content="按图填写：\n\n![descript](./media/image147.png)",
        domain="team",
        sub_domain="usp/manual",
        source_file="usp/manual/manual.md",
    )


def test_format_docs_rewrites_kb_images_to_full_url():
    docs = format_docs([_result()])
    text = "\n".join(docs)
    assert "/api/ai/media/kb/team/usp/manual/media/image147.png" in text
    assert "./media/image147.png" not in text


def test_rewrite_kb_images_keeps_external_urls():
    r = _result()
    content = "![x](https://example.com/a.png) ![y](./media/b.png)"
    out = rewrite_kb_images(content, r)
    assert "https://example.com/a.png" in out
    assert "/api/ai/media/kb/team/usp/manual/media/b.png" in out


def test_reply_relative_markdown_image_resolved_to_full_url():
    kb = "---\n📖 手册：\n![descript](/api/ai/media/kb/team/usp/manual/media/image147.png)\n---"
    reply = "按图操作：\n![descript](./media/image147.png)"
    out = _fix_reply_kb_images(reply, kb)
    assert "![descript](/api/ai/media/kb/team/usp/manual/media/image147.png)" in out


def test_reply_bare_media_path_becomes_image():
    kb = "![descript](/api/ai/media/kb/team/usp/manual/media/image31.png)"
    reply = "库位采集标准图见 media/image31.png"
    out = _fix_reply_kb_images(reply, kb)
    assert "![image31.png](/api/ai/media/kb/team/usp/manual/media/image31.png)" in out
    assert "media/image31.png " not in out


def test_reply_url_missing_media_segment_is_repaired():
    kb = "![descript](/api/ai/media/kb/team/usp/manual/media/image147.png)"
    reply = "![descript](/api/ai/media/kb/team/usp/manual/image147.png)"
    out = _fix_reply_kb_images(reply, kb)
    assert "/api/ai/media/kb/team/usp/manual/media/image147.png" in out


def test_reply_unknown_media_path_left_untouched():
    kb = "![descript](/api/ai/media/kb/team/usp/manual/media/image31.png)"
    reply = "另见 media/not_in_kb.png"
    out = _fix_reply_kb_images(reply, kb)
    assert out == reply


def test_reply_absolute_domain_kb_image_url_normalized():
    kb = "![descript](/api/ai/media/kb/team/usp/manual/media/image147.png)"
    reply = "![descript](https://example.invalid/api/ai/media/kb/team/usp/manual/media/image147.png)"
    out = _fix_reply_kb_images(reply, kb)
    assert "![descript](/api/ai/media/kb/team/usp/manual/media/image147.png)" in out
    assert "example.invalid" not in out


def test_reply_bare_kb_url_missing_media_segment_repaired():
    kb = "![descript](/api/ai/media/kb/team/usp/manual/media/image148.png)"
    reply = "见 https://example.invalid/api/ai/media/kb/team/usp/manual/image148.png"
    out = _fix_reply_kb_images(reply, kb)
    assert "/api/ai/media/kb/team/usp/manual/media/image148.png" in out
    assert "/manual/image148.png" not in out


def test_rewrite_kb_images_root_level_markdown():
    r = RetrievalResult(
        id="c2",
        score=1.0,
        title="根目录文档",
        content="![](./media/image1.png)",
        domain="industry",
        sub_domain="gb",
        source_file="guide.md",
    )
    out = rewrite_kb_images(r.content, r)
    assert "/api/ai/media/kb/industry/media/image1.png" in out

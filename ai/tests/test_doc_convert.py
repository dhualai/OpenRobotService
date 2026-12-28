"""知识补充「上传文档」转换（P1）：ai/core/doc_convert.py。

覆盖：编码兜底、标题降级、格式/大小/空文件边界、原件留底、docx 图片改写。
docx/pdf 用例依赖 pandoc / pdfplumber，缺依赖时跳过（服务器上都有）。
"""
import io
import shutil

import pytest

from ai.core import doc_convert as dc


def _fake_upload(monkeypatch, calls):
    def _up(data, object_path, content_type):
        calls.append((object_path, content_type, data))
        return object_path

    monkeypatch.setattr(dc, "_upload_bytes", _up)


def test_txt_utf8_and_original_kept(monkeypatch):
    calls = []
    _fake_upload(monkeypatch, calls)
    out = dc.convert_document("说明.txt", "# 一级标题\n\n正文".encode("utf-8"))
    assert out["markdown"].startswith("## 一级标题")
    assert out["images"] == 0
    assert out["object_path"].startswith("helpdesk-comment/kb-supplement-doc/")
    assert "/original/说明.txt" in out["object_path"]
    assert len(calls) == 1


def test_txt_gb18030_decoded():
    text = "调度系统常见问题"
    out = dc.convert_document("a.txt", text.encode("gb18030"))
    assert out["markdown"] == text


def test_md_heading_levels_clamped():
    md = "# A\n\n## B\n\n### C\n\n#### D\n\n##### E"
    out = dc.convert_document("a.md", md.encode("utf-8"))
    lines = out["markdown"].splitlines()
    assert lines[0] == "## A"
    assert lines[2] == "### B"
    assert lines[4] == "### C"
    assert lines[6] == "### D"
    assert lines[8] == "### E"


def test_unsupported_suffix():
    with pytest.raises(dc.DocConvertError):
        dc.convert_document("a.xlsx", b"123")


def test_empty_file():
    with pytest.raises(dc.DocConvertError):
        dc.convert_document("a.txt", b"")


def test_oversize_rejected(monkeypatch):
    monkeypatch.setattr(dc, "MAX_DOC_BYTES", 4)
    with pytest.raises(dc.DocConvertError):
        dc.convert_document("a.txt", b"12345")


def test_long_doc_truncated(monkeypatch):
    monkeypatch.setattr(dc, "MAX_MD_CHARS", 10)
    monkeypatch.setattr(dc, "_upload_bytes", lambda *a, **k: "x")
    out = dc.convert_document("a.md", ("字" * 50).encode("utf-8"))
    assert out["truncated"] is True
    assert len(out["markdown"]) < 50


def test_original_upload_failure_keeps_markdown(monkeypatch):
    monkeypatch.setattr(dc, "_upload_bytes", lambda *a, **k: (_ for _ in ()).throw(
        dc.DocConvertError("文件上传失败")))
    out = dc.convert_document("a.txt", "你好".encode("utf-8"))
    assert out["markdown"] == "你好"
    assert out["object_path"] == ""


def test_rewrite_images_uploads_and_links(tmp_path, monkeypatch):
    calls = []
    _fake_upload(monkeypatch, calls)
    # pandoc --extract-media=<root>/media 会写成 <root>/media/media/image1.png
    img = tmp_path / "media" / "media" / "image1.png"
    img.parent.mkdir(parents=True)
    img.write_bytes(b"\x89PNG fake")
    md = "前言\n\n![图](media/media/image1.png)\n\n结尾"
    out, count = dc._rewrite_images(md, tmp_path, "doc1234")
    assert count == 1
    assert "/api/tasks/attachments/download?path=helpdesk-comment/kb-supplement-doc/doc1234/media/image1.png" in out
    assert "media/media/image1.png" not in out
    assert len(calls) == 1


def test_rewrite_images_keeps_external_urls():
    md = "![x](https://example.com/a.png)"
    out, count = dc._rewrite_images(md, None, "d")
    assert out == md and count == 0


pytestmark_pandoc = pytest.mark.skipif(
    not shutil.which("pandoc"), reason="本机没有 pandoc（服务器有）")


@pytestmark_pandoc
def test_docx_conversion(monkeypatch):
    docx = pytest.importorskip("docx")  # python-docx
    calls = []
    _fake_upload(monkeypatch, calls)
    buf = io.BytesIO()
    doc = docx.Document()
    doc.add_heading("文档标题", level=1)
    doc.add_paragraph("这是正文")
    doc.save(buf)
    out = dc.convert_document("手册.docx", buf.getvalue())
    assert "## 文档标题" in out["markdown"]
    assert "这是正文" in out["markdown"]
    assert out["object_path"].endswith("/original/手册.docx")


def test_pdf_without_text_rejected(monkeypatch):
    pytest.importorskip("pdfplumber")
    # 最小 PDF：一页空白（无文字）
    minimal = (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
        b"trailer<</Root 1 0 R>>\n%%EOF"
    )
    with pytest.raises(dc.DocConvertError):
        dc.convert_document("a.pdf", minimal)


def test_pdf_extracts_embedded_image_as_markdown(monkeypatch):
    """PDF 内嵌图片要抽出来上传，并在 Markdown 里插入附件下载链接。"""
    pytest.importorskip("pdfplumber")
    from PIL import Image

    uploaded = []
    monkeypatch.setattr(dc, "_upload_bytes", lambda data, path, ctype="": (uploaded.append(path) or path))
    img = Image.new("RGB", (400, 200), "white")
    buf = __import__("io").BytesIO()
    img.save(buf, format="PDF")
    out = dc.convert_document("带图.pdf", buf.getvalue())
    assert out["images"] == 1
    assert "![第1页图片](/api/tasks/attachments/download?path=" in out["markdown"]
    assert any("/media/page1_img1." in path for path in uploaded)


def test_pdf_text_cleanup_control_chars_and_radicals():
    """PDF 字体映射残留：空字节 / CJK 部首兼容字 / 前导残片应被清理。"""
    assert dc._clean_pdf_text("\x00.\x00⻋载错误⽂档", strip_leading=True) == "车载错误文档"
    assert dc._clean_pdf_text("\x00 引\x00⾔", strip_leading=True) == "引言"


def test_heading_image_moved_out(monkeypatch):
    """Word 标题段落内嵌图片：pandoc 输出 `## 标题 ![](..)` 会让 ProseMirror 报错。"""
    monkeypatch.setattr(dc, "_upload_bytes", lambda *a, **k: "x")
    out = dc.convert_document(
        "a.md", "# 1界面布局与基础操作 ![](media/a.png)\n\n正文".encode("utf-8"))
    assert "## 1界面布局与基础操作" in out["markdown"]
    assert "## 1界面布局与基础操作 ![](media/a.png)" not in out["markdown"]
    assert "![](media/a.png)" in out["markdown"]
    # 图片应跟在标题后单独成段
    assert out["markdown"].index("## 1界面布局与基础操作") < out["markdown"].index("![](")


def test_heading_only_image_drops_heading(monkeypatch):
    monkeypatch.setattr(dc, "_upload_bytes", lambda *a, **k: "x")
    out = dc.convert_document("a.md", "## ![](media/only.png)".encode("utf-8"))
    assert out["markdown"].strip() == "![](media/only.png)"


def test_heading_html_image_moved_out(monkeypatch):
    monkeypatch.setattr(dc, "_upload_bytes", lambda *a, **k: "x")
    out = dc.convert_document(
        "a.md", "## 标题 <img src=\"media/b.png\">\n正文".encode("utf-8"))
    assert "<img" not in out["markdown"].splitlines()[0]
    assert "![](media/b.png)" in out["markdown"] or "<img" in out["markdown"]
    assert out["markdown"].splitlines()[0].strip() == "### 标题"


def test_markdown_image_and_text_same_paragraph_split(monkeypatch):
    """图片 + 粗体文字在同一段：编辑器 paragraph schema 会报 Invalid content。"""
    monkeypatch.setattr(dc, "_upload_bytes", lambda *a, **k: "x")
    out = dc.convert_document(
        "a.md", "![](media/a.png)**步骤：**\n\n下一步".encode("utf-8"))
    lines = out["markdown"].splitlines()
    assert any(l.strip() == "![](media/a.png)" for l in lines)
    assert any(l.strip() == "**步骤：**" for l in lines)
    assert not any("![" in l and "步骤" in l for l in lines)


def test_html_image_and_text_same_paragraph_split(monkeypatch):
    monkeypatch.setattr(dc, "_upload_bytes", lambda *a, **k: "x")
    out = dc.convert_document(
        "a.md", "<img src=\"media/a.png\" />**步骤：**\n\n下一步".encode("utf-8"))
    lines = out["markdown"].splitlines()
    assert any("<img" in l for l in lines)
    assert any(l.strip() == "**步骤：**" for l in lines)
    assert not any("<img" in l and "步骤" in l for l in lines)


def _minimal_text_pdf(content: bytes) -> bytes:
    """最小单页 PDF（Helvetica 内置字体），用于验证文字抽取。"""
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for idx, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{idx} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


def test_pdf_overlapping_duplicate_text_deduped(monkeypatch):
    """描边+填充在同一坐标重复绘制字符 → 只保留一层，不出现叠字。"""
    pytest.importorskip("pdfplumber")
    monkeypatch.setattr(dc, "_upload_bytes", lambda *a, **k: "x")
    content = (
        b"BT /F1 12 Tf 1 0 0 1 40 240 Tm 1 Tr (HelloDedupeTest) Tj ET\n"
        b"BT /F1 12 Tf 1 0 0 1 40 240 Tm 0 Tr (HelloDedupeTest) Tj ET\n"
        b"BT /F1 12 Tf 1 0 0 1 40 200 Tm 0 Tr (XXAAYY) Tj ET\n"
    )
    out = dc.convert_document("dup.pdf", _minimal_text_pdf(content))
    md = out["markdown"]
    assert "HelloDedupeTest" in md
    assert "HHeelllloo" not in md
    # 正常文本里本来重复的字符不能误删
    assert "XXAAYY" in md


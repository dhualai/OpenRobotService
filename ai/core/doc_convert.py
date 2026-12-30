"""文档 → Markdown（知识补充答案编辑器用，P1）。

支持：
  - docx：pandoc 转 GFM，内嵌图片抽出来上传到附件桶，引用改写为
    `/api/tasks/attachments/download?path=...`（与编辑器插图同一格式，
    审核通过时由 `_localize_images` 一并转存到知识库 media/）。
  - pdf：pdfplumber 逐页抽文本 + 内嵌图片（图片同样上传附件桶并插入 Markdown 对应位置；
    内嵌流无法直接落盘或 CMYK 时渲染该区域转 PNG；纯扫描无文本但有图片时也能保留图片）。
    同一字符在相同坐标被重复绘制（描边+填充模拟粗体）时只保留一层，避免叠字。
  - txt / md：按 utf-8 → gb18030 → utf-16 解码。

原件留底：转换成功后把上传的原文件存到 COMMENT_BUCKET
`kb-supplement-doc/{docid}/original/{filename}`，返回 object_path 供正文引用。

边界：30MB / 200 页 / 20 万字符；转换在临时目录、不联网；失败抛 DocConvertError。
"""
from __future__ import annotations

import hashlib
import io
import logging
import mimetypes
import os
import re
import subprocess
import tempfile
import unicodedata
import uuid
from pathlib import Path
from typing import Dict, Tuple
from urllib.parse import quote

MAX_DOC_BYTES = 30 * 1024 * 1024
MAX_MD_CHARS = 200_000
MAX_PDF_PAGES = 200
MAX_PDF_IMAGES = int(os.getenv("MAX_PDF_IMAGES", "60"))
MIN_PDF_IMAGE_PT = 16.0

logger = logging.getLogger(__name__)

# 附件统一放 helpdesk-comment 桶（与 backend settings.COMMENT_BUCKET /
# ai/core/chat_snapshot.py 口径一致；AI 进程读不到 backend settings）。
COMMENT_BUCKET = os.getenv("COMMENT_BUCKET", "helpdesk-comment")

_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_HTML_IMG_RE = re.compile(r"<img\s+[^>]*src=\"([^\"]+)\"[^>]*>", re.IGNORECASE)
_HEADING_RE = re.compile(r"^(#{1,6})(\s+.*)$", re.MULTILINE)


class DocConvertError(Exception):
    """转换失败（格式不支持/无可提取内容/文件过大等），消息可直接展示给用户。"""


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8", "gb18030", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _safe_name(filename: str) -> str:
    """object key / 本地文件名：去掉路径分隔符与控制字符，保留中文。"""
    name = Path(str(filename or "")).name
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip(" ._")
    return name[:120] or "文档"


def _md_escape_url(url: str) -> str:
    """markdown 链接里的 object_path：保留 / 转义括号，避免链接在 ) 处截断。"""
    return quote(url, safe="/").replace("(", "%28").replace(")", "%29")


def _upload_bytes(data: bytes, object_path: str, content_type: str) -> str:
    """上传到附件桶；成功返回 object_path，失败抛 DocConvertError。"""
    from ai.core.minio_client import minio_client

    ok = minio_client.upload_bytes(
        data, object_path, content_type=content_type, raise_on_error=False)
    if not ok:
        raise DocConvertError("文件上传失败")
    return object_path


def _attachment_url(object_path: str) -> str:
    return f"/api/tasks/attachments/download?path={_md_escape_url(object_path)}"


def _rewrite_images(md: str, media_root: Path, docid: str) -> Tuple[str, int]:
    """把 pandoc 抽出的本地图片引用上传后改写；返回 (新 md, 图片数)。"""
    count = 0

    def _upload(src: str) -> str:
        p = Path(src)
        if not p.is_absolute():
            p = (media_root / src).resolve()
        if not p.is_file():
            raise FileNotFoundError(src)
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        obj = _upload_bytes(p.read_bytes(),
                            f"{COMMENT_BUCKET}/kb-supplement-doc/{docid}/media/{p.name}",
                            ctype)
        return _attachment_url(obj)

    def _md_repl(m: "re.Match[str]") -> str:
        nonlocal count
        alt, src = m.group(1), m.group(2)
        if src.startswith(("http://", "https://", "data:")):
            return m.group(0)
        try:
            link = _upload(src)
            count += 1
            return f"![{alt}]({link})"
        except Exception:  # noqa: BLE001
            return m.group(0)

    def _html_repl(m: "re.Match[str]") -> str:
        nonlocal count
        src = m.group(1)
        if src.startswith(("http://", "https://", "data:")):
            return m.group(0)
        try:
            link = _upload(src)
            count += 1
            return f"![]({link})"
        except Exception:  # noqa: BLE001
            return m.group(0)

    md = _MD_IMG_RE.sub(_md_repl, md)
    md = _HTML_IMG_RE.sub(_html_repl, md)
    return md, count


def _normalize_headings(md: str) -> str:
    """编辑器只支持 H2/H3：文档标题降为 H2，其余最多 H3，避免标题变普通段落。"""
    def _repl(m: "re.Match[str]") -> str:
        level = min(len(m.group(1)) + 1, 3)
        return "#" * level + m.group(2)
    return _HEADING_RE.sub(_repl, md)


_MD_IMG_TOKEN_RE = re.compile(r"!\[[^\]]*\]\([^)\s]+\)")
_HTML_IMG_TOKEN_RE = re.compile(r"<img\s+[^>]*>", re.IGNORECASE)


def _move_images_out_of_headings(md: str) -> str:
    """标题里不能有图片：ProseMirror 的 heading schema 只允许行内文本。

    Word 里「标题段落内嵌图片」很常见，pandoc 会原样输出成
    ``## 1界面布局与基础操作 ![](media/image1.png)``；前端富文本编辑器
    解析时直接报 ``Invalid content for node heading``，整个上传失败。
    这里把标题里的图片摘出来，紧跟标题后单独成段（标题文字保留）。
    """
    out: list[str] = []
    for line in md.splitlines():
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if not m:
            out.append(line)
            continue
        level, text = m.group(1), m.group(2)
        images = _MD_IMG_TOKEN_RE.findall(text) + _HTML_IMG_TOKEN_RE.findall(text)
        if not images:
            out.append(line)
            continue
        title = _MD_IMG_TOKEN_RE.sub("", text)
        title = _HTML_IMG_TOKEN_RE.sub("", title)
        title = re.sub(r"[ \t]{2,}", " ", title).strip()
        if title:
            out.append(f"{level} {title}")
            out.append("")
        out.extend(images)
    return "\n".join(out)


_IMG_TOKEN_RE = re.compile(r"<img\s+[^>]*>|!\[[^\]]*\]\([^)\s]+\)", re.IGNORECASE)


def _split_image_text_paragraphs(md: str) -> str:
    """同一段落里图片和文字混排 → 图片、文字各自单独成段。

    Tiptap/ProseMirror 的 paragraph 节点不接受 block image 与文本混排；
    Word 里「图片后面紧跟『步骤：』」这种版式很常见，pandoc gfm 会输出成
    ``<img ... />**步骤：**`` 同一行，编辑器解析报
    ``Invalid content for node paragraph: <image, bold("步骤:")>``。
    这里按图片 token 把一行拆成多个段落，保持原有先后顺序。
    标题由 `_move_images_out_of_headings` 单独处理；表格/引用/列表行不拆。
    """
    out: list[str] = []
    in_code = False
    for line in md.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            out.append(line)
            continue
        if in_code or not stripped:
            out.append(line)
            continue
        if (stripped.startswith(("#", "|", ">", "- ", "* ", "+ "))
                or re.match(r"^\d+\.\s", stripped)):
            out.append(line)
            continue
        tokens = list(_IMG_TOKEN_RE.finditer(line))
        if not tokens or not _IMG_TOKEN_RE.sub("", line).strip():
            out.append(line)
            continue
        segments: list[str] = []
        pos = 0
        for m in tokens:
            text = line[pos:m.start()].strip()
            if text:
                segments.append(text)
            segments.append(m.group(0))
            pos = m.end()
        tail = line[pos:].strip()
        if tail:
            segments.append(tail)
        if out and out[-1].strip():
            out.append("")
        for seg in segments:
            out.append(seg)
            out.append("")
    return "\n".join(out).rstrip()


def _convert_docx(data: bytes, docid: str) -> Tuple[str, int]:
    with tempfile.TemporaryDirectory(prefix="kb-doc-") as td:
        root = Path(td)
        src = root / "input.docx"
        src.write_bytes(data)
        media_dir = root / "media"
        try:
            r = subprocess.run(
                ["pandoc", "-f", "docx", "-t", "gfm", "--wrap=none",
                 f"--extract-media={media_dir}", str(src)],
                cwd=td, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=120,
            )
        except FileNotFoundError as e:
            raise DocConvertError("服务器缺少文档转换组件（pandoc）") from e
        except subprocess.TimeoutExpired as e:
            raise DocConvertError("文档转换超时，请拆分后重试") from e
        if r.returncode != 0:
            raise DocConvertError(f"文档解析失败：{(r.stderr or '')[:120]}")
        md = (r.stdout or "").strip()
        if not md:
            raise DocConvertError("文档没有可提取的文字内容")
        return _rewrite_images(md, root, docid)


def _pdf_raw_image_format(blob: bytes) -> str:
    """常见可直接落盘的位图魔数；其余走页面渲染兜底。"""
    if blob.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if blob.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if blob.startswith(b"BM"):
        return "bmp"
    return ""


def _pdf_image_bytes(page, image: dict) -> Tuple[bytes, str]:
    """优先取 PDF 内嵌原始图片流（保留原分辨率/透明），失败则渲染该区域。"""
    stream = image.get("stream")
    if stream is not None and not image.get("imagemask"):
        try:
            raw = bytes(stream.get_rawdata() or b"")
        except Exception:  # noqa: BLE001
            raw = b""
        ext = _pdf_raw_image_format(raw)
        # CMYK JPEG 浏览器常显示为反色，这类走页面渲染（转 RGB）
        if ext and "CMYK" not in str(image.get("colorspace") or ""):
            return raw, ext
    x0 = max(0.0, min(float(page.width), float(image.get("x0", 0))))
    top = max(0.0, min(float(page.height), float(image.get("top", 0))))
    x1 = max(0.0, min(float(page.width), float(image.get("x1", 0))))
    bottom = max(0.0, min(float(page.height), float(image.get("bottom", 0))))
    if x1 - x0 < 1 or bottom - top < 1:
        raise ValueError("invalid image bbox")
    src = image.get("srcsize") or (0, 0)
    width = x1 - x0
    resolution = 150
    if width > 0 and src[0]:
        resolution = int(max(72, min(240, round(float(src[0]) * 72.0 / width))))
    rendered = page.crop((x0, top, x1, bottom)).to_image(resolution=resolution).original
    buf = io.BytesIO()
    rendered.save(buf, format="PNG")
    return buf.getvalue(), "png"


def _pdf_image_markdown(data: bytes, ext: str, docid: str, page_no: int, index: int) -> str:
    name = f"page{page_no}_img{index}.{ext}"
    ctype = mimetypes.guess_type(name)[0] or f"image/{ext}"
    obj = _upload_bytes(
        data,
        f"{COMMENT_BUCKET}/kb-supplement-doc/{docid}/media/{name}",
        ctype,
    )
    return f"![第{page_no}页图片]({_attachment_url(obj)})"


_PAGE_NO_RE = re.compile(
    r"^(?:第\s*\d+\s*页(?:\s*[/，,]?\s*共\s*\d+\s*页)?|\d{1,4}\s*/\s*\d{1,4}|[-—–]?\s*\d{1,4}\s*[-—–]?)$"
)


_RADICAL_MAP = str.maketrans({
    "⺁": "厂", "⺇": "几", "⺈": "刀", "⺊": "卜", "⺌": "小", "⺍": "小", "⺎": "兀", "⺐": "尢",
    "⺒": "巳", "⺓": "幺", "⺔": "彑", "⺕": "彐", "⺖": "忄", "⺗": "心", "⺘": "扌", "⺙": "攵",
    "⺛": "旡", "⺜": "日", "⺝": "月", "⺞": "歺", "⺟": "母", "⺠": "民", "⺡": "氵", "⺢": "水",
    "⺣": "灬", "⺤": "爫", "⺥": "爫", "⺦": "牜", "⺧": "牛", "⺨": "犭", "⺩": "王", "⺪": "疋",
    "⺫": "罒", "⺬": "礻", "⺭": "礻", "⺮": "竹", "⺯": "糸", "⺰": "纟", "⺱": "罒", "⺲": "罒",
    "⺳": "网", "⺴": "网", "⺵": "网", "⺶": "羊", "⺷": "羊", "⺸": "羊", "⺹": "耂", "⺺": "肀",
    "⺻": "聿", "⺼": "月", "⺽": "臼", "⺾": "艹", "⺿": "艹", "⻀": "艹", "⻁": "虎", "⻂": "衤",
    "⻃": "西", "⻄": "西", "⻅": "见", "⻆": "角", "⻇": "角", "⻈": "讠", "⻉": "贝", "⻊": "足",
    "⻋": "车", "⻌": "辶", "⻍": "辶", "⻎": "辶", "⻏": "阝", "⻐": "钅", "⻑": "长", "⻒": "长",
    "⻓": "长", "⻔": "门", "⻕": "阝", "⻖": "阝", "⻗": "雨", "⻘": "青", "⻙": "韦", "⻚": "页",
    "⻛": "风", "⻜": "飞", "⻝": "食", "⻞": "食", "⻟": "食", "⻠": "饣", "⻡": "首", "⻢": "马",
    "⻣": "骨", "⻤": "鬼", "⻥": "鱼", "⻦": "鸟", "⻧": "卤", "⻨": "麦", "⻩": "黄", "⻪": "黾",
    "⻫": "齐", "⻬": "齐", "⻭": "齿", "⻮": "齿", "⻯": "龙", "⻰": "龙", "⻱": "龟", "⻲": "龟",
    "⻳": "龟",
})


def _clean_pdf_text(text: str, *, strip_leading: bool = False) -> str:
    """清理 PDF 字体映射产生的空字节/控制符/CJK 部首兼容字，并规范空白。"""
    value = str(text or "").replace("\x00", "")
    value = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", value)
    value = "".join(ch for ch in value if ch in "\n\t" or ord(ch) >= 32)
    value = unicodedata.normalize("NFKC", value).translate(_RADICAL_MAP)
    value = re.sub(r"[ \t\u3000]{2,}", " ", value)
    if strip_leading:
        # 自定义字体丢失后的项目符号/序号残片（如「. 编写目的」「..slam定位」）
        value = re.sub(r"^\.{2,}\s*", "", value)
        value = re.sub(r"^[\s.．、·•]+(?=[\u4e00-\u9fff])", "", value)
    value = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[，。；：！？、）】》])", "", value)
    value = re.sub(r"(?<=[，。；：！？、（【《])[ \t]+(?=[\u4e00-\u9fff])", "", value)
    return value.strip()


def _is_cjk(ch: str) -> bool:
    return bool(ch) and ("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf")


def _median(values: list[float]) -> float:
    if not values:
        return 10.0
    ordered = sorted(values)
    return float(ordered[len(ordered) // 2])


def _join_pdf_words(words: list[dict]) -> str:
    """同一行词拼接：按词间距判断是否保留空格，避免中文被拆出多余空格。"""
    items = sorted(
        [w for w in words if str(w.get("text") or "").strip()],
        key=lambda w: float(w.get("x0", 0) or 0),
    )
    out = ""
    prev = None
    for word in items:
        text = _clean_pdf_text(str(word.get("text") or ""))
        if not text:
            continue
        if not out:
            out = text
        else:
            gap = float(word.get("x0", 0) or 0) - float(prev.get("x1", 0) or 0)
            size = float(word.get("size") or prev.get("size") or 10)
            out += (" " if gap > max(size * 0.35, 1.0) else "") + text
        prev = word
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def _pdf_words_to_lines(words: list[dict]) -> list[dict]:
    """把词按纵坐标聚成行（页内多栏也先按 y 聚类，后面 XY-cut 再分栏）。"""
    sorted_words = sorted(
        [w for w in words if str(w.get("text") or "").strip()],
        key=lambda w: (float(w.get("top", 0) or 0), float(w.get("x0", 0) or 0)),
    )
    lines: list[dict] = []
    for word in sorted_words:
        top = float(word.get("top", 0) or 0)
        bottom = float(word.get("bottom", 0) or 0)
        center = (top + bottom) / 2
        height = max(bottom - top, 1.0)
        placed = None
        for line in lines[-4:]:
            if abs(center - line["center"]) <= max(3.0, line["height"] * 0.55):
                placed = line
                break
        if placed is None:
            placed = {
                "words": [word], "top": top, "bottom": bottom, "center": center,
                "height": height, "x0": float(word.get("x0", 0) or 0),
                "x1": float(word.get("x1", 0) or 0), "size": float(word.get("size") or 10),
            }
            lines.append(placed)
        else:
            placed["words"].append(word)
            placed["top"] = min(placed["top"], top)
            placed["bottom"] = max(placed["bottom"], bottom)
            placed["x0"] = min(placed["x0"], float(word.get("x0", 0) or 0))
            placed["x1"] = max(placed["x1"], float(word.get("x1", 0) or 0))
            placed["center"] = (placed["top"] + placed["bottom"]) / 2
            placed["height"] = max(placed["bottom"] - placed["top"], 1.0)
    for line in lines:
        line["words"].sort(key=lambda w: float(w.get("x0", 0) or 0))
        line["text"] = _clean_pdf_text(_join_pdf_words(line["words"]), strip_leading=True)
        line["size"] = _median([float(w.get("size") or 10) for w in line["words"]])
    lines.sort(key=lambda item: (item["top"], item["x0"]))
    return lines


def _largest_x_gap(items: list[dict], min_gap: float, min_span: float) -> tuple[float, float, float] | None:
    """找贯穿整个 item 组的最大垂直空白带（返回 gap, left_max, right_min）。"""
    intervals = sorted((float(it["x0"]), float(it["x1"])) for it in items)
    if len(intervals) < 2:
        return None
    end = intervals[0][1]
    best = None
    for start, stop in intervals[1:]:
        gap = start - end
        if gap >= min_gap and (best is None or gap > best[0]):
            left = [it for it in items if float(it["x1"]) <= end + 0.01]
            right = [it for it in items if float(it["x0"]) >= start - 0.01]
            if len(left) >= 2 and len(right) >= 2:
                left_span = max(float(it["bottom"]) for it in left) - min(float(it["top"]) for it in left)
                right_span = max(float(it["bottom"]) for it in right) - min(float(it["top"]) for it in right)
                if min(left_span, right_span) >= min_span:
                    best = (gap, end, start)
        end = max(end, stop)
    return best


def _largest_y_gap(items: list[dict], min_gap: float) -> tuple[float, float, float] | None:
    intervals = sorted((float(it["top"]), float(it["bottom"])) for it in items)
    if len(intervals) < 2:
        return None
    end = intervals[0][1]
    best = None
    for start, stop in intervals[1:]:
        gap = start - end
        if gap >= min_gap and (best is None or gap > best[0]):
            best = (gap, end, start)
        end = max(end, stop)
    return best


def _xy_leaves(items: list[dict], page_width: float, line_height: float) -> list[list[dict]]:
    """按 XY-cut 还原阅读顺序：先分栏再分行，返回按阅读顺序排列的叶子组。"""
    if len(items) <= 2:
        return [sorted(items, key=lambda it: (round(float(it["top"]), 1), float(it["x0"])))] if items else []
    x_cut = _largest_x_gap(items, max(14.0, page_width * 0.02), line_height * 1.8)
    y_cut = _largest_y_gap(items, max(line_height * 1.0, 5.0))
    if x_cut and (not y_cut or x_cut[0] >= y_cut[0]):
        _gap, left_end, right_start = x_cut
        left = [it for it in items if float(it["x1"]) <= left_end + 0.01]
        right = [it for it in items if float(it["x0"]) >= right_start - 0.01]
        if left and right and len(left) + len(right) == len(items):
            return _xy_leaves(left, page_width, line_height) + _xy_leaves(right, page_width, line_height)
    if y_cut:
        _gap, upper_end, lower_start = y_cut
        upper = [it for it in items if float(it["bottom"]) <= upper_end + 0.01]
        lower = [it for it in items if float(it["top"]) >= lower_start - 0.01]
        if upper and lower and len(upper) + len(lower) == len(items):
            return _xy_leaves(upper, page_width, line_height) + _xy_leaves(lower, page_width, line_height)
    return [sorted(items, key=lambda it: (round(float(it["top"]), 1), float(it["x0"])))]


def _join_wrapped(prev_text: str, next_text: str) -> str:
    if not prev_text:
        return next_text
    if not next_text:
        return prev_text
    if prev_text.endswith("-") and len(prev_text) > 1 and prev_text[-2].isalpha():
        return prev_text[:-1] + next_text
    a, b = prev_text[-1], next_text[0]
    if _is_cjk(a) or _is_cjk(b) or a in "，、；：（）【】《》“”‘’" or b in "，、；：（）【】《》“”‘’":
        return prev_text + next_text
    if a in "（([【":
        return prev_text + next_text
    return prev_text + " " + next_text


def _normalize_header_key(text: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"\s+", "", str(text or "")))[:120]


def _collect_repeated_margin_keys(pdf, pages) -> set[str]:
    """跨页重复出现的页眉/页脚（数字归一化后比较），用于过滤。"""
    if len(pages) < 3:
        return set()
    counts: dict[str, int] = {}
    for page in pages:
        try:
            lines = page.extract_text_lines() or []
        except Exception:  # noqa: BLE001
            lines = []
        height = float(page.height or 0)
        keys = set()
        for line in lines:
            text = str(line.get("text") or "").strip()
            if not text:
                continue
            top = float(line.get("top", 0) or 0)
            bottom = float(line.get("bottom", 0) or 0)
            if height and (top <= height * 0.12 or bottom >= height * 0.88):
                keys.add(_normalize_header_key(text))
        for key in keys:
            if len(key) >= 4:
                counts[key] = counts.get(key, 0) + 1
    threshold = max(2, int(len(pages) * 0.5 + 0.5))
    return {key for key, count in counts.items() if count >= threshold}


def _leaf_markdown(
    items: list[dict],
    body_size: float,
    page_height: float,
    repeated_keys: set[str],
) -> str:
    words = [it["word"] for it in items if it["kind"] == "word"]
    images = [it for it in items if it["kind"] == "image"]
    lines = _pdf_words_to_lines(words)
    filtered = []
    for line in lines:
        text = line["text"]
        if not text:
            continue
        if (line["top"] < page_height * 0.12 or line["bottom"] > page_height * 0.88) and _PAGE_NO_RE.match(text):
            continue
        if _normalize_header_key(text) in repeated_keys:
            continue
        filtered.append(line)
    lines = filtered
    blocks: list[dict] = []
    for image in images:
        blocks.append({"kind": "image", "top": image["top"], "x0": image["x0"], "text": image["markdown"]})
    for line in lines:
        blocks.append({"kind": "line", "top": line["top"], "x0": line["x0"], "line": line})
    blocks.sort(key=lambda b: (round(float(b["top"]), 1), float(b["x0"])))

    column_x0 = min((line["x0"] for line in lines), default=0.0)
    out: list[str] = []
    para: dict | None = None

    def flush():
        nonlocal para
        if para is not None:
            out.append(para["text"])
            para = None

    for block in blocks:
        if block["kind"] == "image":
            flush()
            out.append(block["text"])
            continue
        line = block["line"]
        text = line["text"]
        bullet = re.match(r"^[•●▪■◦◆◇○]\s*", text)
        numbered = bool(re.match(r"^(?:\d+[.、)）]|[（(]\d+[)）]|[一二三四五六七八九十]+[、.])\s*", text))
        if bullet:
            text = "- " + text[bullet.end():].strip()
        is_heading = (
            line["size"] >= body_size * 1.35
            and len(text) <= 80
            and not re.search(r"[。！？，；、]$", text)
        )
        if is_heading and not text.startswith("#"):
            text = "# " + text
        if para is None:
            para = {"text": text, "last": line, "heading": is_heading}
            continue
        prev_line = para["last"]
        gap = line["top"] - prev_line["bottom"]
        indent = line["x0"] - column_x0
        new_para = (
            para["heading"]
            or is_heading
            or bullet is not None
            or numbered
            or gap > max(line["size"], prev_line["size"]) * 0.75
            or indent > max(line["size"], body_size) * 1.2
        )
        if new_para:
            flush()
            para = {"text": text, "last": line, "heading": is_heading}
        else:
            para["text"] = _join_wrapped(para["text"], text)
            para["last"] = line
    flush()
    return "\n\n".join(out)


def _dedupe_overlapping_chars(page, tol: float = 0.35):
    """去掉同一位置重复绘制的字符层。

    部分 PDF（如 jsPDF 用「描边(1 Tr) + 填充(0 Tr)」两次 Tj 模拟粗体）会把同一字符
    在完全相同的坐标画两遍，pdfplumber 会把两层都读出来 → 叠字（「睿睿芯芯行行…」）。
    同字符、坐标差 ≤ tol 的只保留一个。
    """
    chars = page.chars
    if not chars:
        return page
    drop_ids: set[int] = set()
    buckets: dict[tuple[int, int], list[tuple[str, float, float]]] = {}
    for ch in chars:
        text = str(ch.get("text") or "")
        if not text:
            continue
        x0 = float(ch.get("x0", 0) or 0)
        top = float(ch.get("top", 0) or 0)
        cx, cy = int(round(x0 / tol)), int(round(top / tol))
        dup = False
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for k_text, k_x, k_y in buckets.get((cx + dx, cy + dy), ()):
                    if k_text == text and abs(k_x - x0) <= tol and abs(k_y - top) <= tol:
                        dup = True
                        break
                if dup:
                    break
            if dup:
                break
        if dup:
            drop_ids.add(id(ch))
        else:
            buckets.setdefault((cx, cy), []).append((text, x0, top))
    if not drop_ids:
        return page
    return page.filter(lambda obj: id(obj) not in drop_ids)


def _convert_pdf(data: bytes, docid: str) -> Tuple[str, int]:
    try:
        import pdfplumber
    except ImportError as e:
        raise DocConvertError("服务器缺少 PDF 解析组件") from e

    parts: list[str] = []
    image_count = 0
    seen_images: set[str] = set()
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            pages = pdf.pages[:MAX_PDF_PAGES]
            repeated_keys = _collect_repeated_margin_keys(pdf, pages)
            for page_no, page in enumerate(pages, start=1):
                page = _dedupe_overlapping_chars(page)
                try:
                    words = page.extract_words(extra_attrs=["size"]) or []
                except Exception:  # noqa: BLE001
                    words = []
                if not words:
                    text = (page.extract_text() or "").strip()
                    words = [
                        {"text": row, "x0": 0.0, "x1": float(page.width or 0), "top": float(idx * 12), "bottom": float(idx * 12 + 10), "size": 10}
                        for idx, row in enumerate(text.splitlines())
                        if row.strip()
                    ]
                if not words:
                    # 没有文字的页面仍可能有图片（扫描页），继续走图片提取
                    pass
                items: list[dict] = []
                for word in words:
                    cleaned_word = _clean_pdf_text(str(word.get("text") or ""))
                    if not cleaned_word:
                        continue
                    word = {**word, "text": cleaned_word}
                    items.append({
                        "kind": "word",
                        "x0": float(word.get("x0", 0) or 0),
                        "x1": float(word.get("x1", 0) or 0),
                        "top": float(word.get("top", 0) or 0),
                        "bottom": float(word.get("bottom", 0) or 0),
                        "word": word,
                    })
                body_size = _median([float(w.get("size") or 10) for w in words]) if words else 10.0
                line_height = _median([
                    max(float(w.get("bottom", 0) or 0) - float(w.get("top", 0) or 0), 1.0)
                    for w in words
                ]) if words else 10.0

                for idx, image in enumerate(page.images or [], start=1):
                    if image_count >= MAX_PDF_IMAGES:
                        break
                    if image.get("imagemask"):
                        continue
                    try:
                        x0 = float(image.get("x0", 0) or 0)
                        x1 = float(image.get("x1", 0) or 0)
                        top = float(image.get("top", 0) or 0)
                        bottom = float(image.get("bottom", 0) or 0)
                    except (TypeError, ValueError):
                        continue
                    width, height = abs(x1 - x0), abs(bottom - top)
                    if width < MIN_PDF_IMAGE_PT or height < MIN_PDF_IMAGE_PT:
                        continue
                    try:
                        blob, ext = _pdf_image_bytes(page, image)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[doc_convert] PDF 第 %s 页图片提取失败: %s", page_no, exc)
                        continue
                    digest = hashlib.sha1(blob).hexdigest()
                    if digest in seen_images:
                        continue
                    seen_images.add(digest)
                    try:
                        token = _pdf_image_markdown(blob, ext, docid, page_no, idx)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[doc_convert] PDF 第 %s 页图片上传失败: %s", page_no, exc)
                        continue
                    image_count += 1
                    items.append({
                        "kind": "image",
                        "x0": min(x0, x1), "x1": max(x0, x1),
                        "top": min(top, bottom), "bottom": max(top, bottom),
                        "markdown": token,
                    })

                if not items:
                    continue
                leaves = _xy_leaves(items, float(page.width or 0), line_height)
                page_parts = []
                page_height = float(page.height or 0)
                for leaf in leaves:
                    md_leaf = _leaf_markdown(leaf, body_size, page_height, repeated_keys)
                    if md_leaf:
                        page_parts.append(md_leaf)
                if page_parts:
                    parts.append("\n\n".join(page_parts))
    except DocConvertError:
        raise
    except Exception as e:  # noqa: BLE001
        raise DocConvertError(f"PDF 解析失败：{str(e)[:120]}") from e

    md = "\n\n".join(parts).strip()
    if not md or (image_count == 0 and len(md) < 20):
        raise DocConvertError("未提取到文字（可能是扫描版 PDF），建议上传原文档或截图")
    return md, image_count


def convert_document(filename: str, data: bytes) -> Dict[str, object]:
    """把文档转成 Markdown，并把原件存到附件桶留底。

    返回：filename / markdown / chars / images / truncated / object_path。
    object_path 为空表示原件留底失败（正文仍可用）。
    """
    if not data:
        raise DocConvertError("文件为空")
    if len(data) > MAX_DOC_BYTES:
        raise DocConvertError("文件不能超过 30MB")
    suffix = Path(filename or "").suffix.lower()
    docid = uuid.uuid4().hex[:12]
    if suffix == ".docx":
        md, images = _convert_docx(data, docid)
    elif suffix == ".pdf":
        md, images = _convert_pdf(data, docid)
    elif suffix in (".md", ".markdown", ".txt"):
        md, images = _decode_text(data), 0
    else:
        raise DocConvertError("暂不支持该格式，请上传 docx / pdf / txt / md")

    md = _split_image_text_paragraphs(
        _move_images_out_of_headings(
            _normalize_headings(md.replace("\r\n", "\n").replace("\r", "\n")))).strip()
    if not md:
        raise DocConvertError("文件没有可提取的文字内容")
    truncated = len(md) > MAX_MD_CHARS
    if truncated:
        md = md[:MAX_MD_CHARS] + "\n\n…（文档较长，已截断）"

    # 原件留底：放附件桶（知识补充审核通过时会一并转存到知识库 media/）。
    object_path = ""
    try:
        name = _safe_name(filename)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        object_path = _upload_bytes(
            data, f"{COMMENT_BUCKET}/kb-supplement-doc/{docid}/original/{name}", ctype)
    except Exception:  # noqa: BLE001
        object_path = ""

    return {
        "filename": filename or "",
        "markdown": md,
        "chars": len(md),
        "images": images,
        "truncated": truncated,
        "object_path": object_path,
    }

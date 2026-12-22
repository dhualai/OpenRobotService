import json
import re
import unicodedata
from difflib import SequenceMatcher

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError, model_validator
from typing import Literal


class KnowledgePoint(BaseModel):
    id: str = Field(pattern=r"^KP[1-9][0-9]*$")
    text: str = Field(min_length=1, max_length=2000)
    source_markers: list[str] = Field(default_factory=list, max_length=10)
    source_excerpt: str = Field(default="", max_length=2000)


class ArticleMedia(BaseModel):
    id: str = Field(pattern=r"^[a-f0-9]{32}\.(?:png|jpg|jpeg|gif|webp|mp4|webm)$")
    kind: Literal["image", "video"]
    name: str = Field(min_length=1, max_length=255)
    caption: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def valid_kind(self):
        if (self.id.rsplit(".", 1)[1] in ("mp4", "webm")) != (self.kind == "video"):
            raise ValueError("媒体类型与文件不一致")
        return self


class ArticleContent(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    category: str = Field(default="未分类", min_length=1, max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=10)
    summary: str = Field(default="", max_length=4000)
    applicability: str = Field(default="", max_length=4000)
    key_points: list[KnowledgePoint] = Field(default_factory=list, max_length=5)
    method: str = Field(default="", max_length=6000)
    cautions: str = Field(default="", max_length=4000)
    example: str = Field(default="", max_length=4000)
    warnings: list[str] = Field(default_factory=list, max_length=20)
    media: list[ArticleMedia] = Field(default_factory=list, max_length=20)

    @model_validator(mode="before")
    @classmethod
    def omit_empty_points(cls, value):
        if isinstance(value, dict) and isinstance(value.get("key_points"), list):
            value = {**value, "key_points": [point for point in value["key_points"]
                if not isinstance(point, dict) or str(point.get("text", "")).strip()]}
        return value


class QuestionOption(BaseModel):
    key: str = Field(min_length=1, max_length=8, pattern=r"^[A-Z][A-Z0-9]*$")
    text: str = Field(min_length=1, max_length=1000)


class QuestionContent(BaseModel):
    question_type: Literal["single_choice", "multiple_choice", "true_false"]
    stem: str = Field(min_length=1, max_length=4000)
    options: list[QuestionOption] = Field(min_length=2, max_length=6)
    correct_answer: list[str] = Field(min_length=1, max_length=6)
    explanation: str = Field(min_length=1, max_length=4000)
    point_ids: list[str] = Field(min_length=1, max_length=5)
    source_excerpt: str = Field(min_length=1, max_length=4000)
    difficulty: Literal["easy", "medium", "hard"] = "medium"

    @model_validator(mode="after")
    def valid_options(self):
        keys = [option.key for option in self.options]
        texts = [normalize(option.text) for option in self.options]
        answers = self.correct_answer
        if len(set(keys)) != len(keys) or len(set(texts)) != len(texts) or not all(texts):
            raise ValueError("选项key及内容不可重复或为空")
        if len(set(answers)) != len(answers) or not set(answers).issubset(keys):
            raise ValueError("答案必须是有效且不重复的选项key")
        if self.question_type != "multiple_choice" and len(answers) != 1:
            raise ValueError("单选和判断题必须只有一个正确答案")
        if self.question_type == "multiple_choice" and len(answers) < 2:
            raise ValueError("多选题必须至少两个正确答案")
        if self.question_type == "true_false" and set(keys) != {"T", "F"}:
            raise ValueError("判断题必须使用T/F选项")
        if self.question_type == "true_false":
            labels = {option.key: option.text.strip() for option in self.options}
            if labels != {"T": "正确", "F": "错误"}:
                raise ValueError("判断题选项文本固定为正确/错误")
        if not normalize(self.stem) or not normalize(self.explanation):
            raise ValueError("题干和解析不能为空")
        return self


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text))).casefold()


def duplicate_text(left, right):
    left, right = (normalize(value).replace("−", "-") for value in (left, right))
    if re.findall(r"[+-]?\d+(?:\.\d+)?", left) != re.findall(r"[+-]?\d+(?:\.\d+)?", right):
        return False
    if re.findall(r"!=|<=|>=|[<>≤≥≠=±]", left) != re.findall(r"!=|<=|>=|[<>≤≥≠=±]", right):
        return False
    left, right = (re.sub(r"[^\w]", "", value) for value in (left, right))
    left, right = (re.sub(r"(?:呢|吗)$", "", re.sub(r"^(?:(?:根据|依据|按照)文章|请问)+", "", value))
        for value in (left, right))
    if left == right:
        return True
    if min(len(left), len(right)) < 12:
        return False
    if {term for term in ("不", "无", "未", "禁止", "前", "后", "正确", "错误") if term in left} != {
            term for term in ("不", "无", "未", "禁止", "前", "后", "正确", "错误") if term in right}:
        return False
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    if matcher.quick_ratio() < 0.88 or matcher.ratio() < 0.88:
        return False
    filler = r"(?:的|了|呢|吗|一下|请问)*"
    return all(tag == "equal" or (re.fullmatch(filler, left[start_left:end_left]) is not None
        and re.fullmatch(filler, right[start_right:end_right]) is not None)
        for tag, start_left, end_left, start_right, end_right in matcher.get_opcodes())


def duplicate_question(left, right):
    if not duplicate_text(left["stem"], right["stem"]):
        return False
    remaining = list(right["options"])
    matches = 0
    for option in left["options"]:
        match_index = next((index for index, other in enumerate(remaining)
            if duplicate_text(option["text"], other["text"])), None)
        if match_index is not None:
            matches += 1
            remaining.pop(match_index)
    return matches >= min(len(left["options"]), len(right["options"])) / 2


# 正文内嵌图片标记（前端 ArticleFields 插入，格式固定 media://<32位hex>.<图片后缀>）：
# 属于文章已上传媒体，不是外部链接，脱敏时必须原样保留，否则保存后图片位置丢失。
_INLINE_MEDIA_TOKEN_RE = re.compile(
    r"!\[[^\]]*\]\(media://[a-f0-9]{32}\.(?:png|jpg|jpeg|gif|webp)\)")


def redact(text, terms=()):
    value = str(text or "")
    protected_media = []

    def _stash_media(match):
        protected_media.append(match.group(0))
        return f"\x00learning-media-{len(protected_media) - 1}\x00"

    value = _INLINE_MEDIA_TOKEN_RE.sub(_stash_media, value)
    for term in sorted({str(term) for term in terms if term and len(str(term)) > 1}, key=len, reverse=True):
        value = re.sub(re.escape(term), "[已脱敏]", value, flags=re.IGNORECASE)
    value = re.sub(r"!?\[[^\]]*\]\([^)]*\)", "[链接已隐藏]", value)
    value = re.sub(r"(?:https?://|www\.)\S+|/api/[^\s)]+", "[链接已隐藏]", value)
    value = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[邮箱已隐藏]", value)
    value = re.sub(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)", "[电话已隐藏]", value)
    value = re.sub(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?", "[地址已隐藏]", value)
    value = re.sub(r"(?i)(?:api[_-]?key|password|passwd|secret|token|密钥|密码|序列号|SN|设备编号)\s*[:=：]\s*[^\s,，;；]+", "[敏感值已隐藏]", value)
    value = re.sub(r"(?i)\b(?:ORS|TASK|TICKET)[-# ]?\d+\b", "[工单编号已隐藏]", value)
    value = re.sub(r"<[^>]+>", "", value)
    for index, token in enumerate(protected_media):
        value = value.replace(f"\x00learning-media-{index}\x00", token)
    return value


def sanitize(value, terms):
    if isinstance(value, str):
        return redact(value, terms)
    if isinstance(value, list):
        return [sanitize(item, terms) for item in value]
    if isinstance(value, dict):
        structural = {"id", "key", "kind", "marker", "source_markers", "question_type", "correct_answer", "point_ids", "difficulty"}
        return {key: item if key in structural else sanitize(item, terms) for key, item in value.items()}
    return value


def parse_json(raw):
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        raise HTTPException(422, "AI返回的内容不是有效JSON，请重试") from None


def validation_error_message(error):
    reasons = {
        "missing": "缺少必填字段",
        "string_type": "应为文本",
        "list_type": "应为数组",
        "model_type": "应为JSON对象",
        "dict_type": "应为JSON对象",
        "string_too_long": "超过长度上限",
        "string_too_short": "文本长度不足",
        "too_long": "超过数量上限",
        "too_short": "数量不足",
        "string_pattern_mismatch": "格式不符合要求",
    }
    details = []
    for issue in error.errors(include_input=False, include_context=False, include_url=False)[:3]:
        field = ".".join(str(part) for part in issue["loc"]) or "整体结构"
        details.append(f"{field}：{reasons.get(issue['type'], '值不符合约定')}")
    return ("AI返回字段格式不正确：" + "；".join(details) + "。请重新生成，已保存内容保留")[:255]


def article_text(content):
    return "\n".join([content.get(key, "") for key in ("summary", "applicability", "method", "cautions", "example")]
        + [point["text"] for point in content.get("key_points", [])])


def validate_article(content, sources, *, confirming=True):
    if confirming and (not all(content[field].strip() for field in ("title", "category", "summary", "applicability"))
        or not content["key_points"]):
        raise HTTPException(422, "请补齐文章标题、分类、知识结论、适用条件和核心知识点1")
    if confirming and content["warnings"]:
        raise HTTPException(422, "请先解决并清除待核验事项")
    points = content["key_points"]
    if len({point["id"] for point in points}) != len(points):
        raise HTTPException(422, "知识点标识不可重复")
    for index, point in enumerate(points):
        if any(duplicate_text(point["text"], previous["text"]) for previous in points[:index]):
            raise HTTPException(422, f"核心知识点{index + 1}与前面的知识点内容重复，请合并或修改")
    media = content.get("media", [])
    if len({item["id"] for item in media}) != len(media):
        raise HTTPException(422, "图片或视频不可重复添加")
    material = {source["marker"]: source["content"] for source in sources}
    for point in points:
        if not point["text"].strip() or not set(point["source_markers"]).issubset(material):
            raise HTTPException(422, "知识点必须关联有效来源标记")
        if point["source_excerpt"].strip() and not any(
            normalize(point["source_excerpt"]) in normalize(material[marker]) for marker in (point["source_markers"] or material)
        ):
            raise HTTPException(422, "知识点依据摘录必须来自所选脱敏材料")


def validate_question(payload, article):
    try:
        content = QuestionContent.model_validate(payload).model_dump()
    except ValidationError:
        raise HTTPException(422, "题目结构无效，请检查题型、选项、答案和必填字段") from None
    if not set(content["point_ids"]).issubset({point["id"] for point in article["key_points"]}):
        raise HTTPException(422, "题目关联的知识点不属于当前文章版本")
    if not normalize(content["source_excerpt"]) or normalize(content["source_excerpt"]) not in normalize(article_text(article)):
        raise HTTPException(422, "答案依据摘录必须来自绑定的文章版本")
    return content


def reading_article(content):
    return {key: content.get(key) for key in (
        "title", "category", "tags", "summary", "applicability", "method", "cautions", "example"
    )} | {"key_points": [{"text": point["text"]} for point in content["key_points"]], "media": content.get("media", [])}

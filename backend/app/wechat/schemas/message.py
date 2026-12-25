from typing import Dict, Optional, Union
from pydantic import BaseModel, field_validator


class SendMessageRequest(BaseModel):
    open_id: str
    content: str
    url: Optional[str] = None


class SendLinkMessageRequest(BaseModel):
    open_id: str
    title: str
    description: str
    url: str


class BroadcastMessageRequest(BaseModel):
    content: str


class TemplateMessageRequest(BaseModel):
    open_id: str
    template_id: str
    data: Dict[str, Dict[str, str]]
    miniprogram: Optional[Dict[str, str]] = None


class ApiResponse(BaseModel):
    code: int
    message: str


class LinkMessageRequest(BaseModel):
    content: str
    url: str


class TemplateMessageData(BaseModel):
    id: str
    data: Dict[str, Dict]
    url: str


class AtRequest(BaseModel):
    user_names: list[str]
    is_all: bool


class SendNotificationRequest(BaseModel):
    msg_type: str
    message_id: str
    link: Optional[LinkMessageRequest] = None
    template: Optional[TemplateMessageData] = None
    at: AtRequest

    @field_validator('link')
    @classmethod
    def validate_link(cls, v, info):
        msg_type = info.data.get('msg_type')
        if msg_type == 'link' and v is None:
            raise ValueError('msg_type为link时，link字段不能为空')
        return v

    @field_validator('template')
    @classmethod
    def validate_template(cls, v, info):
        msg_type = info.data.get('msg_type')
        if msg_type == 'template' and v is None:
            raise ValueError('msg_type为template时，template字段不能为空')
        return v


class RecipientResponse(BaseModel):
    user_name: str
    name: str = None
    status: str
    platform: str
    error_code: str = None
    error_message: str = None


class NotificationResponse(BaseModel):
    code: int
    message: str
    message_id: str
    data: dict
    timestamp: str


class WechatMessage(BaseModel):
    to_user_name: str
    from_user_name: str
    create_time: int
    msg_type: str


class WechatTextMessage(WechatMessage):
    content: str
    msg_id: str


class WechatEventMessage(WechatMessage):
    event: str
    event_key: str = None


# ---- 发布能力（草稿 + 发布）----

class DraftArticle(BaseModel):
    """单篇图文文章（多图文数组中的一项）。"""
    title: str
    content: str
    thumb_media_id: str
    author: str = ''
    digest: str = ''
    content_source_url: str = ''
    need_open_comment: int = 0
    only_fans_can_comment: int = 0


class CreateDraftRequest(BaseModel):
    """创建图文草稿请求。

    支持多图文（最多8篇），articles 数组。
    正文 content 中的图片 URL 必须先通过 upload_content_image 接口上传获取，
    外部图片 URL 会被微信过滤。
    """
    articles: list[DraftArticle]


class DraftResponse(BaseModel):
    code: int
    message: str
    media_id: str = ''


class SubmitPublishRequest(BaseModel):
    draft_media_id: str


class PublishResponse(BaseModel):
    code: int
    message: str
    publish_id: str = ''


class PublishStatusResponse(BaseModel):
    code: int
    message: str
    data: dict = {}


# ---- 课程发布概述生成 ----

class CourseStatsRequest(BaseModel):
    """按时间范围统计课程列表（updated_at 落在 [start_date, end_date] 内）。"""
    start_date: str  # YYYY-MM-DD
    end_date: str    # YYYY-MM-DD


class CourseStatsItem(BaseModel):
    id: str
    title: str
    category: str
    updated_at: str
    question_count: int = 0


class CourseStatsResult(BaseModel):
    code: int
    message: str
    data: dict = {}


class GenerateCourseSummaryRequest(BaseModel):
    """根据统计结果生成「课程发布概述」Markdown 文本。"""
    start_date: str
    end_date: str
    articles: list[CourseStatsItem] = []


class GenerateCourseSummaryResult(BaseModel):
    code: int
    message: str
    data: dict = {}
from fastapi import APIRouter, HTTPException, Request, Depends, UploadFile, File
from typing import Optional
from datetime import datetime, timedelta
from sqlalchemy import select, func
from app.wechat.schemas.message import (
    SendMessageRequest, BroadcastMessageRequest, TemplateMessageRequest,
    SendLinkMessageRequest, ApiResponse, SendNotificationRequest, NotificationResponse,
    CreateDraftRequest, DraftResponse, SubmitPublishRequest, PublishResponse,
    PublishStatusResponse, CourseStatsItem, GenerateCourseSummaryRequest,
)
from app.wechat.services.wechat_service import wechat_service
from app.wechat.services.permission_service import PermissionService
from app.wechat.api.dependencies import admin_auth
from app.services.user_service import user_service
from app.core.database import get_async_db
from app.models.learning import LearningArticle, LearningQuestion
import logging

logger = logging.getLogger(__name__)

router = APIRouter(tags=["消息管理"])


@router.post("/send_message", response_model=ApiResponse)
async def api_send_message(request: SendMessageRequest, credentials: Optional = admin_auth):
    try:
        logger.info(f"尝试给用户 {request.open_id} 发送消息")
        
        if wechat_service.send_message_to_user(request.open_id, request.content, request.url):
            return ApiResponse(code=200, message="消息推送成功")
        else:
            return ApiResponse(code=500, message="消息推送失败")
    except Exception as e:
        logger.error(f'API推送消息异常: {e}', exc_info=True)
        return ApiResponse(code=500, message="服务器内部错误")


@router.post("/broadcast_message", response_model=ApiResponse)
async def api_broadcast_message(request: BroadcastMessageRequest, credentials: Optional = admin_auth):
    try:
        logger.info(f"尝试发送广播消息")
        
        if wechat_service.broadcast_message(request.content):
            return ApiResponse(code=200, message="广播发送成功")
        else:
            return ApiResponse(code=500, message="广播发送失败")
    except Exception as e:
        logger.error(f'API广播消息异常: {e}', exc_info=True)
        return ApiResponse(code=500, message="服务器内部错误")


@router.post("/send_link_message", response_model=ApiResponse)
async def api_send_link_message(request: SendLinkMessageRequest, credentials: Optional = admin_auth):
    try:
        logger.info(f"尝试给用户 {request.open_id} 发送链接消息，标题: {request.title}")
        
        success, result = wechat_service.send_link_message_to_user(request.open_id, request.title, request.description, request.url)
        if success:
            return ApiResponse(code=200, message="链接消息推送成功")
        else:
            logger.info(f'尝试给用户 {request.open_id} 发送链接消息，失败: {result}')
            return ApiResponse(code=500, message=result)
    except Exception as e:
        logger.error(f'API推送链接消息异常: {e}', exc_info=True)
        return ApiResponse(code=500, message=str(e))


async def send_notification_core(payload: dict, token: str = None):
    try:
        import asyncio
        from datetime import datetime
        
        request = SendNotificationRequest(**payload)
        
        logger.info(token)
        
        users = await PermissionService.get_user_list(None, token)
        
        users_dict = {}
        for user in users:
            users_dict[user['username']] = {
                'username': user['username'],
                'name': user['name'],
                'id': user['id']
            }
        
        logger.info(f"尝试发送通知，消息ID: {request.message_id}, 目标用户数: {len(request.at.user_names)}")
        
        async def send_to_user(user_name):
            try:
                title = "通知消息"
                
                # users_dict 仅含 user_service.get_user_list 默认分页(limit=100)内的用户，
                # 命中失败时按 username 查库取真实 id，避免把 username（形如 wechat_xxx）
                # 误当 open_id 推给微信触发 errcode 40003 invalid openid。
                user_info = users_dict.get(user_name)
                if not user_info:
                    user_detail = user_service.get_user_detail(user_name)
                    if user_detail:
                        user_info = {
                            'username': user_detail['username'],
                            'name': user_detail.get('name') or user_name,
                            'id': user_detail['id'],
                        }
                        # 缓存到 users_dict，本次发送后续 .get(user_name) 均可命中真实 name
                        users_dict[user_name] = user_info
                if not user_info or not user_info.get('id'):
                    logger.warning(f'用户 {user_name} 未找到或缺少有效 id，跳过微信推送')
                    return {
                        "name": user_name,
                        "user_name": user_name,
                        "status": "failed",
                        "platform": "wechat",
                        "error_code": "NO_OPEN_ID",
                        "error_message": f'用户 {user_name} 未绑定微信，无法推送'
                    }
                open_id = user_info['id']

                if request.msg_type == "link":
                    description = request.link.content
                    url = request.link.url
                    success, result = wechat_service.send_link_message_to_user(open_id, title, description, url)
                elif request.msg_type == "template":
                    template_data = request.template.data
                    url = request.template.url
                    template_id = request.template.id
                    print(request.template)
                    success, result = wechat_service.send_template_message(open_id, template_data, url, template_id)
                else:
                    logger.error(f'发送消息给用户 {users_dict.get(user_name, {"name": user_name})["name"]} 未知消息类型: {request.msg_type}')
                    return {
                        "name": users_dict.get(user_name, {"name": user_name})["name"],
                        "user_name": user_name,
                        "status": "failed",
                        "platform": "wechat",
                        "error_code": "UNKNOWN_MSG_TYPE",
                        "error_message": f'发送消息给用户 {users_dict.get(user_name, {"name": user_name})["name"]} 未知消息类型,请联系管理员'
                    }
                if success:
                    logger.info(f'发送消息给用户 {users_dict.get(user_name, {"name": user_name})["name"]} 消息类型: {request.msg_type}')
                    return {
                        "name": users_dict.get(user_name, {"name": user_name})["name"],
                        "user_name": user_name,
                        "status": "delivered",
                        "platform": "wechat"
                    }
                else:
                    err_code = result.get('errcode', 0)
                    if err_code in (45047, 45015):
                        name = users_dict.get(user_name, {"name": user_name})["name"]
                        err_map = {
                            45047: f"客服接口下行条数超过上限,请主动联系 {name} 处理(也可让其在服务号聊天窗口激活交互)",
                            45015: f"回复时间超过限制,请主动联系 {name} 处理(也可让其在服务号聊天窗口激活交互)",
                            40001: f"服务主体异常，请联系管理员",
                            40003: f"不合法的 OpenID，请联系管理员",
                            40008: f"不合法的消息类型，请联系管理员",
                            40013: f"不合法的 AppID，请联系管理员",
                            40036: f"不合法的 template_id 长度，请联系管理员",
                            40037: f"不合法的 template_id，请联系管理员",
                            40039: f"不合法的 URL 长度，请联系管理员",
                            40249: f"禁止发送营销内容，请联系管理员",
                            43116: f"模板被限制下发，请联系管理员",
                            47003: f"参数格式错误，请联系管理员"
                        }
                        error_message = err_map.get(err_code, "未知错误")
                    else:
                        error_message = result.get("errmsg", '未知错误')

                    logger.info(f"尝试给用户 {user_name} 发送消息结果: {result}")
                    return {
                        "name": users_dict.get(user_name, {"name": user_name})["name"],
                        "user_name": user_name,
                        "status": "failed",
                        "platform": "wechat",
                        "error_code": "SEND_FAILED",
                        # 原始微信错误码：调用方据此区分「限流可重试」与「配置/绑定类不可重试」
                        "errcode": err_code,
                        "error_message": error_message
                    }
            except Exception as e:
                logger.error(f'发送消息给用户 {users_dict.get(user_name, {"name": user_name})["name"]} 异常: {e}')
                return {
                    "name": users_dict.get(user_name, {"name": user_name})["name"],
                    "user_name": user_name,
                    "status": "failed",
                    "platform": "wechat",
                    "error_code": "EXCEPTION",
                    "error_message": f'发送消息给用户 {users_dict.get(user_name, {"name": user_name})["name"]} 异常,请联系管理员'
                }
        
        tasks = [send_to_user(user_name) for user_name in request.at.user_names]
        recipients = await asyncio.gather(*tasks)
        
        success_count = sum(1 for r in recipients if r['status'] == 'delivered')
        total_count = len(recipients)
        
        if success_count == total_count:
            status = "success"
            code = 200
            message = "所有消息发送成功"
        elif success_count > 0:
            status = "partial"
            code = 206
            message = "部分消息发送失败"
        else:
            status = "failed"
            code = 500
            message = "所有消息发送失败"
        
        response = NotificationResponse(
            code=code,
            message=message,
            message_id=request.message_id,
            data={
                "status": status,
                "send_time": datetime.now().isoformat(),
                "recipients": recipients
            },
            timestamp=datetime.now().isoformat()
        )
        
        return response.dict()
    except Exception as e:
        logger.error(f'发送通知异常: {e}', exc_info=True)
        from datetime import datetime
        return NotificationResponse(
            code=500,
            message=str(e),
            message_id=payload.get('message_id', ""),
            data={
                "status": "failed",
                "send_time": datetime.now().isoformat(),
                "recipients": []
            },
            timestamp=datetime.now().isoformat()
        ).dict()


@router.post("/webnotify", response_model=NotificationResponse)
async def api_send_notification(request: SendNotificationRequest, request_obj: Request, credentials: Optional = admin_auth):
    token = request_obj.headers.get("Authorization", "").replace("Bearer ", "")
    result = await send_notification_core(request.dict(), token)
    return NotificationResponse(**result)


# ---- 发布能力接口 ----

@router.post("/upload-cover")
async def api_upload_cover(file: UploadFile = File(...), credentials: Optional = admin_auth):
    """上传封面图为微信永久素材，返回 thumb_media_id。

    前端选图后直接上传，免去手动到公众平台后台复制 media_id。
    图片格式 jpg/png，大小 ≤ 10MB（微信限制）。
    """
    try:
        image_bytes = await file.read()
        if not image_bytes:
            return DraftResponse(code=400, message="文件内容为空")
        # 本地前置校验：大小限制（微信永久素材图片 ≤10MB）
        if len(image_bytes) > 10 * 1024 * 1024:
            return DraftResponse(code=400, message="封面图不能超过10MB")

        filename = file.filename or "cover.jpg"
        media_id = wechat_service.upload_permanent_image(image_bytes, filename)
        if media_id:
            logger.info(f"封面图上传成功: {filename}, media_id={media_id[:30]}...")
            return DraftResponse(code=200, message="封面图上传成功", media_id=media_id)
        else:
            return DraftResponse(code=500, message="封面图上传失败，请检查日志")
    except Exception as e:
        logger.error(f'API上传封面图异常: {e}', exc_info=True)
        return DraftResponse(code=500, message=str(e))


@router.post("/upload-content-image")
async def api_upload_content_image(file: UploadFile = File(...), credentials: Optional = admin_auth):
    """上传正文内嵌图片，返回微信域内 URL。

    草稿 content 中的图片 URL 必须来自此接口，外部图片 URL 会被微信过滤。
    图片大小 ≤ 1MB（微信限制）。
    """
    try:
        image_bytes = await file.read()
        if not image_bytes:
            return PublishStatusResponse(code=400, message="文件内容为空")
        # 本地前置校验：大小限制（微信 uploadimg 接口 ≤1MB）
        if len(image_bytes) > 1024 * 1024:
            return PublishStatusResponse(code=400, message="正文图片不能超过1MB")

        filename = file.filename or "content.jpg"
        img_url = wechat_service.upload_content_image(image_bytes, filename)
        if img_url:
            logger.info(f"正文图片上传成功: {filename}, url={img_url[:60]}...")
            return PublishStatusResponse(code=200, message="正文图片上传成功", data={"url": img_url})
        else:
            return PublishStatusResponse(code=500, message="正文图片上传失败，请检查日志")
    except Exception as e:
        logger.error(f'API上传正文图片异常: {e}', exc_info=True)
        return PublishStatusResponse(code=500, message=str(e))


@router.post("/draft/create", response_model=DraftResponse)
async def api_create_draft(request: CreateDraftRequest, credentials: Optional = admin_auth):
    """创建图文草稿到草稿箱，支持多图文（最多8篇）。

    流程：先调 upload-content-image 上传正文图片 → 用返回的 URL 拼正文 HTML →
    再调 upload-cover 上传每篇封面 → 用返回的 thumb_media_id 调本接口。
    """
    try:
        # 限制最多8篇（微信多图文上限）
        if len(request.articles) > 8:
            return DraftResponse(code=400, message="最多支持8篇图文")
        if len(request.articles) == 0:
            return DraftResponse(code=400, message="至少需要1篇图文")

        # 组装 articles 列表
        articles = []
        for art in request.articles:
            articles.append({
                'title': art.title,
                'content': art.content,
                'thumb_media_id': art.thumb_media_id,
                'author': art.author,
                'digest': art.digest,
                'content_source_url': art.content_source_url,
                'need_open_comment': art.need_open_comment,
                'only_fans_can_comment': art.only_fans_can_comment,
            })

        media_id = wechat_service.create_draft(articles)
        if media_id:
            logger.info(f"草稿创建成功: {len(articles)}篇, media_id={media_id[:30]}...")
            return DraftResponse(code=200, message=f"草稿创建成功（{len(articles)}篇）", media_id=media_id)
        else:
            return DraftResponse(code=500, message="草稿创建失败，请检查日志")
    except Exception as e:
        logger.error(f'API创建草稿异常: {e}', exc_info=True)
        return DraftResponse(code=500, message=str(e))


@router.post("/publish/submit", response_model=PublishResponse)
async def api_submit_publish(request: SubmitPublishRequest, credentials: Optional = admin_auth):
    """提交草稿发布（异步操作）。

    submit 成功仅代表受理，需轮询 /publish/status 查询最终结果。
    发布后草稿将从草稿箱自动移除。
    """
    try:
        publish_id = wechat_service.submit_publish(request.draft_media_id)
        if publish_id:
            logger.info(f"发布提交成功: publish_id={publish_id}")
            return PublishResponse(code=200, message="发布提交成功", publish_id=publish_id)
        else:
            return PublishResponse(code=500, message="发布提交失败，请检查日志")
    except Exception as e:
        logger.error(f'API提交发布异常: {e}', exc_info=True)
        return PublishResponse(code=500, message=str(e))


@router.get("/publish/status/{publish_id}", response_model=PublishStatusResponse)
async def api_query_publish_status(publish_id: str, credentials: Optional = admin_auth):
    """查询发布任务状态。

    publish_status: 0=成功, 1=发布中, 2=原创校验失败, 3=失败
    发布成功后 data 中包含 article_detail（含 article_id、页面链接等）。
    """
    try:
        result = wechat_service.query_publish_status(publish_id)
        if result and 'publish_status' in result:
            return PublishStatusResponse(code=200, message="查询成功", data=result)
        else:
            return PublishStatusResponse(code=500, message="查询发布状态失败", data=result or {})
    except Exception as e:
        logger.error(f'API查询发布状态异常: {e}', exc_info=True)
        return PublishStatusResponse(code=500, message=str(e))


@router.get("/published/list")
async def api_get_published_list(offset: int = 0, count: int = 10, no_content: int = 1, credentials: Optional = admin_auth):
    """获取已成功发布的消息列表。

    Args:
        offset: 偏移位置，0 表示从第一个开始
        count: 返回数量，1~20
        no_content: 1=不返回 content 字段（列表轻量），0=返回完整内容
    """
    try:
        if count < 1 or count > 20:
            return PublishStatusResponse(code=400, message="count 取值范围为 1~20")
        result = wechat_service.get_published_articles(offset, count, no_content)
        if result and 'item' in result:
            return PublishStatusResponse(code=200, message="查询成功", data=result)
        else:
            return PublishStatusResponse(code=500, message="查询已发布文章失败", data=result or {})
    except Exception as e:
        logger.error(f'API查询已发布文章列表异常: {e}', exc_info=True)
        return PublishStatusResponse(code=500, message=str(e))


# ---- 课程发布概述生成 ----

@router.get("/course-stats")
async def api_course_stats(
    start_date: str,
    end_date: str,
    db=Depends(get_async_db),
    credentials: Optional = admin_auth,
):
    """按时间范围（updated_at）统计已发布课程列表，附带每篇题目数。

    用于「一键生成课程发布概述」前的预统计。
    时间参数格式 YYYY-MM-DD，end_date 自动包含当天 23:59:59。
    """
    try:
        try:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")
            end_dt = datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1) - timedelta(seconds=1)
        except ValueError:
            return PublishStatusResponse(code=400, message="日期格式应为 YYYY-MM-DD")

        # 已发布且 enabled 的文章
        article_rows = (await db.execute(
            select(LearningArticle).where(
                LearningArticle.deleted_at.is_(None),
                LearningArticle.enabled.is_(True),
                LearningArticle.active_version > 0,
                LearningArticle.updated_at >= start_dt,
                LearningArticle.updated_at <= end_dt,
            ).order_by(LearningArticle.updated_at.desc())
        )).scalars().all()

        article_ids = [a.id for a in article_rows]
        # 每篇题目数（approved + enabled）
        q_rows = (await db.execute(
            select(
                LearningQuestion.article_id,
                func.count(LearningQuestion.id).label("q_count"),
            ).where(
                LearningQuestion.article_id.in_(article_ids),
                LearningQuestion.review_status == "approved",
                LearningQuestion.enabled.is_(True),
            ).group_by(LearningQuestion.article_id)
        )).all() if article_ids else []
        q_map = {row.article_id: row.q_count for row in q_rows}

        items = [
            {
                "id": a.id,
                "title": a.title,
                "category": a.category,
                "updated_at": a.updated_at.strftime("%Y-%m-%d %H:%M") if a.updated_at else "",
                "question_count": q_map.get(a.id, 0),
            }
            for a in article_rows
        ]
        total_questions = sum(item["question_count"] for item in items)

        return PublishStatusResponse(
            code=200,
            message="查询成功",
            data={
                "items": items,
                "total_count": len(items),
                "total_questions": total_questions,
                "start_date": start_date,
                "end_date": end_date,
            },
        )
    except Exception as e:
        logger.error(f'API课程统计异常: {e}', exc_info=True)
        return PublishStatusResponse(code=500, message=str(e))


@router.post("/course-summary/generate")
async def api_generate_course_summary(
    body: GenerateCourseSummaryRequest,
    credentials: Optional = admin_auth,
):
    """根据统计出的课程列表，生成「课程发布概述」Markdown 文本。

    前端拿到返回的 markdown 后，可直接预览，或一键填入编辑器作为正文。
    """
    try:
        if not body.articles:
            return PublishStatusResponse(code=400, message="课程列表为空，无法生成概述")

        total_count = len(body.articles)
        total_questions = sum(a.question_count for a in body.articles)

        # 按分类聚合
        category_map: dict[str, list[CourseStatsItem]] = {}
        for a in body.articles:
            category_map.setdefault(a.category or "未分类", []).append(a)

        # ---- 组装 Markdown ----
        lines: list[str] = []
        lines.append(f"# 课程发布概述（{body.start_date} ~ {body.end_date}）")
        lines.append("")
        lines.append(f"本期共发布 **{total_count}** 门课程，配套题目 **{total_questions}** 道。")
        lines.append("")

        # 概览表
        lines.append("## 一、整体概览")
        lines.append("")
        lines.append("| 指标 | 数值 |")
        lines.append("|------|------|")
        lines.append(f"| 课程数量 | {total_count} |")
        lines.append(f"| 题目总数 | {total_questions} |")
        lines.append(f"| 涉及分类 | {len(category_map)} |")
        lines.append("")

        # 分类明细
        lines.append("## 二、分类明细")
        lines.append("")
        for cat, items in category_map.items():
            cat_questions = sum(i.question_count for i in items)
            lines.append(f"### {cat}（{len(items)}门 / {cat_questions}题）")
            lines.append("")
            lines.append("| 课程名称 | 题目数 | 更新时间 |")
            lines.append("|----------|--------|----------|")
            for it in items:
                lines.append(f"| {it.title} | {it.question_count} | {it.updated_at} |")
            lines.append("")

        # 结束语
        lines.append("## 三、学习建议")
        lines.append("")
        lines.append("1. 优先完成高优先级课程，配合每节配套题目巩固知识点。")
        lines.append("2. 错题会自动进入错题本，建议每周回顾一次。")
        lines.append("3. 如有疑问或建议，请在学习中心反馈。")
        lines.append("")
        lines.append(f"—— 系统自动生成于 {datetime.now().strftime('%Y-%m-%d %H:%M')}")

        markdown = "\n".join(lines)
        # 摘要：取前 100 字
        digest = markdown.replace("#", "").replace("*", "").replace("|", " ").strip()
        digest = digest[:120] + ("…" if len(digest) > 120 else "")

        title = f"课程发布概述（{body.start_date}~{body.end_date}）"
        if len(title) > 32:
            title = title[:32]

        return PublishStatusResponse(
            code=200,
            message="生成成功",
            data={
                "title": title,
                "digest": digest,
                "content_markdown": markdown,
                "total_count": total_count,
                "total_questions": total_questions,
            },
        )
    except Exception as e:
        logger.error(f'API生成课程概述异常: {e}', exc_info=True)
        return PublishStatusResponse(code=500, message=str(e))
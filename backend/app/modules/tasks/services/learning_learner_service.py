"""学习中心做题人端服务——只读 + 答题 + 进度统计。

只允许登录用户访问（不要求 PERM_LEARNING），
且只能看到 enabled + active_version>0 的文章和 approved + enabled 的题目。
答题写入 learning_answers 表用于进度追踪。
"""
import re
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import and_, case, func, select

from app.models.identity import UserDB
from app.models.learning import (
    LearningAnswer, LearningArticle, LearningArticleVersion, LearningQuestion, LearningWrongBook,
)
from app.modules.admin.services.learning_content import reading_article
from app.modules.admin.services.learning_service import grade_and_record_answer


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _actor_id(actor) -> str:
    return str(actor.get("id") or actor.get("username") or "")


DIFFICULTY_ORDER = {"easy": 0, "medium": 1, "hard": 2}


def _question_difficulty(payload) -> int:
    """题目的难度排序权重：easy(0) → medium(1) → hard(2)，未知值按 medium。"""
    value = str((payload or {}).get("difficulty") or "medium").lower()
    return DIFFICULTY_ORDER.get(value, 1)


def _article_sequence(title: str) -> int:
    """标题中的知识点序号（如「要点(2)」），没有序号时排在有序列号之后。"""
    match = re.search(r"[(（](\d+)[)）]", title or "")
    return int(match.group(1)) if match else 999


async def _article_difficulty_scores(db, article_ids):
    """按已审核且启用的当前版本题目平均难度给知识点文章打分。"""
    if not article_ids:
        return {}
    rows = (await db.execute(
        select(LearningQuestion.article_id, LearningQuestion.payload)
        .join(LearningArticle, LearningQuestion.article_id == LearningArticle.id)
        .where(
            LearningQuestion.article_id.in_(article_ids),
            LearningQuestion.article_version == LearningArticle.active_version,
            LearningQuestion.review_status == "approved",
            LearningQuestion.enabled.is_(True),
        )
    )).all()
    buckets = {}
    for article_id, payload in rows:
        buckets.setdefault(article_id, []).append(_question_difficulty(payload))
    return {article_id: sum(values) / len(values) for article_id, values in buckets.items()}


def _published_articles():
    return select(LearningArticle).where(
        LearningArticle.deleted_at.is_(None), LearningArticle.enabled.is_(True), LearningArticle.active_version > 0,
    )


def _enabled_questions():
    return select(LearningQuestion).where(
        LearningQuestion.review_status == "approved", LearningQuestion.enabled.is_(True),
    )


def _course_questions(article):
    return _enabled_questions().where(
        LearningQuestion.article_id == article.id,
        LearningQuestion.article_version == article.active_version,
    )


def _course_answers(user_id, article):
    return select(LearningAnswer).where(
        LearningAnswer.user_id == user_id,
        LearningAnswer.article_id == article.id,
        LearningAnswer.article_version == article.active_version,
    )


async def _course_counts(db, user_id, article_ids):
    if not article_ids:
        return {}

    questions = (
        _enabled_questions().with_only_columns(
            LearningQuestion.id.label("id"), LearningQuestion.article_id, LearningQuestion.article_version,
        ).join(LearningArticle, LearningQuestion.article_id == LearningArticle.id)
        .where(
            LearningQuestion.article_id.in_(article_ids),
            LearningQuestion.article_version == LearningArticle.active_version,
        ).cte("active_questions")
    )
    last_answers = (
        select(
            LearningAnswer.question_id, LearningAnswer.is_correct,
            func.row_number().over(
                partition_by=LearningAnswer.question_id,
                order_by=(LearningAnswer.created_at.desc(), LearningAnswer.id.desc()),
            ).label("attempt_rank"),
        ).join(questions, and_(
            LearningAnswer.question_id == questions.c.id,
            LearningAnswer.article_id == questions.c.article_id,
            LearningAnswer.article_version == questions.c.article_version,
        )).where(LearningAnswer.user_id == user_id).cte("latest_answers")
    )
    rows = (await db.execute(
        select(
            questions.c.article_id,
            func.count(questions.c.id).label("total"),
            func.count(last_answers.c.question_id).label("answered"),
            func.count(case((last_answers.c.is_correct.is_(True), 1))).label("correct"),
        ).outerjoin(last_answers, and_(
            last_answers.c.question_id == questions.c.id, last_answers.c.attempt_rank == 1,
        )).group_by(questions.c.article_id)
    )).all()
    return {row.article_id: (row.total, row.answered, row.correct) for row in rows}


async def list_articles(db, actor, keyword: str = "", page: int = 1):
    """获取启用文章列表，每条附带当前用户的答题进度。"""
    query = _published_articles()
    if keyword.strip():
        query = query.where(LearningArticle.title.contains(keyword.strip(), autoescape=True))

    articles = list((await db.execute(
        query.order_by(LearningArticle.created_at.asc(), LearningArticle.id.asc())
    )).scalars().all())
    scores = await _article_difficulty_scores(db, [article.id for article in articles])
    # 知识点文章按题目平均难度从易到难排列；同难度按创建时间稳定排序。
    articles.sort(key=lambda article: (
        scores.get(article.id, 2.0), _article_sequence(article.title), article.created_at, article.id,
    ))
    total = len(articles)
    articles = articles[(page - 1) * 20: page * 20]

    counts = await _course_counts(db, _actor_id(actor), [article.id for article in articles])
    items = []
    for art in articles:
        question_count, answered, correct = counts.get(art.id, (0, 0, 0))
        items.append({
            "id": art.id,
            "title": art.title,
            "category": art.category,
            "summary": (art.draft or {}).get("summary", "") if art.draft else "",
            "active_version": art.active_version,
            "updated_at": art.updated_at.isoformat(),
            "total_count": question_count,
            "answered_count": answered,
            "correct_count": correct,
            "completed": question_count > 0 and answered == question_count,
        })
    return {"total": total, "items": items}


async def get_article(db, actor, article_id: str):
    """获取单篇文章详情 + 题目列表（做题人视角，脱敏）。"""
    user_id = _actor_id(actor)
    article = (await db.execute(
        _published_articles().where(LearningArticle.id == article_id)
    )).scalar_one_or_none()
    if not article:
        raise HTTPException(404, "知识点文章不存在或尚未发布")

    version_row = (await db.execute(
        select(LearningArticleVersion).where(
            LearningArticleVersion.article_id == article.id,
            LearningArticleVersion.version == article.active_version,
        )
    )).scalar_one_or_none()
    if not version_row:
        raise HTTPException(422, "文章版本数据异常")

    questions = list((await db.execute(
        _course_questions(article).order_by(LearningQuestion.created_at, LearningQuestion.id)
    )).scalars().all())
    # 同一知识点内题目按难度易 → 中 → 难排序，同难度保持原创建顺序。
    questions.sort(key=lambda item: (_question_difficulty(item.payload), item.created_at, item.id))

    answers = (await db.execute(
        _course_answers(user_id, article)
        .where(LearningAnswer.question_id.in_([question.id for question in questions]))
        .order_by(LearningAnswer.created_at, LearningAnswer.id)
    )).scalars().all()
    answer_map = {answer.question_id: {
        "question_id": answer.question_id,
        "answers": answer.answers,
        "is_correct": answer.is_correct,
        "created_at": answer.created_at.isoformat(),
    } for answer in answers}

    return {
        "article": {
            "id": article.id,
            "title": article.title,
            "category": article.category,
            "active_version": article.active_version,
            "content": reading_article(version_row.snapshot["content"]),
        },
        "questions": [
            {
                "id": q.id,
                "question_type": q.payload["question_type"],
                "stem": q.payload["stem"],
                "options": q.payload["options"],
                "has_answer": q.id in answer_map,
            }
            for q in questions
        ],
        "answers": list(answer_map.values()),
    }


async def submit_answer(db, actor, article_id: str, question_id: str, answers: list[str]):
    """Score a published question and update the learner's progress."""
    article = (await db.execute(
        _published_articles().where(LearningArticle.id == article_id).with_for_update()
    )).scalar_one_or_none()
    if article is None:
        raise HTTPException(404, "知识点文章不存在或尚未发布")

    question = (await db.execute(
        _course_questions(article).where(LearningQuestion.id == question_id).with_for_update()
    )).scalar_one_or_none()
    if question is None:
        raise HTTPException(404, "题目不存在或尚未启用")

    user_id = _actor_id(actor)
    # Earlier deployments can enforce one stored answer per learner and question version.
    current_answer = (await db.execute(
        _course_answers(user_id, article).where(LearningAnswer.question_id == question_id)
        .order_by(LearningAnswer.created_at.desc(), LearningAnswer.id.desc()).limit(1).with_for_update()
    )).scalar_one_or_none()
    return await grade_and_record_answer(db, user_id, article, question, answers, current_answer=current_answer)


async def get_progress(db, actor):
    """当前用户的整体学习进度统计。"""
    article_ids = (await db.execute(_published_articles().with_only_columns(LearningArticle.id))).scalars().all()
    counts = (await _course_counts(db, _actor_id(actor), article_ids)).values()
    return {
        "total_articles": len(article_ids),
        "completed_articles": sum(total > 0 and answered == total for total, answered, _ in counts),
        "total_questions": sum(total for total, _, _ in counts),
        "answered_questions": sum(answered for _, answered, _ in counts),
        "correct_questions": sum(correct for _, _, correct in counts),
    }


async def question_count(db, actor):
    article_ids = (await db.execute(_published_articles().with_only_columns(LearningArticle.id))).scalars().all()
    counts = await _course_counts(db, _actor_id(actor), article_ids)
    return {"count": sum(total - answered for total, answered, _ in counts.values())}


async def list_leaderboard(db, page: int):
    """Rank learners by the first time they had answered every currently available question."""
    articles = _published_articles().with_only_columns(LearningArticle.id, LearningArticle.active_version).subquery()
    questions = _enabled_questions().with_only_columns(
        LearningQuestion.id, LearningQuestion.article_id, LearningQuestion.article_version,
    ).join(articles, and_(
        LearningQuestion.article_id == articles.c.id,
        LearningQuestion.article_version == articles.c.active_version,
    )).cte("leaderboard_questions")
    first_answers = select(
        LearningAnswer.user_id,
        func.min(func.coalesce(LearningAnswer.first_answered_at, LearningAnswer.created_at)).label("first_answered_at"),
    ).join(questions, and_(
        LearningAnswer.question_id == questions.c.id,
        LearningAnswer.article_id == questions.c.article_id,
        LearningAnswer.article_version == questions.c.article_version,
    )).group_by(LearningAnswer.user_id, LearningAnswer.question_id).subquery()
    completed = select(
        first_answers.c.user_id,
        func.max(first_answers.c.first_answered_at).label("completed_at"),
    ).group_by(first_answers.c.user_id).having(
        func.count() == select(func.count()).select_from(questions).scalar_subquery(),
    ).subquery()

    page_size = 50
    offset = (page - 1) * page_size
    rows = (await db.execute(
        select(UserDB.name, completed.c.completed_at)
        .join(completed, UserDB.id == completed.c.user_id)
        .order_by(completed.c.completed_at, completed.c.user_id)
        .offset(offset).limit(page_size + 1)
    )).all()
    return {
        "items": [
            {"rank": rank, "name": (row.name or "").strip() or "未设置姓名",
             "completed_at": row.completed_at.isoformat() + "Z"}
            for rank, row in enumerate(rows[:page_size], start=offset + 1)
        ],
        "has_next": len(rows) > page_size,
    }


def _visible_wrongbook(user_id):
    return select(LearningWrongBook).join(LearningArticle, LearningArticle.id == LearningWrongBook.article_id).where(
        LearningWrongBook.user_id == user_id, LearningArticle.deleted_at.is_(None),
    )


async def list_wrongbook(db, actor, status: str = ""):
    """获取用户错题本列表。

    默认返回全部；status 可过滤：
      - '' 空 → 全部
      - wrong → 未掌握
      - mastered → 已掌握
      - skipped → 跳过
    """
    user_id = _actor_id(actor)
    query = _visible_wrongbook(user_id)
    if status.strip():
        query = query.where(LearningWrongBook.status == status.strip())
    query = query.order_by(
        LearningWrongBook.status,   # 未掌握排前面
        LearningWrongBook.last_wrong_at.desc(),
    )
    rows = (await db.execute(query)).scalars().all()

    # 附带文章标题
    article_ids = list({r.article_id for r in rows})
    article_map = {}
    if article_ids:
        arts = (await db.execute(
            select(LearningArticle.id, LearningArticle.title, LearningArticle.category)
            .where(LearningArticle.id.in_(article_ids))
        )).all()
        article_map = {a.id: {"title": a.title, "category": a.category} for a in arts}

    # 统计
    counts = (await db.execute(
        _visible_wrongbook(user_id).with_only_columns(
            LearningWrongBook.status,
            func.count().label("cnt"),
        )
        .group_by(LearningWrongBook.status)
    )).all()
    count_map = {row.status: row.cnt for row in counts}

    items = []
    for r in rows:
        art = article_map.get(r.article_id, {})
        items.append({
            "id": r.id,
            "article_id": r.article_id,
            "article_title": art.get("title", ""),
            "article_category": art.get("category", ""),
            "article_version": r.article_version,
            "question_id": r.question_id,
            "question": r.question_payload_snapshot,
            "status": r.status,
            "wrong_count": r.wrong_count,
            "mastered_at": r.mastered_at.isoformat() if r.mastered_at else None,
            "last_wrong_at": r.last_wrong_at.isoformat(),
        })

    return {
        "items": items,
        "summary": {
            "total": sum(count_map.values()),
            "wrong": count_map.get("wrong", 0),
            "mastered": count_map.get("mastered", 0),
            "skipped": count_map.get("skipped", 0),
        },
    }


async def set_wrongbook_status(db, actor, wrongbook_id: str, status: str):
    """用户手动标记错题状态：skipped / mastered / wrong。"""
    user_id = _actor_id(actor)
    if status not in ("wrong", "mastered", "skipped"):
        raise HTTPException(422, "无效的错题状态")
    row = (await db.execute(
        _visible_wrongbook(user_id).where(LearningWrongBook.id == wrongbook_id)
    )).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "错题记录不存在")
    row.status = status
    row.updated_at = utcnow()
    if status == "mastered" and row.mastered_at is None:
        row.mastered_at = utcnow()
    await db.commit()
    return {"id": row.id, "status": row.status}

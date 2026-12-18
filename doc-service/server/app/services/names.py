from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.infra.models import User

DIRECTORY: dict[str, str] = {
    "wuyanqing": "吴彦清",
    "xiazelong": "夏泽龙",
    "xuhaonan": "徐浩南",
    "tianshuzheng": "田树政",
    "hujiannan": "胡健楠",
    "jiashuang": "贾爽",
    "qiziqian": "齐子谦",
    "wangzhuo": "王卓",
    "wanghaibo": "汪海波",
    "chenlianxin": "陈连鑫",
    "liuqingyuan": "刘青源",
    "zhangwenxin": "张文星",
    "wujiaxiu": "吴佳秀",
    "lihongwei": "李宏威",
    "jiangqinyang": "姜钦阳",
    "zhangjunlei": "张俊磊",
    "zhushanshan": "朱姗姗",
    "luohao": "罗昊",
    "maomengqing": "毛梦晴",
    "zhanghuili": "张会丽",
    "genghongxiu": "耿洪秀",
    "baiyongqi": "白永奇",
    "donghualai": "董华来",
}


def label(username: str | None, stored: str | None = None) -> str:
    s = (stored or "").strip()
    if s:
        return s
    u = (username or "").strip()
    return DIRECTORY.get(u, u)


def allocate_unique_name(base: str, taken: set[str]) -> str:
    """重名从 2 起递增。张三还在时，下一个是张三2，再下一个是张三3。"""
    name = (base or "").strip()
    if not name or name not in taken:
        return name
    n = 2
    while f"{name}{n}" in taken:
        n += 1
    return f"{name}{n}"


def taken_labels(db: Session, exclude: str | None = None) -> set[str]:
    """别人当前页面上的名字。没填显示名时，目录里的姓名也算。"""
    taken: set[str] = set()
    for row in db.scalars(select(User)):
        if exclude and row.username == exclude:
            continue
        shown = label(row.username, row.display_name)
        if shown:
            taken.add(shown)
    return taken


def map_db(db: Session) -> dict[str, str]:
    out = dict(DIRECTORY)
    for u in db.scalars(select(User)):
        out[u.username] = label(u.username, u.display_name)
    return out

import re

from fastapi import HTTPException


ORS_PREFIX = "ors:"
MANUAL_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")


def version_product(version_id: str) -> str:
    return "ors" if version_id.lower().startswith(ORS_PREFIX) else "usp"


def display_version_id(version_id: str) -> str:
    return version_id[len(ORS_PREFIX):] if version_product(version_id) == "ors" else version_id


def ors_version_key(version_id: str) -> str:
    if not MANUAL_VERSION.fullmatch(version_id) or ".." in version_id:
        raise HTTPException(422, detail="ORS 版本号须以字母或数字开头，仅包含字母、数字、点、下划线和连字符，最长 96 位，不允许连续点")
    return ORS_PREFIX + version_id

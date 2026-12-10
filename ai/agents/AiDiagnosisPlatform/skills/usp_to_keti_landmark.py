"""USP 地图 JSON → 科钛车端二维码地图 landmark.json。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import uuid
from typing import Any

from ai.config import get_ai_config
from ai.core.minio_client import minio_client

from .base import Artifact, Skill, SkillContext, SkillError, SkillResult

MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_MAPS = 1000
MAX_POINTS = 100_000
_ARTIFACT_PREFIX = "artifacts/qr_map"


def _is_number(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _to_qr_id(value: object, location: str) -> int | float:
    if isinstance(value, bool):
        raise SkillError(f"{location}.qrCodeId 不能是布尔值")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SkillError(f"{location}.qrCodeId 必须是有限数字")
        return int(value) if value.is_integer() else value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise SkillError(f"{location}.qrCodeId 不能为空")
        try:
            if re.fullmatch(r"[+-]?\d+", text):
                return int(text)
            number = float(text)
        except ValueError as exc:
            raise SkillError(f"{location}.qrCodeId 不是有效数字：{value!r}") from exc
        if not math.isfinite(number):
            raise SkillError(f"{location}.qrCodeId 必须是有限数字")
        return int(number) if number.is_integer() else number
    raise SkillError(f"{location}.qrCodeId 必须是数字或数字字符串")


def convert_usp_map_to_landmark(source: object) -> tuple[dict[str, Any], int]:
    if not isinstance(source, dict):
        raise SkillError("输入文件顶层必须是 JSON 对象")
    maps = source.get("maps")
    if not isinstance(maps, list) or not maps:
        raise SkillError("maps 必须是非空数组")
    if len(maps) > MAX_MAPS:
        raise SkillError(f"地图单元数量不能超过 {MAX_MAPS}")

    landmarks: list[dict[str, Any]] = []
    seen_ids: set[int | float] = set()
    for map_index, map_item in enumerate(maps):
        if not isinstance(map_item, dict):
            raise SkillError(f"maps[{map_index}] 必须是对象")
        content = map_item.get("content")
        if not isinstance(content, dict):
            raise SkillError(f"maps[{map_index}].content 必须是对象")
        points = content.get("points")
        if not isinstance(points, list):
            raise SkillError(f"maps[{map_index}].content.points 必须是数组")
        if len(landmarks) + len(points) > MAX_POINTS:
            raise SkillError(f"二维码点位数不能超过 {MAX_POINTS}")

        for point_index, point in enumerate(points):
            location = f"maps[{map_index}].content.points[{point_index}]"
            if not isinstance(point, dict):
                raise SkillError(f"{location} 必须是对象")
            missing = [key for key in ("qrCodeId", "x", "y") if key not in point]
            if missing:
                raise SkillError(f"{location} 缺少字段：{', '.join(missing)}")
            if not _is_number(point["x"]) or not _is_number(point["y"]):
                raise SkillError(f"{location}.x 和 .y 必须是有限数字")
            qr_id = _to_qr_id(point["qrCodeId"], location)
            if qr_id in seen_ids:
                raise SkillError(f"二维码编号重复：{qr_id}")
            seen_ids.add(qr_id)
            landmarks.append({"id": qr_id, "x": point["x"], "y": point["y"]})

    return {
        "maps": [
            {
                "id": 1,
                "info": "qr_code_map",
                "sections": [{"id": 1, "landmarks": landmarks}],
            }
        ]
    }, len(landmarks)


class UspToKetiLandmarkSkill(Skill):
    name = "usp_to_keti_landmark"
    title = "USP 地图转科钛二维码地图"
    description = "上传 USP 地图 JSON，筛选二维码点位并生成科钛车端 landmark.json"
    priority = 10
    scene = "call"
    icon = "map"
    requires_attachment = True
    accepted_extensions = (".json",)
    max_file_size = MAX_INPUT_BYTES
    prompt_example = "帮我把这个地图转换为科钛车端的二维码地图"
    version = "1"
    status_label = "地图转换中…"

    def available(self, context: SkillContext) -> bool:
        """前置条件：会话里有本人上传的 .json 附件。

        自然语言场景是否真的要转换由 LLM 规划器判断；
        选择器显式调用时由 dispatch_explicit 再调用本方法校验前置条件。
        """
        return any(
            not item.get("uploaded_by") or item.get("uploaded_by") == context.username
            for item in self._attachment_candidates(context.attachments, context.query)
        )

    def planner_tool_schema(self) -> dict[str, Any] | None:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "把用户已上传的 USP 拓扑地图 JSON 转换为科钛车端二维码地图 "
                    "landmark.json，生成可下载文件。仅当用户明确要求把地图文件"
                    "转换成科钛/二维码地图（或导出 landmark、给车端用）时调用；"
                    "只是查询、解释或修改地图内容时不要调用。"
                    "调用前提：当前会话里有用户上传的 .json 地图文件。"
                ),
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        }

    @staticmethod
    def _attachment_candidates(attachments: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
        candidates: list[dict[str, Any]] = []
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            filename = str(attachment.get("filename") or "")
            object_path = str(attachment.get("object_path") or "")
            if not filename.lower().endswith(".json") or not object_path:
                continue
            candidates.append(attachment)
        if query:
            exact = [item for item in candidates if str(item.get("filename") or "") in query]
            if exact:
                return exact
        return candidates

    @staticmethod
    def _select_attachment(context: SkillContext) -> dict[str, Any]:
        candidates = UspToKetiLandmarkSkill._attachment_candidates(
            context.attachments, context.query
        )
        requested_path = (context.attachment_object_path or "").strip()
        if requested_path:
            candidates = [
                item for item in candidates
                if str(item.get("object_path") or "") == requested_path
            ]
            if not candidates:
                raise SkillError("指定的地图附件不可用，请重新上传")
        owned = [
            item for item in candidates
            if not item.get("uploaded_by") or item.get("uploaded_by") == context.username
        ]
        if not owned:
            raise SkillError("没有找到可转换的地图 JSON，请先上传文件")
        attachment = owned[-1]
        try:
            size = int(attachment.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if size > MAX_INPUT_BYTES:
            raise SkillError("地图文件不能超过 10MB")
        return attachment

    @staticmethod
    async def _download(attachment: dict[str, Any]) -> bytes:
        object_path = str(attachment.get("object_path") or "")
        bucket, separator, key = object_path.partition("/")
        expected_bucket = get_ai_config().minio_bucket
        if not separator or not key or bucket != expected_bucket:
            raise SkillError("地图文件存储位置无效")
        if any(part in ("", ".", "..") for part in key.split("/")):
            raise SkillError("地图文件存储路径无效")

        def _read() -> bytes:
            stat = minio_client.client.stat_object(bucket, key)
            if int(stat.size) > MAX_INPUT_BYTES:
                raise SkillError("地图文件不能超过 10MB")
            response = minio_client.client.get_object(bucket, key)
            try:
                data = response.read(MAX_INPUT_BYTES + 1)
            finally:
                response.close()
                response.release_conn()
            if len(data) > MAX_INPUT_BYTES:
                raise SkillError("地图文件不能超过 10MB")
            return data

        return await asyncio.to_thread(_read)

    async def run(self, context: SkillContext) -> SkillResult:
        attachment = self._select_attachment(context)
        raw = await self._download(attachment)
        try:
            source = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SkillError("地图文件不是有效 JSON") from exc

        result, count = convert_usp_map_to_landmark(source)
        payload = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        artifact_id = uuid.uuid4().hex
        bucket = get_ai_config().minio_bucket
        object_path = f"{bucket}/{_ARTIFACT_PREFIX}/{artifact_id}.json"
        uploaded = await asyncio.to_thread(
            minio_client.upload_bytes,
            payload,
            object_path,
            "application/json; charset=utf-8",
            True,
        )
        if not uploaded:
            raise SkillError("文件已生成但保存失败，请稍后重试")

        ids = [item["id"] for item in result["maps"][0]["sections"][0]["landmarks"]]
        id_range = f"{min(ids)}～{max(ids)}" if ids else "无"
        message = (
            f"已转换为科钛车端二维码地图，共 {count} 个二维码点，编号范围 {id_range}。"
            "请下载 landmark.json 后按现场流程导入车端。"
        )
        artifact = Artifact(
            id=artifact_id,
            name="landmark.json",
            content_type="application/json; charset=utf-8",
            size=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            skill=self.name,
            source_sha256=hashlib.sha256(raw).hexdigest(),
            object_path=object_path,
            metadata={"landmark_count": count},
        )
        return SkillResult(message=message, artifacts=[artifact], data={"landmark_count": count})

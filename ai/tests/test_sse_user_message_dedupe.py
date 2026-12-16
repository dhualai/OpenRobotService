"""SSE 用户消息幂等复用：兼容双重 JSON 编码的 metadata_。"""
import json
from types import SimpleNamespace

from ai.api.router import _meta_client_message_id, _pick_existing_user_message_id


CID = "17973983261888hyj"


def _double(value) -> str:
    return json.dumps(json.dumps(value))


def test_parse_client_message_id_from_double_encoded_metadata():
    # 前端 appendMessage：JSON.stringify 字符串 → 后端 safe_json_dumps 再编码一次
    objs = [
        SimpleNamespace(id=101, metadata_=_double({"client_message_id": CID})),
    ]
    assert _meta_client_message_id(objs[0].metadata_) == CID
    # 兼容：单层编码字符串 / dict
    assert _meta_client_message_id(json.dumps({"client_message_id": CID})) == CID
    assert _meta_client_message_id({"client_message_id": CID}) == CID
    # 其他/非法值
    assert _meta_client_message_id(None) == ""
    assert _meta_client_message_id("") == ""
    assert _meta_client_message_id("not-json") == ""
    assert _meta_client_message_id(json.dumps({"other": 1})) == ""


def test_pick_existing_user_message_id_matches_escaped_metadata():
    rows = [
        # 别的消息（含 project_choices 等无关 metadata）
        SimpleNamespace(id=103, metadata_=json.dumps({"project_choices": []})),
        # 后端代建的行（带空格）
        SimpleNamespace(id=102, metadata_=_double({"client_message_id": "other"})),
        # 前端已落库的那行（双层编码）
        SimpleNamespace(id=101, metadata_=_double({"client_message_id": CID})),
    ]
    assert _pick_existing_user_message_id(rows, CID) == 101
    assert _pick_existing_user_message_id(rows, "not-exist") is None
    assert _pick_existing_user_message_id(rows, "") is None
    assert _pick_existing_user_message_id([], CID) is None

"""模板自带基础测试；Agent 应按需求补充业务规则测试。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_manifest_basic():
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["id"]
    assert manifest["version"]
    assert manifest["type"] == "service"


def test_run_once_callable():
    import plugin  # noqa: WPS433
    assert callable(plugin.run_once)

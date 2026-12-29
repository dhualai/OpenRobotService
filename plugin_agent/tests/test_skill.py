import re
from pathlib import Path

import pytest

from plugin_agent.agent import skill as skill_mod
from plugin_agent.agent.config import AGENT_ROOT, skill_version


def test_skill_version_and_frontmatter_consistent():
    v = skill_version()
    assert re.fullmatch(r"\d+\.\d+\.\d+", v)
    text = skill_mod.load_skill_text()
    assert f'metadata:\n  version: "{v}"' in text
    assert 'interface_doc: "V2.5 + orchestration 2026-12-16"' in text
    assert "编排版" in text and "flow." in text


def test_skill_references_exist_and_readable():
    refs = skill_mod.list_references()
    assert set(refs) == {"manifest_schema.md", "plugin_contract.md", "interface_catalog_guide.md"}
    for name in refs:
        assert len(skill_mod.read_reference(name)) > 200
        # 不带 .md 也能读
        assert skill_mod.read_reference(name[:-3]) == skill_mod.read_reference(name)


def test_skill_reference_rejects_traversal():
    with pytest.raises(ValueError):
        skill_mod.read_reference("../SKILL.md")
    with pytest.raises(ValueError):
        skill_mod.read_reference("nope.md")


def test_skill_states_core_rules():
    text = skill_mod.load_skill_text()
    for phrase in ("只用接口目录中存在的接口", "危险接口红线", "幂等", "validate_plugin", "smoke_test", "finish",
                   "sourceTaskId", "orchestration_doc", "CANCELLED"):
        assert phrase in text


def test_template_has_expected_placeholders_and_files():
    tpl = AGENT_ROOT / "templates" / "PluginTemplate"
    manifest = (tpl / "manifest.json").read_text(encoding="utf-8")
    for token in ("__PLUGIN_ID__", "__PLUGIN_NAME__", "__PLUGIN_DESCRIPTION__",
                  "__PLUGIN_TYPE__", "__SKILL_VERSION__", "__MODEL__"):
        assert token in manifest
    for rel in ("plugin.py", "usp_client.py", "config.example.json", "README.md", "tests/test_plugin.py"):
        assert (tpl / rel).is_file()

import importlib.util
import io
import tarfile
from pathlib import Path

_SCRIPT = Path(__file__).parents[1] / "scripts" / "kb_sync.py"


def _load():
    spec = importlib.util.spec_from_file_location("kb_sync", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


kb_sync = _load()


def test_classify_groups():
    local = {"team/a.md": "1", "company/b.md": "2", "team/changed.md": "3"}
    remote = {"company/b.md": "2", "team/changed.md": "9", "team/server_only.md": "4"}
    d = kb_sync.classify(local, remote)
    assert d["local_only"] == ["team/a.md"]
    assert d["changed"] == ["team/changed.md"]
    assert d["server_only"] == ["team/server_only.md"]
    assert d["same"] == ["company/b.md"]


def test_is_ingest_file():
    assert kb_sync.is_ingest_file("team/USP/manual/manual.md")
    assert kb_sync.is_ingest_file("team/kb_supplement/x.md")
    assert kb_sync.is_ingest_file("company/product_catalog/XP1201.md")
    assert not kb_sync.is_ingest_file("sink_cards/工单1_abc.md")
    assert not kb_sync.is_ingest_file("ticket_resolutions_cards.jsonl")
    assert not kb_sync.is_ingest_file("_meta/kb_manifest.json")
    assert not kb_sync.is_ingest_file("team/USP/readme.txt")


def test_tar_roundtrip_and_safe_extract(tmp_path):
    src = tmp_path / "src"
    (src / "team" / "sub").mkdir(parents=True)
    (src / "team" / "sub" / "a.md").write_text("hello", encoding="utf-8")
    (src / "team" / "b.md").write_text("world", encoding="utf-8")
    raw = kb_sync._tar_local_files(src, ["team/sub/a.md", "team/b.md"])
    dest = tmp_path / "dest"
    dest.mkdir()
    written = kb_sync._safe_extract(raw, dest, {"team/sub/a.md", "team/b.md"})
    assert sorted(written) == ["team/b.md", "team/sub/a.md"]
    assert (dest / "team" / "sub" / "a.md").read_text(encoding="utf-8") == "hello"


def test_safe_extract_rejects_traversal(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        data = b"x"
        info = tarfile.TarInfo("../evil.md")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    try:
        kb_sync._safe_extract(buf.getvalue(), tmp_path)
        raise AssertionError("should reject traversal")
    except RuntimeError as e:
        assert "非法 tar 路径" in str(e)


def test_collect_local_files(tmp_path):
    (tmp_path / "team" / "USP" / "manual").mkdir(parents=True)
    (tmp_path / "team" / "USP" / "manual" / "manual.md").write_text("m", encoding="utf-8")
    (tmp_path / "team" / "kb_supplement").mkdir(parents=True)
    (tmp_path / "team" / "kb_supplement" / "补.md").write_text("s", encoding="utf-8")
    (tmp_path / "sink_cards").mkdir()
    (tmp_path / "sink_cards" / "c.md").write_text("c", encoding="utf-8")
    (tmp_path / "ticket_resolutions_cards.jsonl").write_text("{}\n", encoding="utf-8")
    (tmp_path / "_meta").mkdir()
    (tmp_path / "_meta" / "kb_manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "team" / "USP" / "manual" / "manual.md.bak_1").write_text("bak", encoding="utf-8")
    out = kb_sync.collect_local_files(tmp_path)
    assert set(out) == {
        "team/USP/manual/manual.md",
        "team/kb_supplement/补.md",
        "sink_cards/c.md",
        "ticket_resolutions_cards.jsonl",
        "_meta/kb_manifest.json",
    }

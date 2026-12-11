import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile

import pytest
import yaml

from automation.ci.scripts import generate_allure_report as reporter


def write_cli_archive(path):
    executable = "allure.bat" if reporter.os.name == "nt" else "allure"
    payload = b"test fixture only"
    with tarfile.open(path, "w:gz") as archive:
        entry = tarfile.TarInfo(f"cli/bin/{executable}")
        entry.size = len(payload)
        entry.mode = 0o755
        archive.addfile(entry, io.BytesIO(payload))
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("primary_status", ("429", "timeout", "bad-digest"))
def test_install_uses_verified_backup_if_primary_download_fails(tmp_path, monkeypatch, primary_status):
    verified = tmp_path / "verified.tgz"
    digest = write_cli_archive(verified)
    monkeypatch.setattr(reporter, "SOURCES", (
        ("primary", "https://example.com/primary", digest, "cli"),
        ("backup", "https://example.com/backup", digest, "cli"),
    ))
    requests = []

    def run(argv, *, check, timeout):
        assert check is False and timeout == 105
        assert {"--fail", "--retry", "--max-time"} <= set(argv)
        source = argv[-1]
        requests.append(source)
        output = Path(argv[argv.index("--output") + 1])
        if source.endswith("primary"):
            if primary_status == "429":
                return subprocess.CompletedProcess(argv, 22)
            if primary_status == "timeout":
                raise subprocess.TimeoutExpired(argv, timeout)
            output.write_bytes(b"wrong artifact")
        else:
            output.write_bytes(verified.read_bytes())
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(reporter.subprocess, "run", run)
    executable = reporter.install_cli(tmp_path)
    assert executable.is_file() and "source-1" in executable.parts
    assert requests == ["https://example.com/primary", "https://example.com/backup"]


def test_report_keeps_relative_entry_history_and_only_recent_report_directories(tmp_path, monkeypatch):
    previous = tmp_path / "previous"
    for number in range(1, 22):
        (previous / str(number)).mkdir(parents=True)
    (previous / "test-gate").mkdir()
    (previous / "last-history").mkdir()
    (previous / "last-history" / "history.json").write_text("{}", encoding="utf-8")
    results = tmp_path / "results"
    results.mkdir()
    output = tmp_path / "allure-history"
    monkeypatch.setattr(reporter, "install_cli", lambda _: Path("test-allure"))

    def run(argv, *, check, env):
        assert check and argv[1] == "generate"
        copied_inputs = Path(argv[2])
        assert (copied_inputs / "history/history.json").is_file()
        executor = json.loads((copied_inputs / "executor.json").read_text(encoding="utf-8"))
        assert executor["reportUrl"] == "https://example.github.io/repo/test-gate/22/index.html"
        assert executor["buildOrder"] == 22
        numbered = Path(argv[-1])
        (numbered / "history").mkdir(parents=True)
        (numbered / "index.html").write_text("generated", encoding="utf-8")
        (numbered / "history/history.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(reporter.subprocess, "run", run)
    reporter.generate_report(
        results=results, output=output, previous=previous, run_number=22,
        build_url="https://github.com/example/repo/actions/runs/9",
        pages_url="https://example.github.io/repo/test-gate",
    )
    assert 'url=22/index.html' in (output / "index.html").read_text(encoding="utf-8")
    assert (output / "22/index.html").is_file()
    assert (output / "last-history/history.json").is_file()
    assert sorted(int(p.name) for p in output.iterdir() if p.name.isdigit()) == list(range(3, 23))
    assert not (output / "test-gate").exists()
    assert not (results / "executor.json").exists()


def test_generation_failure_never_publishes_a_partial_report(tmp_path, monkeypatch):
    output = tmp_path / "allure-history"
    monkeypatch.setattr(reporter, "install_cli", lambda _: Path("test-allure"))

    def run(argv, *, check, env):
        (Path(argv[-1])).mkdir()
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(reporter.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        reporter.generate_report(
            results=tmp_path / "missing", output=output, previous=tmp_path / "previous",
            run_number=1, build_url="", pages_url="https://example.github.io/repo",
        )
    assert not output.exists()


def test_workflows_use_runner_generator_at_existing_artifact_paths():
    workflow_dir = Path(__file__).resolve().parents[4] / ".github/workflows"
    deploy = yaml.safe_load((workflow_dir / "deploy-split.yml").read_text(encoding="utf-8"))
    gate = yaml.safe_load((workflow_dir / "test-gate.yml").read_text(encoding="utf-8"))
    deploy_steps = deploy["jobs"]["allure-report"]["steps"]
    gate_steps = gate["jobs"]["allure-report"]["steps"]
    build = next(step for step in deploy_steps if step.get("name") == "Generate Allure report")
    assert "automation/ci/scripts/generate_allure_report.py" in build["run"]
    populate = next(step for step in gate_steps if step.get("id") == "allure-html")
    assert populate["continue-on-error"] is True
    assert ".report-template/$renderer" in populate["run"] and "--pages-subpath test-gate" in populate["run"]
    for step in (build, populate):
        assert "--output allure-history" in step["run"] and "uses" not in step

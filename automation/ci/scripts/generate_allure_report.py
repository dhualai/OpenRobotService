"""Generate the CI Allure history without downloading Allure during a Docker build."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile


VERSION = "2.44.0"
ARCHIVE = f"allure-commandline-{VERSION}.tgz"
SOURCES = (
    (
        "npm",
        f"https://registry.npmjs.org/allure-commandline/-/{ARCHIVE}",
        "72bceb202523200983601e9d9e72f23a92375f36c84c8362658870212e9ed31b",
        "package/dist",
    ),
    (
        "Maven Central",
        f"https://repo.maven.apache.org/maven2/io/qameta/allure/allure-commandline/{VERSION}/{ARCHIVE}",
        "7021a90828c00cd6ec992027cce48e8a94bd87fad43d0c2dcac4795cadc178d7",
        f"allure-{VERSION}",
    ),
)
KEEP_REPORTS = 20


def download(url: str, archive: Path) -> bool:
    try:
        result = subprocess.run(
            ["curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
             "--connect-timeout", "5", "--max-time", "50",
             "--retry", "1", "--retry-delay", "2", "--retry-max-time", "55",
             "--output", str(archive), url],
            check=False, timeout=105,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0


def install_cli(work: Path) -> Path:
    for index, (name, url, expected_digest, package_dir) in enumerate(SOURCES):
        archive = work / f"source-{index}.tgz"
        if not download(url, archive):
            print(f"Allure CLI download failed from {name}.", flush=True)
            continue
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != expected_digest:
            print(f"Allure CLI SHA-256 did not match for {name}.", flush=True)
            continue
        expanded = work / f"source-{index}"
        with tarfile.open(archive, "r:gz") as compressed:
            compressed.extractall(expanded, filter="data")
        executable = expanded / package_dir / "bin" / ("allure.bat" if os.name == "nt" else "allure")
        if not executable.is_file():
            raise RuntimeError(f"The verified {name} archive has no Allure executable")
        print(f"Using Allure CLI {VERSION} from {name}.", flush=True)
        return executable
    raise RuntimeError(f"Allure CLI {VERSION} could not be downloaded and verified from either source")


def generate_report(
    *, results: Path, output: Path, previous: Path, run_number: int, build_url: str, pages_url: str,
) -> None:
    if run_number <= 0:
        raise ValueError("GITHUB_RUN_NUMBER must be positive")
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Allure output directory already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="allure-", dir=output.parent) as temporary:
        work = Path(temporary)
        executable = install_cli(work)
        input_dir = work / "results"
        if results.is_dir():
            shutil.copytree(results, input_dir)
        else:
            input_dir.mkdir()
        previous_trends = previous / "last-history"
        if previous_trends.is_dir():
            shutil.copytree(previous_trends, input_dir / "history", dirs_exist_ok=True)
        executor = {
            "name": "GitHub Actions",
            "type": "github",
            "url": pages_url,
            "reportUrl": f"{pages_url}/{run_number}/index.html",
            "buildUrl": build_url,
            "buildName": f"GitHub Actions Run #{run_number}",
            "buildOrder": run_number,
        }
        (input_dir / "executor.json").write_text(json.dumps(executor), encoding="utf-8")

        stage = work / "history"
        stage.mkdir()
        numbered = stage / str(run_number)
        env = os.environ.copy()
        if java_home := env.get("JAVA_HOME_17_X64"):
            env["JAVA_HOME"] = java_home
        subprocess.run([str(executable), "generate", str(input_dir), "--output", str(numbered)],
                       check=True, env=env)
        if not (numbered / "index.html").is_file():
            raise RuntimeError("Allure finished without creating an index.html")
        if (numbered / "history").is_dir():
            shutil.copytree(numbered / "history", stage / "last-history")

        if previous.is_dir():
            earlier = [
                folder for folder in previous.iterdir()
                if folder.is_dir() and not folder.is_symlink()
                and folder.name.isascii() and folder.name.isdigit() and int(folder.name) < run_number
            ]
            latest = sorted(earlier, key=lambda folder: int(folder.name), reverse=True)[:KEEP_REPORTS - 1]
            for folder in latest:
                shutil.copytree(folder, stage / folder.name)

        entry = f"{run_number}/index.html"
        (stage / "index.html").write_text(
            '<!doctype html><meta charset="utf-8">'
            f'<meta http-equiv="refresh" content="0; url={entry}">'
            f'<a href="{entry}">Open Allure Report</a>\n',
            encoding="utf-8",
        )
        stage.rename(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pages-subpath", choices=("test-gate",))
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    owner, name = repo.split("/", 1)
    run_id = os.environ["GITHUB_RUN_ID"]
    server = os.environ["GITHUB_SERVER_URL"]
    previous = Path("gh-pages")
    pages_url = f"https://{owner.lower()}.github.io/{name}"
    if args.pages_subpath:
        previous /= args.pages_subpath
        pages_url += f"/{args.pages_subpath}"
    generate_report(
        results=args.results, output=args.output, previous=previous,
        run_number=int(os.environ["GITHUB_RUN_NUMBER"]),
        build_url=f"{server}/{repo}/actions/runs/{run_id}", pages_url=pages_url,
    )


if __name__ == "__main__":
    main()

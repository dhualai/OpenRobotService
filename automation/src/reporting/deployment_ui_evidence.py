"""Accept UI results only from this exact deployment and report attempt."""

from __future__ import annotations

import os
from pathlib import Path
from shutil import copyfile

from .report_data import read_object
from .ticket_return_evidence import (
    TICKET_RETURN_SCREENSHOT_DIR, load_ticket_return_evidence, ticket_return_screenshot_files,
)


REPORT_FILES = {
    "module-entry-evidence.json": "ui-module-entries",
    "service-account-ui-run.json": "ui-business-evidence",
    "learner-course-run.json": "ui-learner-evidence",
    "p0-ticket-return-evidence.json": "ui-ticket-return-evidence",
    "p0-ticket-transfer-evidence.json": "ui-ticket-transfer-evidence",
    "p0-ticket-rework-evidence.json": "ui-ticket-rework-evidence",
}


def stage_deployment_ui_results(
    output: Path, *, commit: str, deployment_run_id: str,
    deployment_run_attempt: str, run_id: str, run_attempt: str,
) -> list[str]:
    identity = {
        "commit": commit,
        "deployment_commit": commit,
        "deployment_run_id": deployment_run_id,
        "deployment_run_attempt": deployment_run_attempt,
        "run_id": run_id,
        "attempt": run_attempt,
        "environment": "service-account-test",
        "application_trees_match": True,
        "deployment_drift": False,
    }
    accepted = []
    for filename, folder in REPORT_FILES.items():
        path = output / "ui-deployment-evidence" / filename
        if not path.is_file():
            continue
        payload = read_object(path)
        # The lifecycle exporter puts run metadata at the top level.
        metadata = payload if filename == "service-account-ui-run.json" else payload.get("run")
        if not isinstance(metadata, dict) or not all(
            type(metadata.get(key)) is type(value) and metadata[key] == value
            for key, value in identity.items()
        ):
            print(f"::warning::UI evidence did not match this deployment and test run: {filename}")
            continue
        destination = output / folder / filename
        destination.parent.mkdir(parents=True, exist_ok=True)
        copyfile(path, destination)
        if filename == "p0-ticket-return-evidence.json":
            evidence = load_ticket_return_evidence(path, commit=commit)
            screenshots = ticket_return_screenshot_files(path, evidence)
            if screenshots:
                screenshot_dir = destination.parent / TICKET_RETURN_SCREENSHOT_DIR
                screenshot_dir.mkdir(exist_ok=True)
                for name, image in screenshots.items():
                    copyfile(image, screenshot_dir / name)
        accepted.append(filename)
    return accepted


if __name__ == "__main__":
    results = stage_deployment_ui_results(
        Path("automation/output"), commit=os.environ["TEST_GATE_SHA"],
        deployment_run_id=os.environ["DEPLOYMENT_RUN_ID"],
        deployment_run_attempt=os.environ["DEPLOYMENT_RUN_ATTEMPT"],
        run_id=os.environ["GITHUB_RUN_ID"], run_attempt=os.environ["GITHUB_RUN_ATTEMPT"],
    )
    print(f"Accepted {len(results)} UI evidence files for the current deployment")

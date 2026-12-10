"""Validate the structure of steps in repository workflows."""

from pathlib import Path

import yaml


def main() -> None:
    errors = []
    for path in sorted(Path(".github/workflows").glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, job in (workflow.get("jobs") or {}).items():
            for index, step in enumerate(job.get("steps") or []):
                if ("uses" in step) == ("run" in step):
                    errors.append(f"{path.name}:{name}[{index}] step must have exactly one of uses/run")
    if errors:
        raise SystemExit("\n".join(errors))
    print("All workflow steps have exactly one of uses/run")


if __name__ == "__main__":
    main()

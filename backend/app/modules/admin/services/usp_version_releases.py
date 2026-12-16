from dataclasses import dataclass
from datetime import date
from pathlib import Path
import re


_DATE = re.compile(r"(?<![0-9])(20[0-9]{2}-[0-9]{2}-[0-9]{2})(?![0-9])")
_VERSION = re.compile(r"(?<![A-Za-z0-9])[vV]([0-9]+\.[0-9]+(?:\.[0-9]+)?)(?![0-9.])")


@dataclass(frozen=True)
class ReleaseRecord:
    version_id: str
    date: date
    path: str
    title: str

    def reference(self) -> dict:
        return {"version_id": self.version_id, "date": self.date.isoformat(), "path": self.path, "title": self.title}


def _child(parent: Path, names: set[str]) -> Path | None:
    if not parent.is_dir():
        return None
    return next((child for child in sorted(parent.iterdir()) if child.name.casefold() in names and child.is_dir()), None)


def release_directory(kb_root: Path, *, product: str = "usp") -> Path | None:
    root = Path(kb_root).resolve()
    team = _child(root, {"team", "团队知识"})
    product_folder = _child(team, {product}) if team and product in {"usp", "ors"} else None
    folder = _child(product_folder, {"release_notes", "版本升级须知"}) if product_folder else None
    history = _child(folder, {"版本历史"}) if folder else None
    if history and history.resolve().is_relative_to(root):
        return history
    return None


def release_file(kb_root: Path, relative_path: str, *, product: str = "usp") -> Path:
    root = Path(kb_root).resolve()
    folder = release_directory(root, product=product)
    candidate = (root / relative_path).resolve()
    if folder is None or not candidate.is_relative_to(folder.resolve()) or candidate.suffix.lower() != ".md":
        raise ValueError(f"Release 路径不在 {product.upper()} 版本历史目录内")
    return candidate


def find_manual_release(kb_root: Path, version_id: str) -> dict | None:
    root = Path(kb_root).resolve()
    folder = release_directory(root, product="ors")
    if folder is None:
        return None
    version = re.compile(rf"(?<![A-Za-z0-9._-])v{re.escape(version_id)}(?![A-Za-z0-9._-])", re.I)
    matches = {}
    for path in sorted(folder.rglob("*.md")):
        if any(part.startswith(".") or "_bak_" in part for part in path.relative_to(folder).parts):
            continue
        if not path.resolve().is_relative_to(folder.resolve()) or not path.is_file():
            continue
        with path.open(encoding="utf-8-sig", errors="replace") as source:
            head = source.read(4096)
        titles = [path.stem, *(match.group(1).strip().strip("\"'") for match in re.finditer(r"^(?:#\s+|title:\s*)(.+)$", head, re.M))]
        title = next((title for title in titles if version.search(title) or title.casefold() == version_id.casefold()), None)
        if title is None:
            continue
        date_match = _DATE.search(title) or next((_DATE.search(candidate) for candidate in titles if _DATE.search(candidate)), None)
        release_date = None
        if date_match:
            try:
                release_date = date.fromisoformat(date_match.group(1)).isoformat()
            except ValueError:
                pass
        matches[path.resolve()] = {"version_id": version_id, "product": "ors", "date": release_date, "path": path.relative_to(root).as_posix(), "title": title}
    if len(matches) > 1:
        raise ValueError(f"ORS Release 版本 {version_id} 存在多份文档，请先核对知识库版本历史")
    return next(iter(matches.values()), None)


def discover_releases(kb_root: Path) -> list[ReleaseRecord]:
    root = Path(kb_root).resolve()
    if not root.is_dir():
        raise FileNotFoundError("知识库目录不存在，无法同步 USP 历史版本")
    folder = release_directory(root)
    if folder is None:
        return []
    records = {}
    for path in sorted(folder.rglob("*.md")):
        if any(part.startswith(".") or "_bak_" in part for part in path.relative_to(folder).parts):
            continue
        if not path.resolve().is_relative_to(folder.resolve()) or not path.is_file():
            continue
        titles = [path.stem]
        if not (_DATE.search(path.stem) and _VERSION.search(path.stem)):
            with path.open(encoding="utf-8-sig", errors="replace") as source:
                head = source.read(4096)
            titles.extend(match.group(1).strip().strip("\"'") for match in re.finditer(r"^(?:#\s+|title:\s*)(.+)$", head, re.M))
        for title in titles:
            date_match, version_match = _DATE.search(title), _VERSION.search(title)
            if not date_match or not version_match:
                continue
            try:
                release_date = date.fromisoformat(date_match.group(1))
            except ValueError:
                continue
            version_id = ".".join(str(int(part)) for part in version_match.group(1).split("."))
            if version_id in records:
                raise ValueError(f"USP Release 版本 {version_id} 存在多份日期文档，请先核对")
            records[version_id] = ReleaseRecord(version_id, release_date, path.relative_to(root).as_posix(), title)
            break
    return sorted(records.values(), key=lambda record: (record.date, record.version_id))

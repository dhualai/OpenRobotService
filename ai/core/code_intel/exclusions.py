"""索引/检索排除规则与文本脱敏。

安全红线：.env、密钥/token、客户配置、日志、构建产物、锁文件、二进制/图片、
生成文件一律不进入索引与工具结果。所有路径判断集中在这里，避免检索、facts、
diff、read_code 各自漏网。
"""
from __future__ import annotations

import re
from typing import Optional

# 目录片段（小写比较）
EXCLUDED_DIR_PARTS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".cache", ".tox", ".nox", ".venv", "venv",
    "env.bak", "site-packages", "dist", "build", "target", "out", "output",
    ".next", ".nuxt", ".svelte-kit", "coverage", "htmlcov", "test_results",
    "logs", "log", ".idea", ".vscode", ".vs", "vendor", "bower_components",
    "third_party", "thirdparty", ".gradle", ".mvn", "bin", "obj", "pkg",
    "migrations_backup", "backup", "backups", ".sass-cache", ".parcel-cache",
    "tmp", "temp", ".tmp", "__MACOSX",
}

# 扩展名（小写）
EXCLUDED_SUFFIXES = {
    # 二进制/图片/模型/数据集/压缩包/文档
    ".pyc", ".pyo", ".pyd", ".whl", ".egg", ".so", ".dll", ".dylib", ".exe",
    ".bin", ".dat", ".db", ".sqlite", ".sqlite3", ".mdb", ".pkl", ".pickle",
    ".joblib", ".npy", ".npz", ".pt", ".pth", ".onnx", ".pb", ".h5", ".ckpt",
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".bmp", ".webp", ".tif", ".tiff",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar", ".jar", ".war",
    ".class", ".mo", ".po", ".swf", ".wasm", ".map",
    ".obj", ".fbx", ".glb", ".gltf", ".stl", ".ply", ".dae", ".3ds",
    ".ttf", ".otf", ".woff", ".woff2", ".eot", ".mp3", ".mp4", ".avi", ".mov",
    ".wav", ".ogg", ".webm",
    # 密钥/证书
    ".pem", ".key", ".p12", ".pfx", ".crt", ".cer", ".der", ".jks", ".keystore",
    # 锁/日志/临时
    ".log", ".lock", ".swp", ".swo", ".tmp", ".bak", ".orig", ".rej",
}

EXCLUDED_BASENAMES = {
    ".env", ".env.local", ".env.production", ".env.development", ".env.test",
    "credentials", "credentials.json", "credentials.yaml", "credentials.yml",
    "secrets.json", "secrets.yaml", "secrets.yml", "secret.json", "secret.yaml",
    "service-account.json", "docker-compose.override.yml",
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "npm-shrinkwrap.json",
    "poetry.lock", "pipfile.lock", "requirements.lock", "cargo.lock",
    "composer.lock", "gemfile.lock", "go.sum", "gradle.lockfile",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "known_hosts",
    ".ds_store", "thumbs.db",
}

# 文件名/路径模式（小写匹配）
_EXCLUDED_PATH_RES = [
    re.compile(r"(^|/)\.env(\.[^/]*)?$", re.I),
    re.compile(r"(^|/)(?:id_rsa|id_dsa|id_ecdsa|id_ed25519)(\.|\b)", re.I),
    re.compile(r"(^|/)(?:secrets?|credentials?|tokens?)[^/]*\.(?:json|ya?ml|ini|conf|txt|toml|properties)$", re.I),
    re.compile(r"(^|/)[^/]*(?:secret|credential|private[_-]?key|access[_-]?key)[^/]*$", re.I),
    re.compile(r"\.(?:min\.js|min\.css|bundle\.js|chunk\.js|generated?\.[a-z0-9]+)$", re.I),
    re.compile(r"(^|/)(?:customer|tenant|client)[_-]?(?:config|conf|setting)[^/]*$", re.I),
    re.compile(r"(^|/)(?:settings?|config)[_-](?:local|private|prod|production)\.(?:py|json|ya?ml|ini|conf|toml)$", re.I),
    re.compile(r"(^|/)(?:__pycache__|\.git|node_modules|dist|build|target)/", re.I),
    re.compile(r"_pb2\.py$|_pb2_grpc\.py$|\.designer\.py$", re.I),
    re.compile(r"(^|/)(?:package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|Pipfile\.lock|Cargo\.lock)$", re.I),
    re.compile(r"\.(?:log|out)$", re.I),
]


def is_excluded_path(path: Optional[str]) -> bool:
    """路径是否禁止进入索引/检索结果/读取。"""
    if not path:
        return True
    p = str(path).replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    if not p or p.startswith("/") or ".." in p.split("/"):
        return True
    low = p.lower()
    parts = [seg for seg in low.split("/") if seg]
    if any(seg in EXCLUDED_DIR_PARTS for seg in parts[:-1]):
        return True
    base = parts[-1] if parts else low
    # 明确允许的文档/清单名（避免被 locked 等误杀）
    if base in EXCLUDED_BASENAMES:
        return True
    # .env.* 一律排除（即使不在 basename 集合）
    if base == ".env" or base.startswith(".env."):
        return True
    suffix = "." + base.rsplit(".", 1)[1] if "." in base else ""
    if suffix and suffix in EXCLUDED_SUFFIXES:
        return True
    # 复合扩展名
    for compound in (".min.js", ".min.css", ".bundle.js", ".map.js"):
        if base.endswith(compound):
            return True
    for rx in _EXCLUDED_PATH_RES:
        if rx.search(p):
            return True
    # 文件名包含明显的密钥/客户配置文件特征
    if any(k in base for k in ("secret", "credential", "private_key", "private-key")):
        if suffix in (".json", ".yaml", ".yml", ".ini", ".conf", ".txt", ".toml", ".properties", ".pem", ".key"):
            return True
    return False


# 源码中绝对不允许进入工具结果/回答的 secret 形态（额外文本脱敏，纵深防御）
_SECRET_TEXT_RES = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(?i)(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)\s*[:=]\s*['\"][^'\"\s]{4,}['\"]"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{12,}"),
    re.compile(r"https?://[^\s:@]+:[^\s@]+@[^\s/]+"),
    re.compile(r"(?i)(?:glpat|ghp|gho|sk)-[A-Za-z0-9_\-]{12,}"),
]


def sanitize_secret_text(text: Optional[str]) -> str:
    """对工具片段做二层脱敏：疑似密钥/口令字面量直接替换。"""
    out = str(text or "")
    for rx in _SECRET_TEXT_RES:
        out = rx.sub("[REDACTED]", out)
    return out


def is_source_path(path: str) -> bool:
    """可作为代码检索/索引的源码文件（排除后且是文本源码/配置/文档）。"""
    if is_excluded_path(path):
        return False
    low = path.lower()
    exts = (
        ".py", ".ts", ".tsx", ".js", ".jsx", ".vue", ".java", ".go",
        ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".cs", ".kt", ".kts",
        ".json", ".yaml", ".yml", ".toml", ".ini", ".conf", ".properties",
        ".sql", ".xml", ".md", ".sh", ".proto", ".graphql", ".gql",
        ".html", ".css", ".scss", ".less",
    )
    return low.endswith(exts)

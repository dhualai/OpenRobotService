import subprocess
import sys
import textwrap
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

_REPO_ROOT = Path(__file__).resolve().parents[2]
_IMPORT_CHECK = """
from pathlib import Path
import sys
from unittest.mock import patch

from sqlalchemy import MetaData
from sqlalchemy.engine import Engine

repo_root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "backend"))

def forbid_database_connection(*args, **kwargs):
    raise RuntimeError("导入验收不允许连接数据库")

with patch.object(MetaData, "create_all"), patch.object(
    Engine, "connect", forbid_database_connection
):
    from ai.run import app
    from app.core.db import AsyncSessionLocal
    from app.modules.call.schemas.message import MessageCreate, MessageUpdate
    from app.modules.call.services.message_service import MessageService
    from jwt import PyJWK

    from app.core.config import settings
    from app.core.auth_service import AuthService
    from app.modules.admin.api.user import router
    from app.modules.call.services_user import user_service
    assert user_service.AuthService is AuthService
    with patch.object(settings, "DATABASE_URL", None):
        from app.modules.admin.utils_das import database_init as das
        from app.utils import database_init as fqa
        assert das.Base is fqa.Base
        assert das.init_das_db() and fqa.init_fqa_db()

    with patch("asyncio.run", side_effect=AssertionError("导入时不应启动检索")):
        from ai.ingestion import debug_retrieval

print("BACKEND_CHAT_IMPORTS_OK")
"""


def test_ai_requirements_declare_shared_backend_jwt_dependency():
    requirements_path = _REPO_ROOT / "ai" / "requirements.txt"
    requirements = [
        Requirement(line.split("#", 1)[0].strip())
        for line in requirements_path.read_text(encoding="utf-8").splitlines()
        if line.split("#", 1)[0].strip()
    ]
    jwt_requirements = [
        requirement
        for requirement in requirements
        if canonicalize_name(requirement.name) == "pyjwt"
        and (requirement.marker is None or requirement.marker.evaluate())
    ]
    assert jwt_requirements, "AI 独立环境缺少共享后端认证模块所需的 PyJWT 依赖声明"
    assert Version("2.13.0") in jwt_requirements[0].specifier


def test_backend_chat_imports_in_fresh_ai_process():
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(_IMPORT_CHECK), str(_REPO_ROOT)],
        cwd=_REPO_ROOT,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "BACKEND_CHAT_IMPORTS_OK" in result.stdout

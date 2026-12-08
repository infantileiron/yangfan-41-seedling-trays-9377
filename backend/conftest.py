"""Pytest 环境引导：在导入 src.config.settings 之前设置本地默认环境。

评估环境若已提供 DATABASE_URL / REDIS_URL / JWT_SECRET（例如 Compose），
``setdefault`` 不会覆盖。本文件不提供 autouse 夹具，因此不会影响同一会话中
其他测试套件；只有 ``tests/test_half_tray_api.py`` 显式使用 ``demo_accounts``。
"""

import os
import tempfile
from pathlib import Path

_TMP_DB = Path(tempfile.gettempdir()) / "yangfan_half_tray_pytest.db"
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TMP_DB}")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("JWT_SECRET", "pytest-local-secret-of-at-least-32-characters")
os.environ.setdefault("JWT_ISSUER", "yangfan-41-seedling-trays")
os.environ.setdefault("ARTIFACTS_DIR", tempfile.mkdtemp(prefix="yangfan-artifacts-"))
os.environ.setdefault("SEED_DEMO", "false")

import pytest  # noqa: E402

from migrations.bootstrap import migrate  # noqa: E402
from src.config.settings import Session, engine  # noqa: E402
from src.models.account import Account  # noqa: E402
from src.utils.passwords import hash_password  # noqa: E402

PASSWORD = "Yangfan-demo-2026"
ACCOUNTS = [
    ("analyst@demo.local", "analyst"),
    ("reviewer@demo.local", "reviewer"),
    ("viewer@demo.local", "viewer"),
]


@pytest.fixture(scope="session")
def demo_accounts():
    """建表并确保三个演示账号存在；数据库不可用时跳过 HTTP 测试。"""
    try:
        migrate(engine)
        with Session.begin() as db:
            for email, role in ACCOUNTS:
                if db.get(Account, email) is None:
                    db.add(Account(email=email, role=role, password_hash=hash_password(PASSWORD)))
    except Exception as exc:  # pragma: no cover - 环境相关
        pytest.skip(f"数据库不可用，跳过 HTTP 流程测试：{exc}")
    return True

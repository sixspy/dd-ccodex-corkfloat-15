"""测试隔离：每个测试模块一枚全新 SQLite 库，避免模块间共享连接池残留。

注意 `tests/test_smoke.py` 仍在模块导入期自行设置 `CORKFLOAT_DB`；
本夹具会在其后重置连接池并指向新库，保证各模块互不串数据。
"""
from __future__ import annotations

import os
import tempfile

import pytest


@pytest.fixture(scope="module", autouse=True)
def _isolated_db():
    import app as app_module

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.environ["CORKFLOAT_DB"] = path
    app_module.reset_connections()
    yield path
    app_module.reset_connections()
    try:
        os.unlink(path)
    except OSError:
        pass

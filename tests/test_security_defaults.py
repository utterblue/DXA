"""默认安全项回归：签名密钥不落常量、管理员名不可抢注、短信开发模式默认关闭。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


def run(code: str, data_dir: Path, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("DXA_")}
    env["DXA_DATA_DIR"] = str(data_dir)
    env["PYTHONPATH"] = str(ROOT)
    env.update(extra_env or {})
    return subprocess.run([PY, "-c", code], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=180)


CLIENT_BOOT = """
from fastapi.testclient import TestClient
from server.app.db import init_db
from server.app.main import app

init_db()
client = TestClient(app)
"""


def test_secret_key_generated_and_persisted() -> None:
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        data_dir = Path(tmp)
        first = run("from server.app import config; print(config.SECRET_KEY)", data_dir)
        assert first.returncode == 0, first.stderr
        key = first.stdout.strip().splitlines()[-1]
        assert key != "dxa-dev-secret-change-me", "不应再使用公开的固定默认密钥"
        assert len(key) >= 32, key
        saved = data_dir / "secret.key"
        assert saved.exists() and saved.read_text(encoding="utf-8").strip() == key

        second = run("from server.app import config; print(config.SECRET_KEY)", data_dir)
        assert second.stdout.strip().splitlines()[-1] == key, "重启后密钥应保持不变"


def test_secret_key_env_wins() -> None:
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        data_dir = Path(tmp)
        fixed = "env-provided-key-0123456789abcdef"
        result = run("from server.app import config; print(config.SECRET_KEY)", data_dir,
                     {"DXA_SECRET_KEY": fixed})
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().splitlines()[-1] == fixed
        assert not (data_dir / "secret.key").exists(), "显式配置时不应再生成文件"


def parse(stdout: str, keys: tuple[str, ...]) -> dict[str, str]:
    data: dict[str, str] = {}
    for line in stdout.splitlines():
        head, _, rest = line.partition(" ")
        if head in keys:
            data[head] = rest.strip()
    return data


def test_admin_name_cannot_be_claimed_after_init() -> None:
    code = CLIENT_BOOT + """
payload = {"password": "secret123", "confirm_password": "secret123"}
r1 = client.post("/api/v1/auth/register", json={"username": "first-user", **payload})
print("first", r1.status_code)
r2 = client.post("/api/v1/auth/register", json={"username": "admin", **payload})
print("admin", r2.status_code)
"""
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        result = run(code, Path(tmp))
        assert result.returncode == 0, result.stderr
        out = parse(result.stdout, ("first", "admin"))
        assert out["first"] == "200", result.stdout
        assert out["admin"] == "403", result.stdout


def test_admin_bootstrap_allowed_when_empty() -> None:
    code = CLIENT_BOOT + """
payload = {"password": "secret123", "confirm_password": "secret123"}
r = client.post("/api/v1/auth/register", json={"username": "admin", **payload})
print("register", r.status_code)
token = (r.json() or {}).get("access_token", "")
caps = client.get("/api/v1/admin/capabilities", headers={"Authorization": "Bearer " + token})
print("admin", caps.status_code, bool((caps.json() or {}).get("admin")))
"""
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        result = run(code, Path(tmp))
        assert result.returncode == 0, result.stderr
        out = parse(result.stdout, ("register", "admin"))
        assert out["register"] == "200", result.stdout
        assert out["admin"].startswith("200"), result.stdout


def test_sms_dev_mode_off_by_default() -> None:
    code = CLIENT_BOOT + """
r = client.post("/api/v1/auth/sms/send", json={"phone": "13800138000"})
print("status", r.status_code)
print("has_dev_code", "dev_code" in (r.json() or {}))
"""
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        result = run(code, Path(tmp))
        assert result.returncode == 0, result.stderr
        assert "status 503" in result.stdout, result.stdout
        assert "has_dev_code True" not in result.stdout, result.stdout

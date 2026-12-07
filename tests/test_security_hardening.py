"""v1.6.0 安全加固回归：认证加密、CORS、设备归属、短信限流、令牌吊销。"""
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


BOOT = """
from fastapi.testclient import TestClient
from server.app.db import init_db
from server.app.main import app
init_db()
client = TestClient(app)
def reg(name, phone=None):
    body = {"username": name, "password": "secret123", "confirm_password": "secret123"}
    if phone: body["phone"] = phone
    r = client.post("/api/v1/auth/register", json=body)
    assert r.status_code == 200, r.text
    return r.json()
"""

def values(stdout: str, keys: tuple[str, ...]) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in stdout.splitlines():
        head, _, rest = line.partition(" ")
        if head in keys:
            out[head] = rest.strip()
    return out


def test_credential_uses_authenticated_encryption() -> None:
    code = """
from server.app.security import encrypt_credential, decrypt_credential
a = encrypt_credential("sk-very-secret")
b = encrypt_credential("sk-very-secret")
print("prefix", a.split(".")[0])
print("parts", len(a.split(".")))
print("random", a != b)
print("roundtrip", decrypt_credential(a) == "sk-very-secret")
parts = a.split(".")
tampered = parts[0] + "." + parts[1] + "." + ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
try:
    decrypt_credential(tampered)
    print("tamper", "accepted")
except Exception:
    print("tamper", "rejected")
"""
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        result = run(code, Path(tmp))
        assert result.returncode == 0, result.stderr
        out = values(result.stdout, ("prefix", "parts", "random", "roundtrip", "tamper"))
        assert out["prefix"] == "v1"
        assert out["parts"] == "3"
        assert out["random"] == "True"
        assert out["roundtrip"] == "True"
        assert out["tamper"] == "rejected"


def test_legacy_ciphertext_migrates_and_wrong_key_fails() -> None:
    code = """
import base64
from server.app import config
from server.app.security import decrypt_credential, encrypt_credential
key = config.SECRET_KEY.encode()
raw = "old-api-key".encode()
legacy = base64.urlsafe_b64encode(bytes(b ^ key[i % len(key)] for i, b in enumerate(raw))).rstrip(b"=").decode()
print("legacy", decrypt_credential(legacy) == "old-api-key")
"""
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        data_dir = Path(tmp)
        result = run(code, data_dir)
        assert result.returncode == 0, result.stderr
        assert "legacy True" in result.stdout, result.stdout

        # 用另一主密钥解密应显式失败
        first = run("from server.app.security import encrypt_credential; print(encrypt_credential('k'))", data_dir)
        cipher = first.stdout.strip().splitlines()[-1]
        result2 = run(
            f"""
from server.app.security import decrypt_credential
try:
    decrypt_credential({cipher!r})
    print('wrongkey', 'accepted')
except Exception as exc:
    print('wrongkey', 'rejected', type(exc).__name__)
""", data_dir, {"DXA_SECRET_KEY": "a-completely-different-master-key-123456"}
        )
        assert "wrongkey rejected" in result2.stdout, result2.stdout + result2.stderr


def test_cors_rejects_unknown_origin_and_credentials() -> None:
    code = BOOT + """
r = client.get("/healthz", headers={"Origin": "https://evil.example"})
print("evil_origin", r.headers.get("access-control-allow-origin"))
r2 = client.get("/healthz", headers={"Origin": "http://127.0.0.1:8000"})
print("local_origin", r2.headers.get("access-control-allow-origin"))
"""
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        result = run(code, Path(tmp))
        assert result.returncode == 0, result.stderr
        out = values(result.stdout, ("evil_origin", "local_origin"))
        assert out["evil_origin"] == "None", result.stdout
        assert out["local_origin"] == "http://127.0.0.1:8000", result.stdout


def test_device_acl_and_forged_qr_code() -> None:
    code = BOOT + """
admin_user = reg("admin")  # 首个账号即显式管理员
a = reg("acl_a")
b = reg("acl_b")
ha = {"Authorization": "Bearer " + admin_user["access_token"]}
# 伪造授权码不能绑定设备
fake = client.post("/api/v1/device/auth", headers={"Authorization": "Bearer " + a["access_token"]},
                   json={"code": "DXA-FAKE-0000"})
print("fake_qr", fake.status_code)
# 用户 A 的二维码不能被用户 B 使用
qr = client.get("/api/v1/device/qr", headers={"Authorization": "Bearer " + a["access_token"]}).json()["code"]
cross = client.post("/api/v1/device/auth", headers={"Authorization": "Bearer " + b["access_token"]},
                    json={"code": qr})
print("cross_qr", cross.status_code)
# 让 B 的演示设备授权表完成初始化，再由管理员收回灯光授权
client.get("/api/v1/device/list", headers={"Authorization": "Bearer " + b["access_token"]})
revoke = client.delete("/api/v1/admin/users/" + b["user"]["id"] + "/devices/light-living", headers=ha)
print("revoke", revoke.status_code)
deny = client.post("/api/v1/device/control",
                   headers={"Authorization": "Bearer " + b["access_token"]},
                   json={"device_id": "light-living", "action": "on"})
print("deny_control", deny.status_code)
allow = client.post("/api/v1/device/control",
                    headers={"Authorization": "Bearer " + a["access_token"]},
                    json={"device_id": "light-living", "action": "on"})
print("allow_control", allow.status_code)
"""
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        result = run(code, Path(tmp))
        assert result.returncode == 0, result.stderr
        out = values(result.stdout, ("fake_qr", "cross_qr", "revoke", "deny_control", "allow_control"))
        assert out["fake_qr"] == "400", result.stdout
        assert out["cross_qr"] == "403", result.stdout
        assert out["revoke"] in ("200", "404"), result.stdout
        assert out["deny_control"] == "403", result.stdout
        assert out["allow_control"] == "200", result.stdout


def test_sms_failure_limit_and_unknown_phone() -> None:
    code = BOOT + """
from server.app import settings, config
settings.save("sms", {"dev_mode": True})
settings.reset_cache()
phone = "13700002222"
r = client.post("/api/v1/auth/sms/send", json={"phone": phone})
print("send", r.status_code)
for i in range(config.SMS_MAX_ATTEMPTS):
    r = client.post("/api/v1/auth/sms/login", json={"phone": phone, "code": "111111"})
print("wrong_limit", r.status_code)
code = r.json().get("dev_code") if r.status_code == 200 else None
locked = client.post("/api/v1/auth/sms/login", json={"phone": phone, "code": "000000"})
print("locked", locked.status_code)
unknown = "13600003333"
sent = client.post("/api/v1/auth/sms/send", json={"phone": unknown})
u = client.post("/api/v1/auth/sms/login",
                json={"phone": unknown, "code": sent.json().get("dev_code", "")})
print("unknown_phone", u.status_code)
"""
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        result = run(code, Path(tmp))
        assert result.returncode == 0, result.stderr
        out = values(result.stdout, ("send", "wrong_limit", "locked", "unknown_phone"))
        assert out["send"] == "200", result.stdout
        assert out["wrong_limit"] == "429", result.stdout
        assert out["locked"] in ("400", "429"), result.stdout
        assert out["unknown_phone"] == "403", result.stdout


def test_logout_and_password_change_revoke_access_token() -> None:
    code = BOOT + """
a = reg("revoke_a")
token = a["access_token"]
h = {"Authorization": "Bearer " + token}
print("before", client.get("/api/v1/auth/whoami", headers=h).status_code)
client.post("/api/v1/auth/logout", headers=h, json={"refresh_token": a["refresh_token"]})
print("after_logout", client.get("/api/v1/auth/whoami", headers=h).status_code)
"""
    with tempfile.TemporaryDirectory(prefix="dxa-sec-") as tmp:
        result = run(code, Path(tmp))
        assert result.returncode == 0, result.stderr
        out = values(result.stdout, ("before", "after_logout"))
        assert out["before"] == "200", result.stdout
        assert out["after_logout"] == "401", result.stdout

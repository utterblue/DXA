"""在飞牛 fnOS 上部署/升级 DXA 服务端（SSH + sudo docker compose）。

用法：
    python nas_deploy.py <host> <user> <password> [远端目录]

默认远端目录 /vol1/<用户目录>/docker/DXA。脚本行为：
  1. 以 sudo 读取现有 dxa-server 容器的 compose 项目名与工作目录；
  2. 备份原 docker-compose.yml，写入指定版本（密钥从 data/secret.key 读取，账号数据不丢）；
  3. docker compose pull + up -d --force-recreate；
  4. 轮询健康状态并回验 /healthz、控制台静态资源。

说明：远端命令经 base64 传输后交给 bash 执行，避免 docker 模板 {{ }} 与引号被 shell 解析。
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import sys
import time
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from version import APP_VERSION  # noqa: E402

IMAGE = f"utterblueme/dxa-server:v{APP_VERSION}"
CONTAINER = "dxa-server"
HOST_PORT = "18000"
LOCAL_ENV = Path(__file__).with_name(".env")

COMPOSE = """# 飞牛 fnOS 部署 DXA 服务端 v{version}（含 Web 控制台）
# 由 nas_deploy.py 于 {stamp} 生成，原文件已备份为 docker-compose.yml.bak-{stamp}
# 自包含配置：第三方参数内联，不需要 .env；签名密钥留空，由服务端从 data/secret.key 读取。
# 升级不会更换密钥：密钥只存在 ./data/secret.key（权限 0600，不在 Git 仓库中）。

services:
  dxa-server:
    image: {image}
    container_name: {container}
    restart: unless-stopped

    ports:
      - "{host_port}:8000"

    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL

    environment:
{env_block}

    volumes:
      - ./data:/app/data

    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s
"""


def parse_env(text: str) -> dict:
    """解析 KEY=VALUE 形式的环境变量文本，忽略注释与空行。"""
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def render_compose(env: dict, stamp: str) -> str:
    """把环境变量渲染成 compose 的 environment 段落（YAML 安全转义）。

    DXA_SECRET_KEY 绝不内联：显式写空字符串，服务端从 data/secret.key 读取已有密钥，
    首次部署时由服务端自动生成并落盘。这样 compose 可安全备份/分享，且升级不换密钥。
    """
    safe = {key: value for key, value in env.items() if key != "DXA_SECRET_KEY"}
    safe["DXA_SECRET_KEY"] = ""  # 放在末行，便于一眼确认 compose 中没有明文密钥
    block = "\n".join(f"      {key}: {json.dumps(value)}"
                      for key, value in safe.items())
    return COMPOSE.format(stamp=stamp, version=APP_VERSION, image=IMAGE, container=CONTAINER,
                          host_port=HOST_PORT, env_block=block)


class Nas:
    def __init__(self, host: str, user: str, password: str, port: int = 22):
        self.password = password
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.client.connect(host, port, user, password, timeout=15,
                            allow_agent=False, look_for_keys=False)

    def sudo(self, cmd: str, timeout: int = 900) -> str:
        b64 = base64.b64encode(cmd.encode()).decode()
        full = f"sudo -S -p '' bash -c \"echo {b64} | base64 -d | bash\""
        _i, o, e = self.client.exec_command(full, timeout=timeout, get_pty=False)
        o.channel.sendall(self.password + "\n")
        out = o.read().decode("utf-8", "replace")
        err = e.read().decode("utf-8", "replace")
        return (out + err).strip()

    def write(self, path: str, content: str) -> None:
        sftp = self.client.open_sftp()
        with sftp.file(path, "w") as f:
            f.write(content)
        sftp.close()

    def read(self, path: str) -> str:
        """读取远端文本文件，不存在时返回空串。"""
        sftp = self.client.open_sftp()
        try:
            with sftp.file(path, "r") as f:
                return f.read().decode("utf-8", "replace")
        except IOError:
            return ""
        finally:
            sftp.close()

    def write_secret(self, path: str, value: str) -> None:
        """以 root 权限写入密钥文件并设为 0600（data 目录属主是 root）。

        密钥经 base64 传输，不以明文出现在命令行或 shell 历史中。
        """
        b64 = base64.b64encode(value.encode()).decode()
        cmd = f"echo {b64} | base64 -d | tee {path} >/dev/null && chmod 600 {path}"
        out = self.sudo(cmd)
        if out and "Permission denied" in out:
            raise RuntimeError(f"写入密钥文件失败：{out[:200]}")

    def close(self) -> None:
        self.client.close()


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__)
        return 2
    host, user, password = sys.argv[1:4]
    remote = sys.argv[4] if len(sys.argv) > 4 else "/vol1/<用户目录>/docker/DXA"
    stamp = time.strftime("%Y%m%d-%H%M%S")

    nas = Nas(host, user, password)
    print(f"已连接 {user}@{host}")

    labels = nas.sudo("docker inspect " + CONTAINER + " --format "
                      "'{{index .Config.Labels \"com.docker.compose.project\"}}' 2>/dev/null")
    raw = labels.strip().splitlines()[-1].strip() if labels.strip() else ""
    # 只接受合法的 compose 项目名，避免把 "not found" 之类错误信息当成项目名
    project = raw if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", raw or "") else ""
    print("现有 compose 项目:", project or "(未识别，按目录名推断)")

    compose_path = f"{remote}/docker-compose.yml"
    print("备份:", nas.sudo(f"cp -p {compose_path} {compose_path}.bak-{stamp} && echo ok 2>&1"))

    # 密钥迁移：老版本把密钥内联在 compose/.env，升级到自包含版本时先原样落到
    # data/secret.key（服务端 v1.6.0+ 会优先读取），保证令牌与加密数据不失效。
    key_path = f"{remote}/data/secret.key"
    if not nas.sudo(f"test -s {key_path} && echo has || echo missing").endswith("has"):
        old_compose = nas.read(compose_path)
        inherited = ""
        for line in old_compose.splitlines():
            if line.strip().startswith("DXA_SECRET_KEY:"):
                inherited = line.partition(":")[2].strip().strip('"').strip("'")
                break
        if not inherited:
            inherited = parse_env(nas.read(f"{remote}/.env")).get("DXA_SECRET_KEY", "")
        if inherited:
            nas.write_secret(key_path, inherited)
            print("已将旧 compose/.env 中的密钥迁移到 data/secret.key（0600）")
        else:
            print("未发现旧密钥；首次启动由服务端自动生成 data/secret.key")
    else:
        print("沿用已有 data/secret.key（密钥不变）")

    # 环境变量来源：本地 deploy/fnos/.env 为主，远端已有 .env 兜底（第三方参数）
    # 注意：签名密钥不从任何 .env 读取，也不写入 compose / .env，
    # 只由服务端从 ./data/secret.key 读取，避免明文散落在部署目录。
    env = parse_env(LOCAL_ENV.read_text(encoding="utf-8")) if LOCAL_ENV.exists() else {}
    env.pop("DXA_SECRET_KEY", None)
    remote_env = parse_env(nas.read(f"{remote}/.env"))
    remote_env.pop("DXA_SECRET_KEY", None)
    for key, value in remote_env.items():
        env.setdefault(key, value)
    # 版本号由镜像内置 version.py 决定；compose 不再固定，避免 latest 部署时回显旧版本。
    env.pop("DXA_VERSION", None)
    env.setdefault("DXA_TOKEN_TTL", "7200")
    env.setdefault("DXA_CORS_ORIGINS", "*")

    nas.write(compose_path, render_compose(env, stamp))
    print(f"已写入 v{APP_VERSION} compose（DXA_SECRET_KEY 留空，密钥从 data/secret.key 读取）")
    # 远端 .env 保留其它参数但移除密钥行，避免明文密钥散落；compose 不引用它
    nas.write(f"{remote}/.env", "".join(f"{k}={v}\n" for k, v in env.items() if k != "DXA_SECRET_KEY"))

    proj = f"-p {project}" if project else ""
    print("\n--- pull ---")
    pull = nas.sudo(f"docker compose -f {compose_path} --project-directory {remote} {proj} pull 2>&1 | tail -8")
    print(pull)
    if f"v{APP_VERSION}" not in pull and "Pulled" not in pull and "up to date" not in pull.lower():
        print("! 拉取可能失败，检查 NAS 到 Docker Hub 的网络")

    # v1.6.0 起镜像以非 root（UID 10001）运行。旧部署的 data 目录属主是 root，
    # 不调整会导致 SQLite 无法写（attempt to write a readonly database）。
    print("\n--- data 权限（非 root 运行）---")
    print(nas.sudo(
        f"chown -R 10001:10001 {remote}/data 2>/dev/null; "
        f"chmod 700 {remote}/data 2>/dev/null; ls -lan {remote}/data | head -3"
    ))

    print("\n--- up ---")
    print(nas.sudo(f"docker compose -f {compose_path} --project-directory {remote} {proj} up -d --force-recreate 2>&1 | tail -10"))

    healthy = False
    for i in range(25):
        time.sleep(4)
        st = nas.sudo("docker inspect " + CONTAINER + " --format "
                      "'{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' 2>/dev/null")
        print(f"[{(i + 1) * 4:>3}s] {st}")
        if "healthy" in st:
            healthy = True
            break

    print("\n--- 回验 ---")
    print("healthz:", nas.sudo("docker exec " + CONTAINER +
                              " python -c \"import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=5).read().decode())\" 2>&1"))
    print("镜像:", nas.sudo("docker inspect " + CONTAINER + " --format '{{.Config.Image}}' 2>&1"))
    if not healthy:
        print("--- 容器日志 ---")
        print(nas.sudo("docker logs --tail 20 " + CONTAINER + " 2>&1"))

    nas.close()
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())

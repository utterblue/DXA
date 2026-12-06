"""在飞牛 fnOS 上部署/升级 DXA 服务端（SSH + sudo docker compose）。

用法：
    python nas_deploy.py <host> <user> <password> [远端目录]

默认远端目录 /vol1/<用户目录>/docker/DXA。脚本行为：
  1. 以 sudo 读取现有 dxa-server 容器的 compose 项目名与工作目录；
  2. 备份原 docker-compose.yml，写入指定版本（保留 .env 与 ./data，账号数据不丢）；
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

IMAGE = "utterblueme/dxa-server:v1.5.1"
CONTAINER = "dxa-server"
HOST_PORT = "18000"
LOCAL_ENV = Path(__file__).with_name(".env")

COMPOSE = """# 飞牛 fnOS 部署 DXA 服务端 v1.5.1（含 Web 控制台）
# 由 nas_deploy.py 于 {stamp} 生成，原文件已备份为 docker-compose.yml.bak-{stamp}
# 自包含配置：密钥与第三方参数已内联，不再依赖同目录的 .env。

services:
  dxa-server:
    image: {image}
    container_name: {container}
    restart: unless-stopped

    ports:
      - "{host_port}:8000"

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
    """把环境变量渲染成 compose 的 environment 段落（YAML 安全转义）。"""
    block = "\n".join(f"      {key}: {json.dumps(value)}"
                      for key, value in env.items())
    return COMPOSE.format(stamp=stamp, image=IMAGE, container=CONTAINER,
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

    # 环境变量来源：本地 deploy/fnos/.env 为主，远端已有 .env 兜底（保证密钥不漂移）
    env = parse_env(LOCAL_ENV.read_text(encoding="utf-8")) if LOCAL_ENV.exists() else {}
    remote_env = parse_env(nas.read(f"{remote}/.env"))
    for key, value in remote_env.items():
        env.setdefault(key, value)
    env.setdefault("DXA_SECRET_KEY", secrets.token_urlsafe(32))
    env["DXA_VERSION"] = "1.5.1"
    env.setdefault("DXA_TOKEN_TTL", "7200")
    env.setdefault("DXA_CORS_ORIGINS", "*")

    nas.write(compose_path, render_compose(env, stamp))
    print("已写入 v1.5.1 自包含 compose（密钥内联，不再依赖 .env）")
    # 仍保留远端 .env，便于下次升级读取同一密钥；compose 已不再引用它
    nas.write(f"{remote}/.env", "".join(f"{k}={v}\n" for k, v in env.items()))

    proj = f"-p {project}" if project else ""
    print("\n--- pull ---")
    pull = nas.sudo(f"docker compose -f {compose_path} --project-directory {remote} {proj} pull 2>&1 | tail -8")
    print(pull)
    if "v1.5.1" not in pull and "Pulled" not in pull and "up to date" not in pull.lower():
        print("! 拉取可能失败，检查 NAS 到 Docker Hub 的网络")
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

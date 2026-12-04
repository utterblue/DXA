# DXA 部署与运行指南

## 服务端（Docker）

1. 在项目根目录复制 `.env.example` 为 `.env`，至少修改 `DXA_SECRET_KEY`。
2. 执行 `docker compose up -d --build`。
3. 验证：`curl http://127.0.0.1:8000/healthz` 返回 `{"status":"ok"}`。
4. 数据卷 `dxa-data` 持久化 SQLite 数据库；路径为容器内 `/app/data/dxa.db`。
5. 查看日志：`docker compose logs -f dxa-server`。

端口、CORS、第三方 API 均通过环境变量配置，详见 `.env.example`。生产环境必须：修改随机密钥、使用 HTTPS/WSS 反向代理、限制 CORS 来源、启用日志收集与告警。

## 服务端（本地调试）

```bash
pip install -r server/requirements.txt
cd server
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

数据库会在首次启动时自动建表并写入 `server/data/dxa.db`，可通过 `DXA_DATA_DIR` 覆盖。

## 客户端（Windows 10/11）

1. 安装 Python 3.10+，勾选 “Add Python to PATH”。
2. 运行 `client\run_client.bat`（或 `python client/dxa_client.py`）。
3. 首次启动注册/登录账号，按向导填写城市、语言、音色、置顶偏好和演示授权码。
4. 点击麦克风或按 `Alt+V` 发起语音；未安装 `sounddevice` 时使用演示指令，安装后可录制真实音频。
5. 客户端配置保存在 `%USERPROFILE%\.dxa\client.json`，包含令牌；请勿在共享电脑上泄露该文件。

可选增强：

```bash
pip install sounddevice keyboard
```

`keyboard` 提供真正的全局热键；未安装时 `Alt+V` 仅在客户端获得焦点时生效。

## 已知边界

- 小米扫码授权与设备 token 当前为演示实现，生产须替换为官方 SDK 与真实局域网设备发现协议。
- TTS 未配置时播放占位提示音，不是真实语音合成；ASR 未配置时客户端走演示输入。
- SQLite 适合单机/演示；多实例水平扩展时请按任务书切换 PostgreSQL + Redis。

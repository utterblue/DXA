# DXA 部署与运行指南（v1.6.0）

## 1. 服务端

### 1.1 Docker Compose（推荐，自包含无需 .env）

```bash
cd DXA
# docker-compose.yml 已内联全部参数，不需要 .env；DXA_SECRET_KEY 可留空，首次启动自动生成
docker compose up -d
curl http://127.0.0.1:8000/healthz
# {"status":"ok","service":"dxa-server","version":"1.6.0","uptime_seconds":3}
```

数据卷 `dxa-data` 持久化 `/app/data`（SQLite 数据库与 TTS/ASR 缓存）。

需要从源码构建镜像时，叠一层构建覆盖文件（端口、卷、环境变量仍取自 `docker-compose.yml`）：

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

### 1.2 直接使用镜像

```bash
docker run -d --name dxa-server -p 8000:8000 \
  -e DXA_SECRET_KEY="$(openssl rand -hex 32)" \
  -e DXA_TOKEN_TTL=7200 \
  -v dxa-data:/app/data \
  --restart unless-stopped \
  utterblueme/dxa-server:v1.6.0
```

镜像标签：

- `utterblueme/dxa-server:v1.6.0`（固定版本，推荐生产使用）
- `utterblueme/dxa-server:latest`

镜像体积约 180MB：v1.4.0 移除了 faster-whisper 与本地模型（此前约 600MB），
只保留内置 Edge 语音（依赖约 13MB）。语音识别在「系统配置 → 语音识别」配置云端接口即可，
未配置时不会影响其他功能。

### 1.3 飞牛 fnOS

推荐目录 `/vol1/<用户目录>/docker/DXA`（飞牛「Docker」文件夹下按项目名建子目录）。

**方式一：SSH 一键部署/升级（推荐）**

```bash
python deploy/fnos/nas_deploy.py <NAS_IP> <SSH用户> <SSH密码> /vol1/<用户目录>/docker/DXA
```

脚本会：读取现有 compose 项目 → 备份旧 `docker-compose.yml` → 写入当前版本的**自包含** compose
（密钥等参数从本地 `deploy/fnos/.env` 读取并内联，远端已有 `.env` 兜底，保证升级不换密钥）→
`docker compose pull` + `up -d --force-recreate` → 轮询健康状态并回验 `/healthz` 与 `/assets/console.js`。
`./data` 保持不变，已注册账号与历史数据不会丢。
飞牛账号通常不在 `docker` 组，脚本用 `sudo` 执行并自动喂密码。

**方式二：飞牛图形界面**

1. 飞牛「Docker」→「项目」→ 选中已有 DXA 项目 →「重新部署」，或新建项目指向 `/vol1/<用户目录>/docker/DXA`
2. 把 `deploy/fnos/docker-compose.yml` 内容粘贴进去（自包含，**不需要 `.env`**；建议先改 `DXA_SECRET_KEY`，不填写也会自动生成随机密钥）
3. 部署后访问 `http://<NAS_IP>:18000/`

**升级已有部署时务必重建**：只重启不会换镜像，必须 `pull` + `--force-recreate`（图形界面里点「重新部署」）。

4. 访问 `http://<NAS_IP>:18000/` 看到登录页即成功；`/healthz` 返回 ok
5. 客户端服务端地址填 `http://<NAS_IP>:18000`
6. 浏览器升级后若仍看到旧页面，按 `Ctrl+F5` 强制刷新清缓存

主机端口冲突时只改 Compose 里 `18000:8000` 的左侧，右侧 `8000` 是容器端口，健康检查依赖它。

### 1.4 本地运行（开发）

```bash
pip install -r server/requirements.txt
cd server
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

## 2. 环境变量

| 变量 | 默认 | 说明 |
|------|------|------|
| `DXA_SECRET_KEY` | 自动随机生成 | 令牌签名与设备凭证加密。未设置时随机生成并存入 `data/secret.key`；建议显式指定，多副本部署必须一致 |
| `DXA_TOKEN_TTL` | 7200 | 访问令牌有效期（秒） |
| `DXA_CORS_ORIGINS` | `*` | 允许的跨域来源，生产建议改成具体域名 |
| `DXA_DATA_DIR` | `/app/data` | 数据目录（SQLite、缓存） |
| `DXA_VERSION` | `1.6.0` | 版本号；必须与 image tag 一致，v1.6.1 起可留空 |
| `DXA_ADMIN_USER` | admin | 运维接口管理员账号名（首个注册账号也视为管理员） |
| `DXA_LLM_API_BASE/KEY/MODEL` | 空 / gpt-4o-mini | OpenAI 兼容大模型 |
| `DXA_LLM_TIMEOUT/RETRIES` | 20 / 2 | 大模型超时与重试次数 |
| `DXA_ASR_API_BASE/KEY/MODEL` | 空 / whisper-1 | 语音识别（兼容 OpenAI Whisper）；不配置则只能文字对话 |
| `DXA_TTS_API_BASE/KEY/MODEL/VOICE` | 空 / 空 / 空 / zh-CN-XiaoxiaoNeural | 语音合成；地址与 Key 都为空时用内置免费 Edge 语音 |
| `DXA_TTS_EDGE_FALLBACK` | 1 | 设 `0` 关闭内置 Edge 语音，只允许第三方接口 |
| `DXA_SMS_PROVIDER/API_KEY` | 空 | 短信网关（POST JSON `{phone, code, text}`） |
| `DXA_SMS_DEV_MODE` | 0 | 开发模式：验证码直接返回并写日志。**等同免密登录**，仅本机自测开启 |
| `DXA_SMS_CODE_TTL` | 300 | 验证码有效期（秒） |
| `DXA_TRAFFIC_API/API_KEY` | 空 | 路况网关；为空时按高峰规则估算 |

能力自检：`GET /api/v1/admin/capabilities` 会返回各项是否可用，客户端据此决定是否提示语音能力缺失。

## 3. 客户端

### 3.1 安装包

从 [GitHub Releases](https://github.com/utterblue/DXA/releases) 下载最新 `DXA-Windows-Client-v1.6.0.zip`，内含：

- `DXA-Client.exe`：内置 Python 运行时、Tkinter、sounddevice、keyboard、pystray/Pillow
- `使用说明.txt`

首次运行若提示“Windows 已保护你的电脑”，选择“更多信息”→“仍要运行”。

### 3.2 源码运行

```bash
client\run_client.bat
```

脚本会优先打开已打包 exe，否则自动寻找带 Tkinter 的 Python 解释器。手动安装依赖：

```bash
pip install -r client/requirements.txt
python client/dxa_client.py
```

### 3.3 首次登录

1. 服务端地址：`http://<NAS_IP>:<端口>`（默认 `http://127.0.0.1:8000`）
2. 选择“账号登录 / 注册 / 手机验证码”
3. 注册需两次输入密码
4. 登录后完成城市、常用地点、语言、音色、置顶、唤醒词、快捷键、儿童模式配置
5. 在“设备授权”中获取授权码完成设备绑定

配置文件：`%USERPROFILE%\.dxa\client.json`（含令牌与偏好，请勿在共享电脑上泄露）。
删除该文件可重置全部本地配置。

### 3.4 使用要点

- 点击麦克风或按快捷键（默认 `Alt+V`）说话，静音约 0.8 秒自动结束，最长 15 秒
- 说话时再次点击麦克风可提前结束；播报时点“停止”可打断，点“重播”重新播放上一回答
- 窗口右上角关闭按钮 → 隐藏到系统托盘；托盘右键可“显示主界面 / 开始说话 / 退出 DXA”
- “更多”菜单：历史、技能、提醒、场景、设备授权、登录与账号、设置、回答反馈
- 免打扰时段内不播报，提醒弹窗仍会显示
- 音乐播放需在设置中指定本地音乐目录（wav/mp3）

## 4. 运维

- 健康检查：`GET /healthz`
- 指标：`GET /api/v1/admin/metrics`（Prometheus 文本格式）
- 日志/告警：`GET /api/v1/admin/logs`、`GET /api/v1/admin/alerts`
- 未处理异常会自动写入告警表
- 备份：备份数据卷中的 `dxa.db` 即可（含用户、日志、提醒、备忘、场景、设备状态）

## 5. 升级

```bash
docker compose pull
docker compose up -d --force-recreate
```

SQLite 表结构变更通过 `db.py` 中的幂等迁移自动补齐列，不会删除已有数据。

**从 v1.5.x 升级到 v1.6.0（重要）**：v1.6.0 镜像改为非 root 用户（UID `10001`）运行，
旧的 `data` 目录属主是 root，直接升级会启动失败并报
`sqlite3.OperationalError: attempt to write a readonly database`。升级前先调整属主：

```bash
sudo chown -R 10001:10001 ./data
sudo chmod 700 ./data
```

`deploy/fnos/nas_deploy.py` 已自动执行这一步；手动 compose 升级时需要自己执行。

`DXA_VERSION` 必须与 `image` 的 tag 一致（`latest` 当前对应 `1.6.0`）。
v1.6.1 起镜像已支持空值回退，届时可留空或删除该行；v1.6.0 镜像填空值会导致启动失败。

## 6. 故障排查

| 现象 | 处理 |
|------|------|
| 浏览器打不开主页 | 确认端口映射：`docker ps` 看 `0.0.0.0:18000->8000/tcp` |
| 客户端 `WinError 10061` | 服务端地址端口与映射不一致，或服务端未启动 |
| 客户端 `No module named 'tkinter'` | 使用了旧 exe，改用 v1.6.0 发布包内 exe |
| 语音识别 503 | 服务端未配置 ASR；可先用文字输入 |
| 没有声音播报 | 未配置 TTS（客户端会提示仅显示文字），或处于免打扰时段 |
| 设备控制 403 | 未完成设备授权，去“设备授权”绑定 |
| 手机验证码没收到 | 未接短信网关时短信接口返回 503；本机自测可临时设 `DXA_SMS_DEV_MODE=1`，验证码会随接口返回 |

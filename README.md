# DXA · 桌面语音助手（Desktop Voice Assistant）

DXA 是一套仿小爱音箱能力的 **C/S 架构语音助手**：Windows 桌面客户端负责登录、置顶、录音、语音播放、局域网设备控制；Docker 服务端负责鉴权、意图路由、大模型/天气/时间工具调用、指令日志与统计。

> 项目依据《仿小爱音箱 C/S 架构语音助手软件开发任务书》V1.0 实现，完整任务书见 [`docs/软件开发任务书.md`](docs/软件开发任务书.md)。

## 功能现状

| 模块 | 已实现 | 说明 |
|------|--------|------|
| C 端登录与首次配置 | ✅ | 注册/登录、城市/语言/音色/置顶偏好、模拟小米扫码授权 |
| C 端桌面置顶与热键 | ✅ | 窗口置顶切换、`Alt+V` 录音（安装 `keyboard` 后支持全局热键） |
| C 端语音与文字问答 | ✅ | 按钮/热键录音 → 服务端识别/问答 → 文字 + 语音同步反馈 |
| C 端设备控制 | ✅ | 设备列表、双击开关、控制结果上报；离线时用本地缓存设备 |
| C 端历史与设置 | ✅ | 指令历史、偏好修改、本地配置持久化 |
| S 端账号与鉴权 | ✅ | 注册、登录、访问令牌、刷新令牌、密码 PBKDF2 哈希 |
| S 端语义路由 | ✅ | 时间、天气、计算、设备、提醒、播放、开放问答等意图 |
| S 端工具与大模型 | ✅ | Open-Meteo 天气；可选 OpenAI 兼容 ASR / LLM / TTS |
| S 端日志与统计 | ✅ | 指令记录、成功率和意图分布概览 |
| S 端 Docker 部署 | ✅ | `Dockerfile` + `docker-compose.yml` + 健康检查 |
| 声纹识别 / 音乐版权接入 / 米家生产授权 | ⏳ | 任务书中 P2 或依赖官方权限，后续迭代 |

## 目录结构

```
DXA/
├── README.md                  # 本文件
├── docker-compose.yml          # 服务端容器编排
├── .env.example                # 环境变量模板
├── docs/
│   ├── 软件开发任务书.md        # 需求与验收依据
│   ├── API.md                  # 接口说明
│   ├── DEPLOYMENT.md           # 部署与客户端运行指南
│   └── prototypes/             # C 端 / S 端网页原型
├── server/                     # FastAPI 服务端
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py             # 路由与主链路
│       ├── config.py           # 环境变量配置
│       ├── db.py               # SQLite 数据结构
│       ├── security.py         # 哈希、令牌、凭证加密
│       ├── schemas.py          # 请求模型
│       └── services.py         # 意图、工具、外部 API 封装
├── client/
│   ├── dxa_client.py           # Tkinter 桌面客户端（单文件）
│   ├── run_client.bat          # Windows 启动脚本
│   └── requirements.txt        # 可选增强依赖
└── tests/test_smoke.py         # 服务端冒烟测试
```

## 快速开始

### 1. 启动服务端

```bash
cp .env.example .env      # Windows 可手动复制并改名
docker compose up -d --build
curl http://127.0.0.1:8000/healthz
```

不安装 Docker 时也可本地运行：

```bash
pip install -r server/requirements.txt
cd server
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### 2. 启动客户端

```bash
# Windows
client\run_client.bat
# 或
python client/dxa_client.py
```

首次启动会提示登录；注册账号后完成所在地/音色/置顶配置即可使用。点击麦克风或按 `Alt+V`，说出“今天北京天气怎么样”或“把空调调到 26 度”。

安装了真实麦克风支持后，可启用录音：

```bash
pip install sounddevice keyboard
```

未安装时客户端使用演示语音输入，问答与控制链路仍可完整联调。

### 3. 配置第三方能力

复制 `.env.example` 为 `.env`，按需填写 OpenAI 兼容的 `DXA_LLM_API_BASE / DXA_LLM_API_KEY`、`DXA_ASR_API_BASE / DXA_ASR_API_KEY`、`DXA_TTS_API_BASE / DXA_TTS_API_KEY`。密钥只存在服务端环境变量中，不会下发到客户端。

未配置时：开放问答返回规则提示；ASR 明确报“未配置”；TTS 返回可播放的占位提示音，便于端到端联调。天气使用 Open-Meteo 公开接口，不可用时返回明确降级信息。

## 架构与链路

```
[Windows 客户端] --HTTP/JSON--> [FastAPI 服务端] --工具/大模型 API--> [外部服务]
       |                               |
       |--局域网设备控制-----------------+--SQLite（用户/日志/设备授权）
```

- **问答链路**：客户端采集/上传 → 服务端意图分类 → 工具或大模型生成回答 → 返回文本与语音地址 → 客户端同步显示与播放 → 写入指令日志。
- **设备链路**：扫码授权后由客户端在本地局域网控制设备，控制结果上报服务端记录；未联网时客户端使用本地缓存设备列表降级。
- **安全边界**：密码 PBKDF2 哈希；令牌服务端签发；设备凭证服务端加密存储；第三方密钥不落地客户端。

## 接口概览

主要接口见 [`docs/API.md`](docs/API.md)：`/api/v1/auth/*`、`/api/v1/user/profile`、`/api/v1/voice/*`、`/api/v1/assistant/query`、`/api/v1/device/*`、`/api/v1/history`、`/api/v1/admin/overview`。

## 里程碑映射

- **M1 需求与原型**：任务书 + C/S 网页原型（已完成）
- **M2 账号与框架**：登录、资料、客户端主窗口、服务端骨架（本仓库）
- **M3 语音问答**：录音、ASR/TTS 接口、意图路由、工具/大模型（本仓库，外部服务可配置）
- **M4 设备控制**：模拟扫码授权、设备列表与控制、状态上报（本仓库；生产需接入米家官方 SDK）
- **M5/M6**：闹钟、备忘、场景联动、安装包、性能与安全验收（后续迭代）

## 许可

仅供学习与原型验证。接入商业大模型、音乐或米家官方能力时，请遵守各服务条款并取得相应授权。

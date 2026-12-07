# DXA · 桌面语音助手

DXA 是一套**仿小爱音箱体验**的 C/S 架构语音助手：Windows 桌面客户端负责唤醒、录音、播报与设备控制，
Docker 服务端负责鉴权、意图识别、天气时间提醒等工具调用、大模型问答、语音识别与合成、指令日志，
以及一个不用装客户端就能用的 Web 控制台。

- **客户端**：一个 exe，常驻托盘，按快捷键或喊唤醒词说话，答完先应一声「我在」再收音
- **服务端**：一条 `docker compose up -d` 起服务，**compose 自包含，不需要 `.env`**
- **语音**：语音合成零配置可用（内置免费 Edge 语音）；语音识别填一个免费云接口即可

> 当前版本 **v1.6.2**｜镜像 `utterblueme/dxa-server:v1.6.2`（约 180 MB）｜客户端 `DXA-Windows-Client-v1.6.2.zip`
>
> 需求依据 [`docs/软件开发任务书.md`](docs/软件开发任务书.md)，逐条实现情况见 [`docs/需求实现对照.md`](docs/需求实现对照.md)。

> **v1.6.2 部署要点**：CORS 默认只放行本机，公网部署请把 `DXA_CORS_ORIGINS` 改成实际域名；
> 第三方密钥用 AES-GCM 加密落库，如需换主密钥请同时设置 `DXA_CREDENTIAL_PREVIOUS_KEYS` 以解密历史数据；
> Home Assistant 实体同步后需在 Web 控制台「系统运维 → 用户设备」显式分配，其他用户看不到未分配的实体；
> 短信开发模式仅限本机联调，公网请接入真实网关并保持 `DXA_SMS_ALLOW_UNKNOWN=0`。
> **从 v1.5 系列升级到 v1.6 起**：镜像改为非 root（UID `10001`）运行，升级前需
> `sudo chown -R 10001:10001 ./data`，否则会报 `attempt to write a readonly database`；
> `deploy/fnos/nas_deploy.py` 已自动处理这一步。
> tag `v*` 推送后，GitHub Actions 会自动构建并推送多架构镜像到 Docker Hub（需在仓库 Secret 中配置
> `DOCKERHUB_USERNAME` 与 `DOCKERHUB_TOKEN`）。

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=utterblue/DXA&type=Date)](https://star-history.com/#utterblue/DXA&Date)

## 目录

- [功能一览](#功能一览)
- [界面](#界面)
- [安装：Docker 部署服务端](#安装docker-部署服务端)
  - [方式一：docker compose（推荐）](#方式一docker-compose推荐)
  - [方式二：docker run 一条命令](#方式二docker-run-一条命令)
  - [方式三：从源码构建镜像](#方式三从源码构建镜像)
- [首次使用](#首次使用)
- [安装 Windows 客户端](#安装-windows-客户端)
- [配置说明](#配置说明)
- [语音能力：免费方案怎么配](#语音能力免费方案怎么配)
- [城市、天气与时间](#城市天气与时间)
- [接入 Home Assistant](#接入-home-assistant)
- [架构与项目结构](#架构与项目结构)
- [开发与测试](#开发与测试)
- [发布新版本到 GitHub Release](#发布新版本到-github-release)
- [常见问题](#常见问题)
- [能力边界](#能力边界)
- [Star History](#star-history)

## 功能一览

### 说话与问答

| 能力 | 说明 |
|---|---|
| 语音唤醒 | 自定义唤醒词，说「小爱同学」即被叫醒；先应答「我在 / 诶 / 在呢」，应答结束再收音；一句话带指令（「小爱同学，今天天气怎么样」）可直接执行 |
| 免打扰时段 | 设定时间段内不主动播报，唤醒仍可手动触发 |
| 语音识别 | 兼容 OpenAI Whisper 协议，推荐硅基流动 SenseVoiceSmall（中文强）或 Groq whisper-large-v3-turbo；结果按音频哈希缓存，同一句不重复计费 |
| 语音合成 | 内置免费 Edge 语音（与 Edge 浏览器同款引擎），也可换 CosyVoice / OpenAI TTS；第三方失败自动回落到 Edge |
| 播报体验 | 文字 + 分段流式语音、随时停止播报、重播、建议追问 |
| 意图覆盖 | 时间日期、天气与空气质量、日历节假日、计算、单位换算、翻译、提醒/闹钟/倒计时、备忘、媒体播放、设备控制、场景联动、路况、限行、找手机、百科、自定义技能 |
| 多轮对话 | 会话上下文与指代消解（「那明天呢」「把灯调暗一点」） |
| 声纹标注 | 本地频谱特征登记家庭成员，对话里标注说话人（轻量方案，非商用声纹） |

### 客户端

| 能力 | 说明 |
|---|---|
| 登录与多账号 | 账号密码 / 手机验证码登录与注册（两次确认），记住登录，多账号一键切换 |
| 城市选择 | 「省 → 市 → 县区」三级联动，支持汉字、全拼、首字母搜索（`海淀` / `haidian` / `hd`），**不允许手工填写** |
| 双向同步 | 服务端改过城市/唤醒词/免打扰后，客户端启动、登录、打开设置、每分钟轮询都会自动同步；离线修改先落盘，联网后补传 |
| 快捷键 | 点击输入框后**直接按组合键**即录制（Ctrl/Alt/Shift + 任意键或 F1~F24），窗口内与全局热键同时生效 |
| 桌面常驻 | 一键置顶、关闭即隐藏到托盘，托盘菜单显示/说话/退出 |
| 录音体验 | 按钮或快捷键触发，RMS 静音自动结束 + 15 秒超时保护，实时电平提示 |
| 历史与导出 | 服务端历史检索、CSV 导出、清空服务端历史或本地缓存 |
| 离线降级 | 断网仍可查本地时间、控制已缓存设备 |

### 服务端与 Web 控制台

| 能力 | 说明 |
|---|---|
| 账号与安全 | 注册/登录/短信验证码/令牌签发刷新/注销，PBKDF2 密码哈希、HMAC 令牌、设备凭证加密存储 |
| 系统配置 | 页面里改大模型、语音识别、语音合成、短信、路况、Home Assistant，**保存即生效，不用重启容器**；密钥只写不读 |
| 设备与场景 | 8 类内置演示设备，开关/亮度/温度/模式/音量；回家、睡眠、离家、观影、起床 + 自定义场景 |
| 提醒与备忘 | 服务端持久化，客户端到点弹窗 + 语音播报 + 稍后提醒 |
| 自定义技能 | 关键词命中优先于大模型，可增删改查与启停 |
| 指令记录 | 指令、意图、耗时、状态、会话、说话人、反馈，可检索导出与统计 |
| 运维面板 | 健康检查、系统总览、日志查询、告警、Prometheus 指标、能力自检 |
| 区划数据 | 内置 34 省 / 370 市 / 2875 区县，天气、空气质量、时区、限行统一按所选区县坐标查询 |

## 界面

Web 控制台（浏览器打开 `http://<服务器IP>:8000/`，飞牛等 NAS 部署示例为 `:18000`）：

![Web 控制台](docs/screenshots/web-console.png)
![设备管理](docs/screenshots/web-console-devices.png)

城市是三级选择加拼音索引，网页端与客户端一致：

![城市选择](docs/screenshots/web-console-city.png)

客户端设置：城市只读选择，快捷键点击后直接按键录制。

![客户端设置](docs/screenshots/client-settings-hotkey.png)

## 安装：Docker 部署服务端

### 前置条件

- 一台常开的机器：NAS、小主机、云服务器都行，x86_64 或 arm64
- 已安装 Docker 与 Docker Compose v2（`docker compose version` 有输出即可）
- 容器能访问外网（天气走 Open-Meteo，内置语音走微软 Edge 语音服务）

### 方式一：docker compose（推荐）

新建一个目录，把下面整段保存为 `docker-compose.yml`：

```yaml
services:
  dxa-server:
    image: utterblueme/dxa-server:v1.6.2
    container_name: dxa-server
    restart: unless-stopped

    # 左边是宿主机端口，右边 8000 是容器端口（右边不要改）。
    # 8000 被占用就只改左边，例如 "18000:8000"，访问地址同步改。
    ports:
      - "8000:8000"

    environment:
      # ── 必改：令牌签名与凭证加密密钥（openssl rand -hex 32 生成，改完别再改）──
      DXA_SECRET_KEY: ""          # 留空自动生成随机密钥，建议改成 openssl rand -hex 32
      DXA_VERSION: "1.6.2"        # 必须与 image tag 一致；后续版本起可留空
      DXA_TOKEN_TTL: "7200"
      DXA_ADMIN_USER: "admin"
      DXA_CORS_ORIGINS: "*"

      # ── 语音识别（可选，留空只能文字对话，之后可在控制台「系统配置」填）──
      DXA_ASR_API_BASE: ""
      DXA_ASR_API_KEY: ""
      DXA_ASR_MODEL: "FunAudioLLM/SenseVoiceSmall"

      # ── 语音合成（可选，留空自动用内置免费 Edge 语音）──
      DXA_TTS_API_BASE: ""
      DXA_TTS_API_KEY: ""
      DXA_TTS_MODEL: ""
      DXA_TTS_VOICE: "zh-CN-XiaoxiaoNeural"
      DXA_TTS_EDGE_FALLBACK: "1"

      # ── 大模型（可选，留空只用内置规则）──
      DXA_LLM_API_BASE: ""
      DXA_LLM_API_KEY: ""
      DXA_LLM_MODEL: "gpt-4o-mini"

      # ── 短信验证码 / 路况（可选）──
      DXA_SMS_PROVIDER: ""
      DXA_SMS_API_KEY: ""
      DXA_SMS_DEV_MODE: "1"
      DXA_TRAFFIC_API: ""
      DXA_TRAFFIC_API_KEY: ""

    volumes:
      - dxa-data:/app/data       # SQLite 与缓存，重建容器不丢数据

    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s

volumes:
  dxa-data: {}
```

> 这份 compose 是**自包含**的：没有 `env_file`，不需要 `.env`，所有参数都写在文件里。
> 也可以直接从 [Releases](https://github.com/utterblue/DXA/releases) 页面下载同名的
> `docker-compose.yml` 附件，或复制仓库根目录的同名文件。

启动并验证：

```bash
docker compose up -d
docker compose ps                       # dxa-server 状态应为 Up (healthy)
curl http://127.0.0.1:8000/healthz      # {"status":"ok","service":"dxa-server","version":"1.6.2",...}
```

浏览器打开 `http://<服务器IP>:8000/` 就是登录页。

**常用操作**

```bash
docker compose logs -f --tail 100   # 看日志
docker compose pull && docker compose up -d   # 升级（数据卷保留）
docker compose down                 # 停止（数据仍在 dxa-data 卷里）
```

**数据与备份**：数据库、TTS/ASR 缓存都在 `dxa-data` 卷的 `/app/data`。
备份只需 `docker run --rm -v dxa-data:/data -v $PWD:/backup alpine tar czf /backup/dxa-data.tar.gz -C /data .`。

### 方式二：docker run 一条命令

```bash
docker run -d --name dxa-server \
  --restart unless-stopped \
  -p 8000:8000 \
  -e DXA_SECRET_KEY="$(openssl rand -hex 32)" \
  -e DXA_VERSION=1.6.2 \
  -v dxa-data:/app/data \
  utterblueme/dxa-server:v1.6.2
```

长期使用建议还是用 compose：升级、改参数、看健康状态都更省事。

### 方式三：从源码构建镜像

```bash
git clone https://github.com/utterblue/DXA.git && cd DXA
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

`docker-compose.build.yml` 只是把镜像来源改成 `build: ./server`，其余端口、卷、环境变量仍取自
`docker-compose.yml`，同样不需要 `.env`。仅构建镜像也可以：

```bash
docker build -t dxa-server:local ./server
```

## 首次使用

1. **注册账号**：打开 `http://<服务器IP>:8000/`，切到「注册」页签，手机号/用户名 + 两次密码。
   未配置短信网关时，「手机验证码」页签会把验证码直接显示在页面上（开发模式），方便自测。
2. **进控制台填语音识别（可选）**：左侧「系统配置 → 语音识别」填接口地址与 Key
   （见[语音能力](#语音能力免费方案怎么配)），点「测试连接」确认可用。
   语音合成可以完全不管——留空就是用内置免费 Edge 语音。
3. **在控制台试一句**：「对话测试」里输入「今天天气怎么样」，能看到文字回答并听到语音，说明链路通了。
4. **装客户端**：见下一节，登录时服务端地址填同一个 `http://<服务器IP>:8000`。
5. **设备控制（可选）**：客户端「设备授权」里生成授权码完成绑定；接真实设备见
   [接入 Home Assistant](#接入-home-assistant)。

> 系统配置页保存的值存在数据库里，**优先级高于容器环境变量**，改完立刻生效、不用重启容器。
> 环境变量只是首次启动的默认值，适合没有控制台的老部署或无网环境。

## 安装 Windows 客户端

1. 打开 [Releases](https://github.com/utterblue/DXA/releases)，下载最新版本的
   `DXA-Windows-Client-v1.6.2.zip`。
2. 解压到任意目录（建议不要放 `C:\Program Files`，避免权限问题），双击 `DXA-Client.exe`。
   首次运行若提示「Windows 已保护你的电脑」，点「更多信息」→「仍要运行」。
3. 登录页填服务端地址、账号、密码；没有账号点「注册」。
4. 首次登录会引导配置：所在城市（省/市/县区，可拼音搜索）、常用地点、语言、音色、唤醒词、快捷键。
5. 之后点麦克风按钮或按快捷键说话；关闭窗口会缩到托盘，托盘菜单可显示/退出。

校验值（v1.6.2）：压缩包 `DXA-Windows-Client-v1.6.2.zip` SHA-256
`c559d9374ad2cc3f7fc0e14fa3078f2a1dfd040d6f9116621f9b8a1a1e360add`，约 19 MB
（`DXA-Client.exe` MD5 `bf969a78a077529548858b20f948fb96`）。

源码运行客户端（需 Python 3.10+，图形桌面）：

```bash
pip install -r client/requirements.txt
client\run_client.bat
```

`run_client.bat` 会自动挑选带 Tkinter 的解释器，优先启动已打包好的 exe。

## 配置说明

### 环境变量（compose 已内联，按需填）

| 变量 | 默认 | 用途 |
|---|---|---|
| `DXA_SECRET_KEY` | 自动生成 | 令牌签名与凭证加密；未设置时自动生成随机值存入 `data/secret.key`。**改了就要求所有账号重新登录** |
| `DXA_VERSION` | `1.6.2` | 版本号；必须与 image tag 一致，后续版本起可留空 |
| `DXA_TOKEN_TTL` | `7200` | 登录令牌有效期（秒） |
| `DXA_ADMIN_USER` | `admin` | 运维接口管理员账号名；该名字只能在初始化（库中无账号）时注册，防止被抢注 |
| `DXA_CORS_ORIGINS` | `*` | 允许的跨域来源，对外开放时建议收紧 |
| `DXA_LLM_API_BASE/KEY/MODEL` | 空 | OpenAI 兼容大模型，开放问答与翻译 |
| `DXA_LLM_TIMEOUT/RETRIES` | `20` / `2` | 大模型超时与重试 |
| `DXA_ASR_API_BASE/KEY/MODEL` | 空 | 语音识别（兼容 OpenAI `/audio/transcriptions`） |
| `DXA_TTS_API_BASE/KEY/MODEL/VOICE` | 空 | 语音合成（兼容 OpenAI `/audio/speech`） |
| `DXA_TTS_EDGE_FALLBACK` | `1` | 第三方 TTS 不可用时回落内置 Edge 语音；设 `0` 关闭 |
| `DXA_SMS_PROVIDER/API_KEY` | 空 | 短信网关；未配置且未开开发模式时短信接口返回 503 |
| `DXA_SMS_DEV_MODE` | `0` | 开发模式：验证码直接随接口返回。**等同免密登录，仅本机自测时开** |
| `DXA_SMS_CODE_TTL` | `300` | 验证码有效期（秒） |
| `DXA_TRAFFIC_API/API_KEY` | 空 | 路况网关，未配置时按高峰规则估算 |
| `DXA_DATA_DIR` | `/app/data` | 容器内数据目录，一般不用改 |

密钥只存在服务端（环境变量或加密落库），客户端拿不到任何密钥，只能读到
`llm/asr/tts/sms/traffic` 的能力布尔值。

### 安全与脱敏

本仓库（含全部 Git 历史）**不含任何真实密钥**：没有 `.env`、私钥/证书、SSH 密钥、
云服务 AccessKey、数据库备份、用户数据或运行日志；示例里的 `sk-xxx`、`example.com`、
`192.168.1.10` 均为占位值。客户端不含服务端密钥，只持有用户自己的登录令牌（存于
`~/.dxa/client.json`，可随时退出登录清除）。

部署时请做到：

1. **签名密钥**：留空会在首次启动时自动生成随机密钥并存入 `data/secret.key`；若要多副本部署或
   希望自行管理，用 `openssl rand -hex 32` 生成后填入 `DXA_SECRET_KEY`（各副本必须一致）。
2. **不要开短信开发模式**：`DXA_SMS_DEV_MODE` 默认 `0`，开启等于任何人都能拿到验证码冒用手机号。
3. **先注册管理员**：数据库为空时第一个注册的账号即管理员；`DXA_ADMIN_USER` 指定的名字
   只在初始化阶段可注册，之后注册一律 403。
4. **公网暴露前**：收紧 `DXA_CORS_ORIGINS`、前置 HTTPS 反向代理、限制 `8000/18000` 端口来源；
   控制台「系统配置」写入的第三方 Key 用 `SECRET_KEY` 加密落库，务必先设好再录密钥。
5. **备份只备份 `data/`**：库里含账号口令哈希与加密后的第三方密钥，不要把备份提交到代码仓库。

### 系统配置页（推荐入口）

控制台「系统配置」分组，保存即生效、密钥只写不读、每组带「测试连接」：

| 分组 | 用途 | 留空的后果 |
|---|---|---|
| 大模型 | 开放问答、翻译，兼容 OpenAI Chat Completions | 只用内置规则回答，不联网 |
| 语音识别 | 录音转文字 | 客户端提示未配置，只能文字输入 |
| 语音合成 | 回答转语音 | 自动使用内置免费 Edge 语音 |
| 短信验证码 | 手机号登录的真实网关 | 接口返回 503；需本地自测时显式设 `DXA_SMS_DEV_MODE=1` |
| 路况数据 | 城市 + 道路 JSON 网关 | 按工作日高峰估算 |
| Home Assistant | 接入真实智能设备 | 只显示内置演示设备 |
| 设备 | 演示设备开关与同步 | — |

## 语音能力：免费方案怎么配

**语音合成：零配置就能用。** 不填接口地址时，服务端用内置 Edge 语音（与 Edge 浏览器同款引擎），
免费、无需注册、无需 Key，只要求容器能访问外网。这个依赖只让镜像多约 13 MB，所以直接内置。

**语音识别：填一个免费云接口即可。** 服务端不打包本地识别模型（会多 400 MB 以上），
在「系统配置 → 语音识别」填入兼容 OpenAI Whisper 的接口：

| 用途 | 服务 | 接口地址 | 模型 | 费用 |
|---|---|---|---|---|
| 语音识别 | 硅基流动 | `https://api.siliconflow.cn/v1` | `FunAudioLLM/SenseVoiceSmall` | 长期免费（需实名），中文强 |
| 语音识别 | Groq | `https://api.groq.com/openai/v1` | `whisper-large-v3-turbo` | 免费额度 20 次/分、2000 次/天 |
| 语音识别 | OpenAI | `https://api.openai.com/v1` | `whisper-1` | 按分钟计费 |
| 语音合成 | 内置 Edge 语音 | 留空 | — | 免费，无额度限制 |
| 语音合成 | 硅基流动 | `https://api.siliconflow.cn/v1` | `FunAudioLLM/CosyVoice2-0.5B` | 按字符计费，新号有赠金 |
| 语音合成 | OpenAI / Azure | `https://api.openai.com/v1` | `tts-1` | 按字符计费 |

要点：

- 接口地址填到 `/v1` 即可，服务端自己补 `/audio/transcriptions` 与 `/audio/speech`。
- 音色可以带模型前缀，如 `FunAudioLLM/CosyVoice2-0.5B:alex`；填 Edge 音色名
  （`zh-CN-XiaoxiaoNeural`、`zh-CN-YunxiNeural`）也行，第三方失败时自动用 Edge 播报。
- 识别结果按音频哈希缓存，同一段录音重复提交不再计费；失败会返回可读原因（额度、Key、网络）。
- 免费额度与模型上下线随时可能变，以各厂商控制台为准；本项目的降级路径保证「额度用完也不会哑」——
  最差情况只显示文字。

## 城市、天气与时间

- 城市只能从「省 → 市 → 县区」三级列表选，支持汉字、全拼、首字母搜索；网页端与客户端一致，
  不再手工填写，避免「北京」到底指哪个区县的问题。
- 内置 34 省 / 370 市 / 2875 区县，每项带经纬度；天气、空气质量、时区、限行统一按所选区县的
  adcode 坐标查询，同名城市不会再串数据。
- 天气数据来自 Open-Meteo（免费、无需 Key），播报包含天气、气温区间、空气质量等级、AQI 与 **PM2.5**
  （微克/立方米），也能单独问「PM2.5 多少」。
- 限行规则是演示数据，按城市 + 星期几尾号给出，真实限行请以当地交管公告为准。

## 接入 Home Assistant

1. HA「个人中心 → 安全 → 长期访问令牌」创建令牌；
2. 控制台「系统配置 → Home Assistant」填 `http://<HA_IP>:8123` 与令牌，勾选启用，保存；
3. 点「同步实体」，设备出现在「设备管理」并带 `HA` 标记；
4. 直接语音控制：「把客厅灯调到 40%」「空调调到 24 度」「卧室台灯关掉」。

支持域：light / switch / climate / cover / media_player / fan / humidifier / vacuum / water_heater。
内置演示设备带「演示」标记，接入真实设备后建议关掉，避免指令落到假设备。

## 架构与项目结构

```
[Windows 客户端]
   ├─ api.py       HTTP/JSON + 令牌自动刷新
   ├─ audio.py     VAD 录音 / 播放 / 声纹特征
   ├─ dialogs.py   登录、配置、设置、城市选择、快捷键录制
   └─ hotkeys.py   热键解析与注册
          │ HTTP
          ▼
[FastAPI 服务端] ── 工具/大模型 API ──> [Open-Meteo / LLM / ASR / TTS / 短信 / 路况 / HA]
   ├─ routers/*    鉴权、语音、问答、设备、场景、提醒、备忘、媒体、技能、历史、运维、区划
   ├─ assistant.py 意图编排 + 多轮上下文 + 指代消解
   ├─ services.py  意图识别、工具调用、语音识别/合成
   ├─ devices.py   设备目录 / 状态 / 控制 / 内置场景
   ├─ regions.py   省市区数据与解析
   └─ SQLite       用户、会话、日志、设备、提醒、备忘、场景、媒体、告警、系统配置
```

```
DXA/
├── docker-compose.yml            # 自包含 compose（拉镜像，不需要 .env）
├── docker-compose.build.yml      # 源码构建覆盖文件（可选）
├── deploy/fnos/                  # 飞牛 fnOS 自包含 compose + 一键部署脚本
├── docs/                         # 任务书、需求对照、API、部署指南、变更记录、截图
├── server/                       # FastAPI 服务端 + Web 控制台静态资源
│   ├── Dockerfile
│   └── app/{main,config,db,deps,assistant,services,devices,regions,settings,…}.py
├── client/                       # Tkinter 客户端
├── tools/release.py              # 一键发布到 GitHub Release
└── tests/                        # pytest 单元/接口测试 + 容器验收 + NAS 冒烟
```

**问答链路**：录音 → ASR → 意图路由 → 工具/大模型 → 文字 + 分段语音 → 指令日志。
**设备链路**：客户端本地执行控制（演示层由服务端设备模型承载），结果通过 `/device/report` 上报。
**安全边界**：PBKDF2 密码哈希、HMAC 令牌、设备凭证加密存储、第三方密钥不下发客户端。

## 开发与测试

```bash
# 服务端单元与接口测试（55 项，无需 Docker）
python -m pytest -q

# 容器全链路验收（65 项，需要一个运行中的服务端）
python tests/container_acceptance.py http://127.0.0.1:8000

# NAS / 生产环境冒烟（31 项，演示设备关闭时自动跳过相关用例）
python tests/nas_smoke.py http://<服务器IP>:8000
```

接口说明见 [`docs/API.md`](docs/API.md)，部署细节见 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)，
版本变更见 [`docs/CHANGELOG.md`](docs/CHANGELOG.md)。

## 发布新版本到 GitHub Release

代码改完后，一条命令完成「打包客户端 → 提交 → 打标签 → 推送 → 发布 Release → 上传资产」：

```bash
# 完整流程：重新打包 exe、生成 zip、commit、tag v1.6.2、push、建 Release 并上传
python tools/release.py --version 1.6.2

# 复用已经打好的 dist\DXA-Client.exe（改的只是服务端时最省事）
python tools/release.py --version 1.6.2 --skip-build

# 只看会做什么，不动任何东西
python tools/release.py --version 1.6.2 --dry-run
```

可选参数：`--no-commit`（只打标签）、`--no-push`（不推送）、`--force-tag`（覆盖同名标签）、
`--no-github`（只打包不发布）。脚本把 `DXA-Windows-Client-v<版本>.zip` 和
`docker-compose.yml` 一起作为 Release 资产上传，同名资产自动覆盖；
Release 说明自动取 `docs/CHANGELOG.md` 里对应版本的小节。

GitHub 令牌取 `GITHUB_TOKEN` 环境变量，没设置就读本机 git 凭据（`git credential fill`），
所以平时能 `git push` 的机器上直接跑就行。

## 常见问题

**还要 `.env` 吗？**
不需要。仓库里的 `docker-compose.yml` 与 Release 附件都是自包含的，参数直接写在 compose 里。
想改配置就改 compose 后 `docker compose up -d`；不想重建容器就用控制台「系统配置」，保存即生效。

**改 `DXA_SECRET_KEY` 会怎样？**
所有已登录令牌立即失效，所有账号需要重新登录，数据库与设备授权关系不受影响。部署后建议不要再改。

**端口 8000 被占用**
把 compose 里的 `"8000:8000"` 改成 `"18000:8000"`，访问地址和客户端填的地址一起改成 `:18000`
（飞牛等 NAS 常见做法）。

**客户端能登录，但语音输入提示未配置**
服务端没配语音识别。到控制台「系统配置 → 语音识别」填接口与 Key，点「测试连接」。
不配也能用，只是要打字。

**唤醒没反应 / 误触发**
唤醒检测走服务端 ASR，需要麦克风权限与网络；播放语音或正在聆听时会自动暂停检测，
避免把自己的应答当成唤醒词。可以在设置里换一个更独特的唤醒词。

**客户端显示的城市和网页端不一致**
正常情况下会自动同步（启动、登录、打开设置、每分钟轮询）。若刚改完网页端，等一分钟或重开设置窗口；
本机离线修改会在联网后补传，不会被服务端旧值覆盖。

**换机器 / 迁移数据**
把 `dxa-data` 卷（或 `deploy/fnos` 项目目录下的 `./data`）一起搬走即可，账号、历史、系统配置都在里面。

**镜像多大、能跑在 NAS 上吗**
约 180 MB，x86_64 / arm64 都能跑；飞牛 fnOS 用 `deploy/fnos/docker-compose.yml`（端口 18000），
或直接粘贴本 README 里的 compose 改端口。

## 能力边界

以下能力依赖第三方官方授权或外部服务，代码里预留了可替换适配层，**不是**生产级实现：

1. **米家账号扫码授权与局域网直连**：当前是授权码演示流程 + 服务端设备模型；接入米家官方 OAuth/SDK 后，
   替换 `routers/devices.py` 的 `qr/auth` 与 `devices.py` 的控制函数即可。
2. **音乐与有声内容**：只播放用户本地目录中的 wav/mp3，不内置任何受版权保护的内容源。
3. **找手机**：需要手机端 App 上线后响铃，当前记录指令并返回说明。
4. **路况与限行**：未配置网关时按规则估算，不声称实时；限行为演示数据。
5. **声纹**：轻量频谱特征用于家庭成员标注，不等同于商用声纹识别。
6. **多实例水平扩展**：**请按单实例部署**。SQLite + 进程内配置缓存/TTS 内存缓存仍是单机方案；
   QR 授权会话、`app_settings` 与设备归属已落库，可在共享同一数据库卷的副本间复用，但缓存层尚未外置。
   真正横向扩展需迁移 PostgreSQL + Redis，并把 `settings._cache`、`services._TTS_MEMORY` 外置到 Redis
   （`db.py` 已隔离数据访问）。多副本共用同一 SQLite 文件可能导致写锁冲突，不建议这样部署。

## 许可与声明

- **许可**：本项目采用 [PolyForm Noncommercial License 1.0.0](LICENSE)，仅限非商业用途；版权声明为
  `Required Notice: Copyright (c) 2026 utterblue`。
- **免责声明**：详见 [DISCLAIMER.md](DISCLAIMER.md)。软件按“现状”提供，不附带任何明示或默示保证。
- **贡献指南**：欢迎 Issue 与 Pull Request，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

仅供学习与原型验证。接入商业大模型、音乐或米家官方能力时，请遵守各服务条款并取得相应授权。

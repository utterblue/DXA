# DXA API 说明（v1）

基础地址：`http://<server>:8000`。除注册、登录、健康检查外，接口均需在请求头携带 `Authorization: Bearer <access_token>`。

## 账号与鉴权

| 方法 | 路径 | 请求体 | 响应 |
|------|------|--------|------|
| POST | `/api/v1/auth/register` | `{username, password}` | 用户资料 + `access_token` |
| POST | `/api/v1/auth/login` | `{username, password}` | `access_token`、`refresh_token`、用户资料 |
| POST | `/api/v1/auth/refresh` | `{refresh_token}` | 新 `access_token` |
| GET | `/api/v1/user/profile` | — | 用户资料与偏好 |
| PUT | `/api/v1/user/profile` | `{city?, common_places?, language?, voice?, topmost?}` | 更新后的资料 |

## 语音与问答

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/v1/voice/recognize` | `multipart/form-data` 上传 `file`（音频），返回 `{text, provider}`；未配置 ASR 时返回 503 |
| GET | `/api/v1/voice/synthesize?text=...` | 返回音频字节；未配置 TTS 时返回占位 WAV，响应头 `X-DXA-TTS-Source` 标识来源 |
| POST | `/api/v1/assistant/query` | `{text, history?, source?}` → `{text, intent, result, latency_ms, audio_url, need_local_device_control}` |

意图枚举：`time`、`weather`、`calculate`、`device`、`reminder`、`media`、`translate`、`qa`、`custom_skill`。

示例：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/assistant/query \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"text":"今天北京天气怎么样"}'
```

## 设备

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/v1/device/auth` | `{code}` 演示扫码授权，写入授权表并返回设备列表 |
| GET | `/api/v1/device/list` | 返回设备列表及授权状态 |
| POST | `/api/v1/device/control` | `{device_id, action, value?}`，服务端演示控制并记录日志 |
| POST | `/api/v1/device/report` | `{device_id, action, value?, status, detail?}`，客户端上报真实本地控制结果 |

> 当前设备控制为演示实现。生产环境须由客户端通过米家官方 SDK/局域网接口控制设备，服务端只负责授权关系与审计。

## 历史、统计与自定义技能

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/history?limit=50&intent=` | 当前用户的指令记录 |
| GET | `/api/v1/admin/overview` | 用户数、指令数、成功率、平均耗时、意图分布 |
| POST | `/api/v1/skills` | `{question, answer, enabled?}` 新增自定义问答 |
| GET | `/api/v1/skills` | 自定义问答列表 |
| GET | `/healthz` | 健康检查 |

## 错误响应

FastAPI 标准格式：`{"detail": "错误信息"}`。常见状态码：400 参数错误、401 令牌无效、403 未授权设备、409 账号已存在、503 外部服务未配置。

# DXA 服务端接口说明（v1.6.0）

- 基地址：`http://<host>:<port>`
- 认证：除 `auth/*`、`/healthz` 外均需请求头 `Authorization: Bearer <access_token>`
- 时间格式：ISO 8601，带时区，例如 `2026-12-06T07:30:00+08:00`
- 在线文档：`GET /docs`（Swagger UI）、`GET /openapi.json`
- Web 控制台：`GET /`（登录后进入配置界面）、静态资源 `GET /assets/*`

## 1. 账号与鉴权

| 方法 | 路径 | 请求体 | 说明 |
|------|------|--------|------|
| POST | `/api/v1/auth/register` | `{username, password, confirm_password?, phone?}` | 注册并返回令牌；两次密码需一致 |
| POST | `/api/v1/auth/login` | `{username, password}` | 账号或手机号 + 密码登录 |
| POST | `/api/v1/auth/sms/send` | `{phone, purpose}` | 发送验证码；仅 `DXA_SMS_DEV_MODE=1` 时返回 `dev_code`，否则未配网关返回 503 |
| POST | `/api/v1/auth/sms/login` | `{phone, code}` | 验证码登录，手机号不存在时自动建号 |
| POST | `/api/v1/auth/refresh` | `{refresh_token}` | 刷新访问令牌（旧刷新令牌立即失效） |
| POST | `/api/v1/auth/logout` | `{refresh_token}` | 注销刷新令牌并提升令牌版本，旧 access token 立即失效 |
| PUT | `/api/v1/auth/password` | `{old_password, new_password, confirm_password?}` | 修改密码并吊销全部刷新令牌 |
| GET | `/api/v1/auth/whoami` | - | 当前账号资料 |

登录响应：

```json
{
  "access_token": "...",
  "refresh_token": "...",
  "token_type": "bearer",
  "expires_in": 7200,
  "user": {"id":"...","username":"demo","phone":"138****0000","city":"北京","child_mode":false}
}
```

## 2. 用户资料

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/user/profile` | 读取资料与偏好 |
| PUT | `/api/v1/user/profile` | 更新：`city`、`common_places`、`language`、`voice`、`topmost`、`child_mode`、`wake_word`、`hotkey`、`dnd_start`、`dnd_end`、`voiceprints` |
| GET | `/api/v1/user/stats` | 指令数、成功率、平均耗时、意图分布、待办数量 |
| DELETE | `/api/v1/user/account` | 注销账号并清理个人数据 |

## 3. 行政区划与定位

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/regions` | 省 → 市 → 县区完整树（含 `code`、`name`、`lat`、`lon`、`py`、`init`） |
| GET | `/api/v1/regions/search?q=&limit=` | 快速索引：支持汉字、全拼、首字母与行政区编码，返回 `{items:[{code,label,province,city,district,lat,lon,level}]}` |
| GET | `/api/v1/regions/resolve?code=` | 按编码返回名称与坐标；无效编码返回 `{ok:false,item:null}` |
| GET | `/api/v1/regions/stats` | 省 / 市 / 区县数量（自检用） |

用户资料中的 `city` 为完整名称（如 `江苏省南京市鼓楼区`），`city_code` 为行政区编码（如 `320106`）；
天气、空气质量、时间与时区均按该编码的经纬度计算，同名城市不会串数据。

## 4. 语音

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/voice/capabilities` | `{asr, tts, llm, sms, traffic, asr_engine, tts_engine}`；`asr_engine` 取 `provider` / `none`，`tts_engine` 取 `provider` / `edge` / `none` |
| POST | `/api/v1/voice/recognize` | `multipart/form-data`，字段 `audio`（≤20MB）→ `{text, provider}`；未配置接口时返回 503 与可读提示 |
| GET | `/api/v1/voice/synthesize?text=` | 返回音频字节；未配置第三方 TTS 时使用内置免费 Edge 语音，两者都不可用才返回占位提示音 |
| GET | `/api/v1/voice/stream?text=` | 分段语音：`{count, segments:[{index,text,url}]}` |
| POST | `/api/v1/voice/wake-check?word=` | 上传短音频判断是否包含唤醒词 → `{matched,text,word,command}`；`command` 为同一句中唤醒词之后的指令，可直接执行 |

## 5. 问答

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/v1/assistant/query` | 主链路，见下 |
| GET | `/api/v1/assistant/suggestions` | 推荐问句 |
| GET | `/api/v1/assistant/conversations` | 会话列表 |
| GET | `/api/v1/assistant/conversations/{id}` | 会话消息 |
| DELETE | `/api/v1/assistant/conversations/{id}` | 删除会话 |
| POST | `/api/v1/assistant/feedback` | `{log_id, helpful}` 回答反馈 |

请求：

```json
{
  "text": "把客厅空调调到 26 度",
  "conversation_id": "",
  "history": [],
  "source": "voice",
  "speaker": "妈妈"
}
```

响应：

```json
{
  "text": "客厅空调当前开启，设定 26 度，模式 制冷，已执行。",
  "intent": "device",
  "intent_label": "设备控制",
  "result": {"ok": true, "state": {"on": true, "temperature": 26}},
  "latency_ms": 38,
  "audio_url": "/api/v1/voice/synthesize?text=...",
  "actions": [{"device_id": "ac-living", "action": "set", "value": 26}],
  "media_action": null,
  "reminder": null,
  "memo": null,
  "suggestions": ["打开客厅主灯", "关闭扫地机器人"],
  "child_mode": false,
  "conversation_id": "...",
  "log_id": "...",
  "need_local_device_control": true
}
```

意图枚举：`time`、`calendar`、`weather`、`calculate`、`convert`、`translate`、`device`、`device_status`、`scene`、`reminder`、`memo`、`media`、`traffic`、`restriction`、`find_phone`、`encyclopedia`、`qa`、`custom_skill`。

## 6. 设备

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/device/qr` | 生成授权会话 `{code, expires_in, qr_payload, instruction}` |
| POST | `/api/v1/device/auth` | `{code}` 绑定设备 |
| POST | `/api/v1/device/discover` | 局域网扫描（演示层返回目录设备） |
| GET | `/api/v1/device/list` | 设备列表（含 `capabilities`、`state`、`authorized`、`online`） |
| GET | `/api/v1/device/status?device_id=` | 单设备状态或整体汇总 |
| POST | `/api/v1/device/control` | `{device_id, action, value}`，`action` 取 `on/off/set/toggle` |
| POST | `/api/v1/device/report` | 上报客户端执行结果 |

控制参数示例：

```json
{"device_id": "ac-living", "action": "set", "value": 26}
{"device_id": "light-living", "action": "set", "value": 60}
{"device_id": "air-bedroom", "action": "set", "value": "睡眠"}
```

## 7. 场景

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/scenes` | 内置（回家/睡眠/离家/观影/起床）+ 自定义 |
| POST | `/api/v1/scenes` | `{name, actions:[{device_id,action,value}]}` |
| PUT | `/api/v1/scenes/{id}` | 修改自定义场景 |
| DELETE | `/api/v1/scenes/{id}` | 删除自定义场景（内置不可删） |
| POST | `/api/v1/scenes/{id}/execute` | 执行场景并返回每个设备的结果 |

## 8. 提醒与备忘

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/reminders?status=` | 提醒列表 |
| POST | `/api/v1/reminders` | `{text, due_at?, kind}`；不传 `due_at` 时从文本解析 |
| GET | `/api/v1/reminders/due?mark=true` | 到期提醒（默认标记为已触发） |
| POST | `/api/v1/reminders/{id}/snooze?minutes=5` | 稍后提醒 |
| DELETE | `/api/v1/reminders/{id}` | 删除 |
| DELETE | `/api/v1/reminders` | 清空待触发 |
| GET | `/api/v1/memos?done=false` | 备忘列表 |
| POST | `/api/v1/memos` | `{content, due_at?}` |
| PUT | `/api/v1/memos/{id}` | 修改 / 标记完成 |
| DELETE | `/api/v1/memos/{id}` | 删除 |

## 9. 媒体

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/media/state` | `{track, playlist, playing, volume, position}` |
| POST | `/api/v1/media/state` | `{action, value?, track?}`，`action` 取 `play/pause/next/prev/volume/select/playlist/position` |

## 10. 自定义技能

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/skills` | 列表 |
| POST | `/api/v1/skills` | `{question, answer, enabled}`；同问题覆盖 |
| PUT | `/api/v1/skills/{id}` | 修改 |
| DELETE | `/api/v1/skills/{id}` | 删除 |

## 11. 历史与统计

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/history?limit=50&intent=&keyword=` | 指令历史 |
| DELETE | `/api/v1/history` | 清空当前用户历史 |
| GET | `/api/v1/history/export` | 导出 CSV |

## 12. 运维

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/healthz` | `{status, version, uptime_seconds}`，无需认证 |
| GET | `/api/v1/admin/capabilities` | 版本、能力、设备数、是否管理员 |
| GET | `/api/v1/admin/overview` | 用户数、指令数、成功率、平均/P95 耗时、意图分布（管理员） |
| GET | `/api/v1/admin/logs?limit=` | 最近指令日志（管理员） |
| GET | `/api/v1/admin/alerts` | 告警列表（含配置缺失、失败率、未处理异常） |
| POST | `/api/v1/admin/alerts?level=&message=` | 手工告警（管理员） |
| POST | `/api/v1/admin/alerts/{id}/resolve` | 标记已处理 |
| GET | `/api/v1/admin/metrics` | Prometheus 文本指标（管理员） |
| GET | `/api/v1/admin/users` | 用户列表与显式管理员角色（管理员） |
| PUT | `/api/v1/admin/users/{id}/role?is_admin=` | 授予/收回管理员角色，写审计日志 |
| GET | `/api/v1/admin/audit?limit=` | 权限与设备分配审计日志 |
| PUT | `/api/v1/admin/users/{uid}/devices/{device_id}` | 把设备（含 HA 实体）显式分配给用户 |
| DELETE | `/api/v1/admin/users/{uid}/devices/{device_id}` | 收回用户设备归属 |

## 13. 系统配置（管理员）

运行时配置，落库后覆盖环境变量，保存即生效。密钥字段只写不读：读取时只返回
`has_api_key: true`，写入时传空串表示保持原值，传 `"__CLEAR__"` 表示清除。

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/admin/settings` | 全部分组：`{groups, order, capabilities}`，密钥已脱敏 |
| PUT | `/api/v1/admin/settings/{group}` | 更新分组；`group` ∈ `llm` `asr` `tts` `sms` `traffic` `ha` `devices` |
| POST | `/api/v1/admin/settings/{group}/test` | 就地验证：大模型实调一次、TTS 真合成、HA 探活；返回 `{ok, message}` |
| POST | `/api/v1/admin/settings/ha/sync` | 拉取 HA 实体并落库，返回 `{count, total_entities, domains, updated_at}` |
| GET | `/api/v1/admin/settings/ha/entities` | 已同步的可控设备清单 |

分组字段：

| 分组 | 字段 |
|------|------|
| `llm` | `base_url` `api_key` `model` `timeout` `retries` |
| `asr` | `base_url` `api_key` `model` |
| `tts` | `base_url` `api_key` `model` `voice` |
| `sms` | `provider` `api_key` `dev_mode` `code_ttl` |
| `traffic` | `api` `api_key` |
| `ha` | `base_url` `token` `enabled` |
| `devices` | `demo_enabled` |

示例：

```bash
# 语音合成：三项留空即用内置免费 Edge 语音；填第三方走 OpenAI /audio/speech 协议
curl -X PUT http://127.0.0.1:8000/api/v1/admin/settings/tts \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"base_url":"https://api.siliconflow.cn/v1","api_key":"sk-xxx",
       "model":"FunAudioLLM/CosyVoice2-0.5B","voice":"FunAudioLLM/CosyVoice2-0.5B:alex"}'

# 语音识别：地址填到 /v1，服务端自动补 /audio/transcriptions
curl -X PUT http://127.0.0.1:8000/api/v1/admin/settings/asr \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"base_url":"https://api.groq.com/openai/v1","api_key":"gsk_xxx",
       "model":"whisper-large-v3-turbo"}'

curl -X PUT http://127.0.0.1:8000/api/v1/admin/settings/ha \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"base_url":"http://192.168.1.10:8123","token":"<长期访问令牌>","enabled":true}'

curl -X POST http://127.0.0.1:8000/api/v1/admin/settings/ha/sync \
  -H "Authorization: Bearer $TOKEN"
```

接入 HA 后，设备 id 形如 `ha:light.living_room`，可直接用于 `/api/v1/device/control`，
无需先完成演示设备的扫码授权。

## 错误格式

```json
{"detail": "错误说明"}
```

常见状态码：`400` 参数错误、`401` 未登录/令牌过期、`403` 无权限、`404` 资源不存在、`409` 冲突、`413` 内容过大、`429` 频率限制、`503` 外部能力不可用。

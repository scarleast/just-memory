# Personal Memory 真机联调手册（Live Testing Handbook）

本手册面向 **Personal Memory v1 / v1.1** 部署完成后的真机端到端验收，分为三大部分：

1. **Part 1：Memos `26.11.3` 真机联调手册**（历史回填、多租户隔离验证、每用户 Webhook 配置、增改归档删全流程验证与排错）
2. **Part 2：安克录音豆（`anker_voice`）真机联调手册**（飞书妙记仅作临时音频中转 -> AGY 原生 `read_file` 听录音分析 -> MinIO/S3 成对 `.md` + `.ogg` 归档 -> MCP 写入/检索、可复用 Skill、三类场景 JSON 样例、说话人归属与 S3 溯源回查、记忆纠偏/清理与重建）
3. **Part 3：v1.1 进阶能力真机联调清单**（L0 画像 `profile`、统计与历史 `stats`/`recent-history`/`history`、跨主机 S3 原文溯源 `memory_get_archive`、高级检索与引擎层列表、`extracted_facts` 直写、CLI 向量无损快照 `export`/`import` 与 `409` 前置条件校验）

> **安全提示**：开始真机联调前，建议先备份 `./data` 目录；涉及创建/修改/删除测试数据时，请使用专门的测试 Memo（如加上 `#memory-live-test` 标签）或独立的测试 `source_ref`，切勿操作正式业务笔记。

---

## 0. 联调前置检查

### 0.1 备份当前数据（推荐）

```bash
cp -a ./data "./data.backup.$(date +%Y%m%d-%H%M%S)"
```

### 0.2 验证服务健康状态

根据你的运行方式二选一：

```bash
# 本地或宿主机直连
curl -sS http://127.0.0.1:8000/health

# 经 Traefik HTTPS 访问
curl -sS https://memory.gaficat.cn/health
```

预期返回 HTTP `200` 及如下 JSON：

```json
{"status": "ok", "service": "personal-memory", "version": "0.1.0"}
```

同时可免鉴权查看内置零密钥自描述接入指南（供 AI Agent 或开发者快速获取 MCP/REST 接入配置，自动适配 Traefik 反向代理域名且动态内省全部 12 个 MCP 工具）：

```bash
curl -sS https://memory.gaficat.cn/                     # 服务发现 JSON 卡片
curl -sS https://memory.gaficat.cn/guide                # Markdown 接入指南（支持 ?format=json 或 Accept: application/json）
curl -sS https://memory.gaficat.cn/llms.txt             # AI Agent 标准发现文档（同 Markdown 指南）
```

### 0.3 确认关键环境变量与 Token 配置

请确认以下配置已就绪（切勿在日志或聊天记录中粘贴明文密钥）：

- `.env` 中已配置：
  - `MAGPIE_BASE_URL=https://magpie.gaficat.cn/v1`
  - `MAGPIE_API_KEY=<有效密钥>`
  - `MEMORY_LLM_MODEL=deepseek-flash`
  - `MEMORY_EMBEDDER_MODEL=zhipu/embedding-3`
  - `MEMORY_EMBEDDING_DIMS=2048`
  - `HY_MEMORY_MODE=pro`（仅在需要手动触发 System 2 `evolve`/`sweep` 时改为 `ultra`，无后台自动任务）
  - `HY_MEMORY_ENABLE_GRAPH=false`（仅在需要 Kuzu 知识图谱与手动 `build-graph` 时改为 `true`）
  - `HY_MEMORY_LANGUAGE=`（可选，如 `zh-Hans`；留空则自动识别）
  - `DATA_DIR=./data`（容器内为 `/app/data`）
  - `TOKENS_FILE=./config/tokens.yaml`（容器内为 `/app/config/tokens.yaml`）
  - `TOKEN_AGY_SCARLEAST=<AGY/REST 读写 Token>`
  - `TOKEN_MEMOS_SCARLEAST=<Memos Webhook 专用写 Token>`
  - `MEMOS_BASE_URL=https://memos.gaficat.cn`
  - `MEMOS_API_TOKEN=<scarleast 个人 Memos Access Token>`
  - `MEMOS_OWNER_ID=user:scarleast`
  - （可选）`MEMOS_WEBHOOK_SECRET=whsec_...`（开启 Standard Webhooks 签名校验时配置）
  - MinIO / S3 语音归档配置（Part 2 成对 `.md` + `.ogg` 长期归档必需）：
    - `S3_ENDPOINT=https://<你的-minio-域名>`（末尾不加斜杠）
    - `S3_REGION=us-east-1`
    - `S3_BUCKET=personal-memory`
    - `S3_PREFIX=voice`
    - `S3_ACCESS_KEY=<MinIO Access Key>`
    - `S3_SECRET_KEY=<MinIO Secret Key>`
    - `S3_ADDRESSING_STYLE=path`（反代 MinIO 推荐使用 `path`）
- `config/tokens.yaml` 已挂载且包含 `agy-scarleast` 与 `memos-scarleast`（其中 `memos-scarleast` 显式绑定 `memos_creator: "users/scarleast"`）。

为方便后续命令演示，可在当前终端临时导出变量（仅当前 shell 有效）：

```bash
export MEMORY_BASE_URL="https://memory.gaficat.cn"   # 本地调试可改为 http://127.0.0.1:8000
export AGY_TOKEN="<填入 TOKEN_AGY_SCARLEAST>"
export MEMOS_WEBHOOK_TOKEN="<填入 TOKEN_MEMOS_SCARLEAST>"
```

---

## Part 1：Memos `26.11.3` 真机联调手册

Memos `26.11.3` 已废弃旧版 `/api/v1/*`（会返回 `410 Gone`），本服务统一使用新版 REST 路由：

- `GET /api/auth/me`（识别当前 Token 对应的 `user.name`，例如 `users/scarleast`）
- `GET /api/memos?pageSize=100&pageToken=...`（分页拉取 Memo）
- `POST /v1/webhooks/memos`（接收 Memos 每用户 Webhook 推送）

### 1.1 历史回填（`memos-backfill`）与多租户隔离验证

#### 步骤 A：为 `users/scarleast` 执行首次历史回填

**方式 1：Docker 容器内执行（LXC 生产环境推荐）**

```bash
docker compose exec personal-memory personal-memory memos-backfill \
  --owner user:scarleast \
  --expected-creator users/scarleast
```

**方式 2：宿主机本地 `uv` 执行**

```bash
uv run personal-memory memos-backfill \
  --owner user:scarleast \
  --expected-creator users/scarleast
```

> 常用可选参数：`--memos-base-url https://memos.gaficat.cn`、`--memos-token <个人_MEMOS_TOKEN>`、`--page-size 100`、`--delay 0.0`、`--json`（输出结构化 JSON）。

**预期输出**：

- 控制台会先校验 `/api/auth/me` 返回的认证用户（应为 `users/scarleast`）。
- 随后分页拉取 `/api/memos`，仅导入同时满足 `creator == "users/scarleast"` 且 `state == "NORMAL"` 的记录。
- 完成后打印汇总统计，例如：
  ```text
  created=42 updated=0 unchanged=0 skipped=5
  ```

#### 步骤 B：验证幂等性（重复执行不重复提取）

立即再执行一次相同的 `memos-backfill` 命令：

```bash
docker compose exec personal-memory personal-memory memos-backfill \
  --owner user:scarleast
```

**预期结果**：

- `created=0`、`updated=0`，此前已导入的条目全部统计在 `unchanged` 中（由 `content_hash` 拦截，不会重复调用 Magpie LLM/Embedding）。

#### 步骤 C：验证多租户创建者（Creator）隔离

1. 如果 `https://memos.gaficat.cn` 中已有伴侣/家人账号（如 `users/partner`）发布的 `PROTECTED` 或 `PUBLIC` Memo，回填日志中这些条目必须被归类为 `skipped`，绝不会写入 `owner=user:scarleast`。
2. 抽查已导入记录：

```bash
docker compose exec personal-memory personal-memory list \
  --owner user:scarleast \
  --source-type memos
```

确认列出的 `source_ref`（格式为 `memos/<uid>`）全部属于 `users/scarleast`，且 `domain` 默认为 `thought`。

3. 如果未来需要接入伴侣或家人账号（例如 `users/partner` -> `user:partner`）：
   - 在 `config/tokens.yaml` 中新增 `agy-partner`（`owners: ["user:partner"]`）和 `memos-partner`（`owners: ["user:partner"]`, `memos_creator: "users/partner"`）并重启服务；
   - 使用对方**本人**的 Memos Access Token 执行回填（切勿混用管理员或他人 Token）：

   ```bash
   docker compose exec personal-memory personal-memory memos-backfill \
     --owner user:partner \
     --expected-creator users/partner \
     --memos-base-url https://memos.gaficat.cn \
     --memos-token "<PARTNER_MEMOS_ACCESS_TOKEN>"
   ```

   - 默认情况下，即使对方或自己发布了 `visibility = "PROTECTED"` 或 `"PUBLIC"` 的 Memo，也会严格留在作者本人的 `owner` 命名空间下，不会跨用户共享。

---

### 1.2 在 `https://memos.gaficat.cn` 配置每用户独立 Webhook

登录 `https://memos.gaficat.cn`（使用 `scarleast` 账号） -> 进入 **Settings（设置）-> Webhooks** -> 点击 **Create Webhook**。

由于 Memos Web UI 的 Webhook 表单通常只接受 URL，不支持自定义 `Authorization` Header，本服务同时支持 `Authorization: Bearer <token>` 请求头和 `?token=<token>` 查询参数认证，并在服务端严格校验 `memo.creator == token.memos_creator`。

根据网络拓扑二选一填写 **Webhook URL**：

#### 方案 A：同 LXC Docker 内网直连（推荐，低延迟、不经过公网）

```text
http://personal-memory:8000/v1/webhooks/memos?token=<TOKEN_MEMOS_SCARLEAST>
```

> **前置条件**：`memos` 容器与 `personal-memory` 容器必须加入了同一个 Docker 网络（例如 `docker-compose.yml` 中注释示例里的 `memos-net`）。可先在 `memos` 容器内执行 `wget -qO- http://personal-memory:8000/health` 或 `curl -s http://personal-memory:8000/health` 确认内网连通。

#### 方案 B：经 Traefik HTTPS 公网域名回调

```text
https://memory.gaficat.cn/v1/webhooks/memos?token=<TOKEN_MEMOS_SCARLEAST>
```

> **多用户隔离要点**：未来伴侣/家人配置 Webhook 时，必须在**各自的 Memos 账号设置页**填写各自专属的 `?token=<TOKEN_MEMOS_PARTNER>`，不要共用同一个 Webhook Token。
>
> **可选签名校验**：如果希望进一步启用 Standard Webhooks (`whsec_...`) 签名校验，可在 `config/tokens.yaml` 对应条目添加 `webhook_secret: "${MEMOS_WEBHOOK_SECRET}"` 或在 `.env` 配置全局 `MEMOS_WEBHOOK_SECRET`，服务端会同时验证签名与 Token 策略。
>
> **Webhook 响应格式**（`POST /v1/webhooks/memos` 返回 JSON）：
> `{"action": "create"|"update"|"delete"|"ignored", "status": "created"|"updated"|"unchanged"|"deleted"|"skipped"|"ignored", "owner": "...", "domain": "thought", "source_type": "memos", "source_ref": "memos/<uid>", "memory_ids": [...], "deleted_memory_ids": [...], "detail": "..."}`

---

### 1.3 Memos Webhook 分步真机联调清单

建议在另一个终端实时观察容器日志：

```bash
docker compose logs -f personal-memory
```

#### Step 1：新建测试 Memo -> 验证实时写入（`created`）

1. 在 `https://memos.gaficat.cn` 新建一条测试 Memo（可见性设为 `PRIVATE` 即可）：
   ```text
   今天决定周末去爬香山，顺便测试一条个人记忆同步。 #memory-live-test
   ```
2. 观察日志：应看到 `POST /v1/webhooks/memos` 返回 `200 OK`，处理状态为 `created`，并记录了新提取的 `memory_ids`。
3. 通过 CLI 或 REST 检索验证：
   ```bash
   curl -sS -X POST "${MEMORY_BASE_URL}/v1/memories/search" \
     -H "Authorization: Bearer ${AGY_TOKEN}" \
     -H "Content-Type: application/json" \
     -d '{
       "query": "周末打算去哪里爬山？",
       "domains": ["thought"],
       "limit": 5
     }' | python3 -m json.tool
   ```
   > 注：`/v1/memories/search` 同时兼容 `limit` 与别名 `top_k`。
   **检查点**：
   - 能命中「周末去爬香山」相关记忆；
   - 返回结果中 `domain == "thought"`；
   - `source_ref` 为该 Memo 的 `memos/<uid>`；
   - 元数据保留了 `#memory-live-test` 标签与 `createTime`/`updateTime`。

#### Step 2：编辑该测试 Memo -> 验证旧记忆替换（`updated`）

1. 在 Memos 中编辑刚才那条测试 Memo，修改核心事实：
   ```text
   计划有变，周末不去爬香山了，改为去奥森公园慢跑五公里。 #memory-live-test
   ```
2. 观察日志：应看到 `POST /v1/webhooks/memos` 返回 `200 OK`，处理状态为 `updated`（服务端会先删除该 `(user:scarleast, memos, memos/<uid>)` 关联的旧 `memory_links`，再写入新提取的记忆）。
3. 再次执行搜索验证：
   ```bash
   curl -sS -X POST "${MEMORY_BASE_URL}/v1/memories/search" \
     -H "Authorization: Bearer ${AGY_TOKEN}" \
     -H "Content-Type: application/json" \
     -d '{
       "query": "周末运动或爬山计划",
       "domains": ["thought"],
       "limit": 5
     }' | python3 -m json.tool
   ```
   **检查点**：
   - 返回的新记忆反映「改为去奥森公园慢跑五公里」；
   - 已被替换的旧记忆不再作为残留孤儿记录出现。

#### Step 3：归档（Archive）测试 Memo -> 验证级联删除

1. 在 Memos 中将刚才的测试 Memo **归档（Archive）**（其 `state` 变为 `ARCHIVED`）。
2. 观察日志：`POST /v1/webhooks/memos` 识别到 `state != "NORMAL"`，执行级联删除并返回 `200 OK`。
3. 验证记忆已被清除：
   ```bash
   docker compose exec personal-memory personal-memory list \
     --owner user:scarleast \
     --source-type memos
   ```
   并用 REST 搜索 `"奥森公园慢跑"`，确认不再召回该测试 Memo 的记忆。

#### Step 4：删除（Delete）测试 Memo -> 验证删除事件级联删除

1. 再新建一条测试 Memo（如 `测试删除联调：今晚想吃潮汕牛肉火锅 #memory-live-test`），确认 `list` 或 `search` 可见。
2. 在 Memos 中直接**删除（Delete）**该 Memo。
3. 观察日志：`POST /v1/webhooks/memos` 收到删除事件（`memo.delete` / `memos.memo.deleted`），触发级联删除并返回 `200 OK`。
4. 再次搜索 `"潮汕牛肉火锅"`，确认无命中结果，联调环境干净无残留。

---

### 1.4 Memos 联调常见问题排查（Troubleshooting）

| 现象 / 状态码 | 常见原因 | 排查与修复方法 |
| --- | --- | --- |
| **HTTP `401 Unauthorized`** | Token 缺失、拼错、Webhook 签名无效，或 `.env` 中对应的变量为空导致 `${TOKEN_...}` 未正确解析 | 1. 检查 Webhook URL 中的 `?token=` 是否与 `.env` 一致；<br>2. 若开启了 `whsec_` 签名校验，确认密钥一致；<br>3. 检查 `config/tokens.yaml` 挂载路径是否为 `/app/config/tokens.yaml` 且 `TOKENS_FILE=/app/config/tokens.yaml`。 |
| **HTTP `403 Forbidden`** | 1. `memo.creator` 与 Token 配置的 `memos_creator` 不一致（例如用 A 的 Webhook 推了 B 的 Memo）；<br>2. Token 的 `write_domains` 不含 `thought`；<br>3. 误用只写 Token（`read_domains: []`）去调用 `/v1/memories/search` | 1. 核对 `/api/auth/me` 返回的精确 `user.name`（如 `users/scarleast`）是否与 `config/tokens.yaml` 中的 `memos_creator` 完全一致；<br>2. 查询接口请改用 `TOKEN_AGY_SCARLEAST`。 |
| **返回 `status: "unchanged"`** | 重复推送了相同内容的 Memo，规范化后 `content_hash` 未变化 | 属正常幂等行为；若确实需要测试更新，请修改 Memo 正文内容后再保存。 |
| **Webhook 无日志 / 连接失败** | 同 LXC 内网方案下两个容器不在同一 Docker 网络，或 Traefik 域名 DNS/TLS 未就绪 | 在 Memos 容器内执行 `curl -v http://personal-memory:8000/health` 或 `curl -v https://memory.gaficat.cn/health` 定位网络连通性。 |
| **回填报 `410 Gone`** | Memos 端点地址被误配为旧版 `/api/v1` | 确保 `MEMOS_BASE_URL` 仅为根域名 `https://memos.gaficat.cn`（末尾不要带 `/api/v1` 或斜杠）。 |

---

## Part 2：安克录音豆（`anker_voice`）真机联调手册

安克录音豆上传到飞书妙记（Minutes）的原始音频为 `.ogg`（Opus 编码），**无需依赖飞书付费文字转写 DOCX（`文字记录`/`智能纪要`）**；**飞书妙记仅作为临时原始音频中转站**，由自建 MinIO/S3 承担长期成对 `.md` + `.ogg` 原文归档与溯源。完整链路如下：

```text
安克录音豆 -> 飞书妙记（仅作临时原始 .ogg 音频中转，零付费 DOCX 依赖）
           -> lark-cli minutes +search 发现新妙记 & 对比 MCP memory_list 增量去重
           -> lark-cli minutes +download 下载原始 .ogg 到 /tmp 临时目录
           -> AGY 原生 read_file（AudioOptions，<=30 分钟分段窗口）直接听录音分析
              结合个人专有名词词表产出两份产物：可读归档 archive.md + 结构化 AnkerVoicePayload
           -> personal-memory s3-upload-voice 将成对 .md + .ogg 归档到 MinIO/S3：
              <prefix>/YYYY/MM/YYYY-MM-DD_HHMMSS_<minute_token>.{md,ogg}
           -> AGY 调用 MCP `memory_save`（source_type="anker_voice"，domain="voice"）
              source_ref="lark:minute:<minute_token>"，raw_ref 指向 S3 归档 .md，metadata 记录 audio_s3_uri
           -> 立即删除 /tmp 临时音频与临时归档文件
```

> **推荐直接使用内置可复用 Skill**：仓库已内置 `.agents/skills/sync-anker-voice/SKILL.md`，已固化了上述全流程（动态获取 `open_id`、增量跳过已同步妙记、处理 `lark-cli` 软链回退、分段原生听录音、应用专有名词词表、上传 MinIO/S3 成对 `.md` + `.ogg`、MCP 入库与临时文件清理，以及 `s3-get` 溯源回查）。若希望在任意工作区全局唤醒该 Skill，可将其复制或软链到 `~/.gemini/config/skills/sync-anker-voice/`（同时确保 `~/.gemini/config/mcp_config.json` 已配置 `personal-memory` MCP 服务）。

---

### 2.1 MinIO / S3 归档前置检查与飞书妙记原始音频下载

#### 1. 验证 MinIO / S3 连通性（`s3-check`）

开始语音联调前，先确认 `.env` 中的 `S3_*` 配置可正常访问目标 Bucket：

```bash
# 宿主机 uv 执行
uv run personal-memory s3-check --json

# 或 Docker 容器内执行
docker compose exec personal-memory personal-memory s3-check --json
```

预期返回 HTTP/退出码 `0` 及如下 JSON：

```json
{"ok": true, "bucket": "personal-memory", "endpoint": "https://minio.gaficat.cn", "prefix": "voice"}
```

#### 2. `lark-cli` 可执行文件检查与回退

部分环境下全局 `lark-cli` 软链可能指向已移除的 nvm 路径，执行前可先检测，不可用时回退至 `npx --yes @larksuite/cli`：

```bash
if command -v lark-cli >/dev/null 2>&1 && lark-cli --version >/dev/null 2>&1; then
  LARK_CLI="lark-cli"
else
  LARK_CLI="npx --yes @larksuite/cli"
fi
```

确认用户态授权有效（需具备 `minutes:minutes.search:read`、`minutes:minutes:readonly`、`minutes:minutes.media:export` 权限），并动态读取当前 `open_id`：

```bash
$LARK_CLI auth status --format json
```

#### 3. 列出近期飞书妙记并查看元信息

```bash
# 按当前用户 open_id 列出最近 20 条妙记
$LARK_CLI minutes +search --as user \
  --owner-ids "<你的_open_id>" \
  --page-size 20 \
  --format json

# 查看单条妙记的标题、create_time（毫秒）、duration（毫秒）与 url
$LARK_CLI minutes minutes get --as user \
  --params '{"minute_token":"<minute_token>"}' \
  --format json
```

#### 4. 下载原始 `.ogg` Opus 音频到 `/tmp`（相对路径约束）

`lark-cli minutes +download` 会校验 `--output-dir` 必须位于当前工作目录下的相对路径（否则报 `unsafe file path`），请务必先 `cd /tmp` 再执行：

```bash
cd /tmp && $LARK_CLI minutes +download --as user \
  --minute-tokens "<minute_token>" \
  --output-dir "./anker-sync-<minute_token>" \
  --overwrite \
  --format json
```

- **飞书处理中状态（`2091003`）**：若录音刚上传仍在飞书云端处理，`minutes +download` 可能返回错误码 `2091003`，稍后重试即可（不依赖任何付费文字转写 DOCX）。
- **精确录音时间 `recorded_at`**：安克录音豆上传的原始音频文件名通常为 `<unix_sec>_<uuid>.ogg`（例如 `1791852594_<uuid>.ogg`），可直接将该 Unix 秒级时间戳换算为带时区的 ISO-8601 `recorded_at`；若文件名不含时间戳，再兜底使用妙记元信息的 `create_time`。

#### 5. 用 `ffprobe` 检查时长、AGY 原生听录音并上传 MinIO/S3 成对归档

安克录音豆的 `.ogg`（Opus）文件可直接由 AGY `read_file` 工具原生读取（无需 `ffmpeg` 转码；仅当未来遇到非原生音频容器时才需用 `ffmpeg` 抽取音轨）：

```bash
# 检查实际时长（秒）与音频编码格式
ffprobe -v error -show_entries format=duration,format_name -of default=noprint_wrappers=1 \
  /tmp/anker-sync-<minute_token>/*.ogg
```

- **`read_file` `AudioOptions` 窗口限制**：默认单次 `5 分钟`（`300000 ms`），**单次最大 `30 分钟`（`1800000 ms`）**，单文件上限 `100 MB`（Opus 65 kbps 下约可覆盖 3.5 小时）。超过 `15 分钟` 的录音建议按 `10–15 分钟` 窗口顺序收听，以便生成高保真的 Markdown 归档文档。
- **上传成对 `.md` + `.ogg` 到 MinIO/S3（`s3-upload-voice`）**：

  ```bash
  uv run personal-memory s3-upload-voice \
    --minute-token "<minute_token>" \
    --recorded-at "2026-04-12T21:15:00+08:00" \
    --md-file "/tmp/anker-sync-<minute_token>/archive.md" \
    --audio-file "/tmp/anker-sync-<minute_token>/<audio_file>.ogg" \
    --json
  ```

  对象键自动按 `<prefix>/YYYY/MM/YYYY-MM-DD_HHMMSS_<minute_token>.{md,ogg}` 生成，命令输出如下结构（可直接填入 `raw_ref` 与 `metadata`）：

  ```json
  {
    "bucket": "personal-memory",
    "md_key": "voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md",
    "md_uri": "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md",
    "audio_key": "voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.ogg",
    "audio_uri": "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.ogg",
    "md_size_bytes": 2480,
    "audio_size_bytes": 5659623
  }
  ```

- **隐私清理（必做）**：完成 `s3-upload-voice` 与 MCP `memory_save` 后，立即删除本地 `/tmp` 临时音频与归档草稿：
  ```bash
  rm -rf "/tmp/anker-sync-<minute_token>"
  ```

---

### 2.2 推荐的 AGY 分析 Prompt 模板（或直接触发 `sync-anker-voice` Skill）

如果已启用 `.agents/skills/sync-anker-voice/SKILL.md`，直接对 AGY 说「同步我最近的安克录音豆到个人记忆」即可自动执行；若手动指定某条妙记联调，可使用以下 Prompt：

```markdown
请按以下「飞书妙记临时音频中转 -> 原生听录音 -> MinIO/S3 成对归档 -> MCP 入库」流程同步飞书妙记 `<minute_token>`（无需读取飞书付费文字转写 DOCX）：

1. 先调用 `memory_list(source_type="anker_voice", limit=200)` 检查 `lark:minute:<minute_token>` 是否已同步（若已存在且未要求强制重跑则跳过）。
2. 使用 `lark-cli`（若软链损坏回退 `npx --yes @larksuite/cli`）先 `cd /tmp` 再执行 `minutes +download --as user --minute-tokens <minute_token> --output-dir ./anker-sync-<minute_token> --overwrite --format json` 下载原始 `.ogg` 音频，并用 `ffprobe` 检查时长。
3. 使用 `read_file`（`AudioOptions`，<=30 分钟窗口；超过 15 分钟建议按 10–15 分钟分段）直接收听完整音频，从音频文件名 `<unix_sec>_<uuid>.ogg` 提取精确 ISO-8601 `recorded_at`（兜底用妙记 `create_time`）。
4. 套用个人专有名词词表（如 `芃芃`、`沥泉科技`）产出两份产物：
   - 可读 Markdown 归档文件 `/tmp/anker-sync-<minute_token>/archive.md`（包含元信息头、摘要、按说话人拆分的时间戳要点、决策与待办、关键原话）
   - 符合 `AnkerVoicePayload` 的结构化 JSON：
     - `source_ref`：固定为 `lark:minute:<minute_token>`（保留飞书妙记侧幂等去重键）
     - `recording_kind`：仅限 `solo_memo` / `dialogue` / `meeting` 三选一
     - **严格按声线/说话人区分归属（极重要）**：`my_points` 只放**我本人**的观点、感受与决定；`other_points` 只放**其他参与者**的观点并标注称呼（如 `"伴侣：..."`、`"同事A：..."`），严禁串话
5. 调用 `uv run personal-memory s3-upload-voice --minute-token <minute_token> --recorded-at <recorded_at> --md-file /tmp/anker-sync-<minute_token>/archive.md --audio-file <ogg_path> --json` 将成对 `.md` + `.ogg` 上传至 MinIO/S3。
6. 调用 MCP `memory_save`（`source_type="anker_voice"`，`source_ref="lark:minute:<minute_token>"`，`domain="voice"`）：
   - `voice_payload.raw_ref` 设为 `{"provider": "s3", "doc_token": "<md_key>", "url": "<md_uri>"}`
   - `metadata` 补充 `audio_s3_key`、`audio_s3_uri`、`s3_bucket`、`minute_token`、`minute_url`、`audio_format`、`duration_sec`
7. 入库成功后**立即执行 `rm -rf /tmp/anker-sync-<minute_token>` 删除本地临时文件**，并汇总 `title`、`recording_kind`、`status`、`memory_ids`、`raw_ref` 与 `audio_s3_uri` 给我确认。
```

---

### 2.3 三类场景可直接复制使用的标准 JSON 样例

以下三份 Payload 严格符合 `anker_voice` Schema：使用 `source_ref: "lark:minute:<token>"` 做去重，使用 `raw_ref: {"provider": "s3", "doc_token": "voice/...", "url": "s3://personal-memory/voice/..."}` 指向 MinIO/S3 归档 Markdown，并在 `metadata` 中保留 `audio_s3_uri` 指向原始 `.ogg`，可直接用于 MCP `memory_save` 或 REST `POST /v1/memories/ingest` 联调。

#### 样例 A：`solo_memo`（轻量个人口述备忘）

> 特点：无需填写 `participants` 和 `other_points`。

```json
{
  "source_type": "anker_voice",
  "source_ref": "lark:minute:obcnSoloDemo001",
  "domain": "voice",
  "voice_payload": {
    "source_ref": "lark:minute:obcnSoloDemo001",
    "recorded_at": "2026-04-12T08:40:00+08:00",
    "recording_kind": "solo_memo",
    "title": "通勤随想：个人记忆库第一阶段目标",
    "summary": "梳理了个人记忆库 v1 的落地优先级：先把 Memos 和安克录音豆跑通，暂不做复杂前端页面，确保数据可回放重建。",
    "my_points": [
      "我认为第一阶段最重要的是稳定沉淀数据，而不是堆砌前端界面",
      "我决定优先验证 embedding 更换时的 replay 重建能力"
    ],
    "decisions_and_todos": [
      "本周完成 Memos Webhook 与录音豆 MCP 真机验收"
    ],
    "tags": ["memory-live-test", "solo", "architecture"],
    "raw_ref": {
      "provider": "s3",
      "doc_token": "voice/2026/04/2026-04-12_084000_obcnSoloDemo001.md",
      "url": "s3://personal-memory/voice/2026/04/2026-04-12_084000_obcnSoloDemo001.md"
    }
  },
  "metadata": {
    "s3_bucket": "personal-memory",
    "audio_s3_key": "voice/2026/04/2026-04-12_084000_obcnSoloDemo001.ogg",
    "audio_s3_uri": "s3://personal-memory/voice/2026/04/2026-04-12_084000_obcnSoloDemo001.ogg",
    "minute_token": "obcnSoloDemo001",
    "audio_format": "ogg/opus",
    "duration_sec": 312.5
  }
}
```

#### 样例 B：`dialogue`（双人对话：验证 `my_points` vs `other_points` 隔离）

```json
{
  "source_type": "anker_voice",
  "source_ref": "lark:minute:obcnDialogueDemo002",
  "domain": "voice",
  "voice_payload": {
    "source_ref": "lark:minute:obcnDialogueDemo002",
    "recorded_at": "2026-04-12T21:15:00+08:00",
    "recording_kind": "dialogue",
    "title": "晚间散步聊五一假期安排",
    "summary": "和伴侣讨论五一假期出行方式，我更偏向海边慢节奏放空，伴侣更希望去川西看雪山自驾，约定周三前查完机票和天气再定。",
    "participants": ["我", "伴侣"],
    "my_points": [
      "我最近工作比较累，五一更想去海边找个安静酒店躺平休息",
      "我担心五一自驾川西堵车且高反风险大"
    ],
    "other_points": [
      "伴侣：很想趁五一去川西看雪山和草原，觉得海边以后随时都能去",
      "伴侣：建议如果担心堵车可以错峰请一天年假"
    ],
    "decisions_and_todos": [
      "周三晚上前一起对比三亚/青岛与川西的机票和天气预报"
    ],
    "key_quotes": [
      "伴侣：可以请一天年假错峰出发"
    ],
    "tags": ["memory-live-test", "travel", "dialogue"],
    "raw_ref": {
      "provider": "s3",
      "doc_token": "voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md",
      "url": "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md"
    }
  },
  "metadata": {
    "s3_bucket": "personal-memory",
    "audio_s3_key": "voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.ogg",
    "audio_s3_uri": "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.ogg",
    "minute_token": "obcnDialogueDemo002",
    "audio_format": "ogg/opus",
    "duration_sec": 685.0
  }
}
```

#### 样例 C：`meeting`（多人会议：验证多人观点、决策与待办沉淀）

```json
{
  "source_type": "anker_voice",
  "source_ref": "lark:minute:obcnMeetingDemo003",
  "domain": "voice",
  "voice_payload": {
    "source_ref": "lark:minute:obcnMeetingDemo003",
    "recorded_at": "2026-04-13T14:00:00+08:00",
    "recording_kind": "meeting",
    "title": "Q2 架构评审：向量存储选型讨论",
    "summary": "团队评审个人与家庭场景的向量库方案。我主张先用单机 SQLite+Chroma 快速验证，同事A希望直接上分布式集群，同事B关注备份与迁移成本，最终决定先落地单机可回放方案。",
    "participants": ["我", "同事A", "同事B"],
    "my_points": [
      "我倾向先用单机 SQLite + Chroma 做验证版，运维负担最小",
      "我提出只要保留原始 ingestion_records 归档，未来随时可以 replay 迁移向量库"
    ],
    "other_points": [
      "同事A：希望一步到位直接部署 PostgreSQL + Qdrant 分布式集群",
      "同事B：重点关心数据备份是否简单，以及更换 embedding 模型时的迁移成本"
    ],
    "decisions_and_todos": [
      "结论：v1 采用单容器 SQLite + Chroma 方案，确保支持一键 replay",
      "待办（我）：周五前补齐 Embedding 切换重建操作文档"
    ],
    "key_quotes": [
      "同事B：只要备份简单、换模型能一键重跑，单机方案我没意见"
    ],
    "tags": ["memory-live-test", "meeting", "architecture"],
    "raw_ref": {
      "provider": "s3",
      "doc_token": "voice/2026/04/2026-04-13_140000_obcnMeetingDemo003.md",
      "url": "s3://personal-memory/voice/2026/04/2026-04-13_140000_obcnMeetingDemo003.md"
    }
  },
  "metadata": {
    "s3_bucket": "personal-memory",
    "audio_s3_key": "voice/2026/04/2026-04-13_140000_obcnMeetingDemo003.ogg",
    "audio_s3_uri": "s3://personal-memory/voice/2026/04/2026-04-13_140000_obcnMeetingDemo003.ogg",
    "minute_token": "obcnMeetingDemo003",
    "audio_format": "ogg/opus",
    "duration_sec": 1520.0
  }
}
```

---

### 2.4 安克录音豆分步验证清单（MCP + REST + CLI）

#### Step 1：写入测试样例（验证 `created`、幂等 `unchanged` 与 S3 `raw_ref` 保存）

**方式 1：在 AGY 中直接通过 MCP `memory_save` 写入**

配置好 AGY 的 Streamable HTTP MCP（见 `README.md`）后，直接将上述样例 A/B/C 发给 AGY（或对真实妙记触发 `sync-anker-voice` Skill），确认首次调用返回：
- `status: "created"`
- `domain: "voice"`
- 非空的 `memory_ids` 列表

再次使用完全相同的 Payload 调用 `memory_save`，确认返回 `status: "unchanged"` 且 `memory_ids` 不变；若为真机音频下载测试，确认 `/tmp/anker-sync-<minute_token>` 已被清理，且 MinIO/S3 中存在成对的 `.md` 与 `.ogg`。

**方式 2：使用 `curl` 通过 REST 接口写入（样例 B 示例）**

```bash
curl -sS -X POST "${MEMORY_BASE_URL}/v1/memories/ingest" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "anker_voice",
    "source_ref": "lark:minute:obcnDialogueDemo002",
    "voice_payload": {
      "source_ref": "lark:minute:obcnDialogueDemo002",
      "recorded_at": "2026-04-12T21:15:00+08:00",
      "recording_kind": "dialogue",
      "title": "晚间散步聊五一假期安排",
      "summary": "和伴侣讨论五一假期出行方式，我更偏向海边慢节奏放空，伴侣更希望去川西看雪山自驾，约定周三前查完机票和天气再定。",
      "participants": ["我", "伴侣"],
      "my_points": [
        "我最近工作比较累，五一更想去海边找个安静酒店躺平休息",
        "我担心五一自驾川西堵车且高反风险大"
      ],
      "other_points": [
        "伴侣：很想趁五一去川西看雪山和草原，觉得海边以后随时都能去",
        "伴侣：建议如果担心堵车可以错峰请一天年假"
      ],
      "decisions_and_todos": [
        "周三晚上前一起对比三亚/青岛与川西的机票和天气预报"
      ],
      "tags": ["memory-live-test", "travel", "dialogue"],
      "raw_ref": {
        "provider": "s3",
        "doc_token": "voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md",
        "url": "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md"
      }
    },
    "metadata": {
      "s3_bucket": "personal-memory",
      "audio_s3_key": "voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.ogg",
      "audio_s3_uri": "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.ogg",
      "minute_token": "obcnDialogueDemo002",
      "audio_format": "ogg/opus",
      "duration_sec": 685.0
    }
  }' | python3 -m json.tool
```

#### Step 2：验证说话人归属隔离（`my_points` vs `other_points`）

在 AGY 中提问（触发 MCP `memory_search`），或通过 CLI / REST 搜索：

```bash
# CLI 检索
docker compose exec personal-memory personal-memory search \
  "五一假期我和伴侣分别想去哪里？" \
  --owner user:scarleast \
  --domain voice
```

```bash
# REST 检索
curl -sS -X POST "${MEMORY_BASE_URL}/v1/memories/search" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "五一假期我和伴侣分别想去哪里？",
    "domains": ["voice"],
    "limit": 5
  }' | python3 -m json.tool
```

**核心验收点**：
- `voice.py` 规范化阶段会将 `my_points` 显式标记为 `[本人]`、将 `other_points` 显式标记为 `[他人]` 后再提取记忆；
- 召回内容必须清晰体现：**「我」想去海边休息、担心川西堵车/高反**，而**「伴侣」想去川西看雪山、建议请年假错峰**；
- 不应出现把「想去川西看雪山」误归因为「用户本人的偏好」的串话现象；
- 同样测试样例 C 搜索 `"向量库架构评审各方观点"`，确认「我倾向单机方案」与「同事A想直接上分布式集群」归属清晰。

#### Step 3：验证 MinIO / S3 成对归档溯源与回查（`raw_ref` + `s3-get`）

检查 Step 2 返回结果中 `items[i]` 的顶层溯源字段及 `metadata`：

```json
{
  "memory_id": "...",
  "content": "...",
  "owner": "user:scarleast",
  "domain": "voice",
  "score": 0.89,
  "source_type": "anker_voice",
  "source_ref": "lark:minute:obcnDialogueDemo002",
  "recorded_at": "2026-04-12T21:15:00+08:00",
  "tags": ["memory-live-test", "travel", "dialogue"],
  "raw_ref": {
    "provider": "s3",
    "doc_token": "voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md",
    "url": "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md"
  },
  "metadata": {
    "s3_bucket": "personal-memory",
    "audio_s3_key": "voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.ogg",
    "audio_s3_uri": "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.ogg",
    "minute_token": "obcnDialogueDemo002",
    "audio_format": "ogg/opus",
    "duration_sec": 685.0
  }
}
```

**跨主机远程回查（推荐，AGY 无需持有本地 S3 密钥）**：

- **AGY MCP**：直接调用 `memory_get_archive(uri="s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md")`，服务端会校验该 URI 归属当前 Token 有权读取的 `owner` + `read_domains` 后返回归档 `.md` 原文。
- **REST API**：
  ```bash
  curl -sS -G "${MEMORY_BASE_URL}/v1/archives/text" \
    -H "Authorization: Bearer ${AGY_TOKEN}" \
    --data-urlencode "uri=s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md" \
    | python3 -m json.tool
  ```

**本地 CLI 回查原文或下载原声（`personal-memory s3-get`）**：

```bash
# 1. 直接在终端打印归档 Markdown 全文（也支持传 bare key 如 voice/2026/...md）
uv run personal-memory s3-get \
  "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.md"

# 2. 需要核对口音/细节时，下载配对的原始 .ogg 音频（听完记得删除）
uv run personal-memory s3-get \
  "s3://personal-memory/voice/2026/04/2026-04-12_211500_obcnDialogueDemo002.ogg" \
  --output /tmp/check-dialogue.ogg
```

在 AGY 对话中也可以直接追问：
> 「帮我回查这条五一讨论的原始归档内容，必要时核对原声细节。」

远程 AGY 会优先通过 MCP `memory_get_archive(uri="<raw_ref.url>")` 拉取 `.md` 归档；仅当位于宿主机且需重听原声时，再使用 `personal-memory s3-get <metadata.audio_s3_uri> --output /tmp/check.ogg`。

#### Step 4：负向校验测试（非法字段拦截）

验证非法 `recording_kind` 或缺失 `recorded_at` 会被直接拒绝（返回 HTTP `422` 或 MCP 校验错误）且不会写入数据库：

```bash
curl -i -sS -X POST "${MEMORY_BASE_URL}/v1/memories/ingest" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "anker_voice",
    "source_ref": "lark:minute:obcnInvalid001",
    "voice_payload": {
      "source_ref": "lark:minute:obcnInvalid001",
      "recording_kind": "podcast",
      "title": "非法类型测试",
      "summary": "缺少 recorded_at 且 recording_kind 非法"
    }
  }'
```

预期返回 `HTTP/1.1 422 Unprocessable Entity`。

---

### 2.5 记忆纠偏、清理与全量重建（Update / Delete / Replay）

联调过程中如果某条提取记忆表述不准确，或联调结束后需要清理测试数据，可按以下方式操作：

#### 1. 修正单条记忆（`memory_update`）

- **AGY MCP**：指示 AGY 调用 `memory_update(memory_id="<目标ID>", content="<修正后的准确描述>")`。
- **REST API**：
  ```bash
  curl -sS -X PATCH "${MEMORY_BASE_URL}/v1/memories/<MEMORY_ID>" \
    -H "Authorization: Bearer ${AGY_TOKEN}" \
    -H "Content-Type: application/json" \
    -d '{"content": "五一假期我倾向去海边休息，伴侣倾向去川西自驾看雪山。"}'
  ```
- **CLI**：
  ```bash
  docker compose exec personal-memory personal-memory update \
    "<MEMORY_ID>" \
    --content "五一假期我倾向去海边休息，伴侣倾向去川西自驾看雪山。" \
    --owner user:scarleast
  ```

#### 2. 删除单条错误记忆（`memory_delete`）

- **AGY MCP**：指示 AGY 调用 `memory_delete(memory_id="<目标ID>")`。
- **REST API**：
  ```bash
  curl -sS -X DELETE "${MEMORY_BASE_URL}/v1/memories/<MEMORY_ID>" \
    -H "Authorization: Bearer ${AGY_TOKEN}"
  ```
- **CLI**：
  ```bash
  docker compose exec personal-memory personal-memory delete \
    --owner user:scarleast \
    --memory-id "<MEMORY_ID>"
  ```

#### 3. 按来源整批清理测试录音记忆（`memory_delete_by_source`）

联调完毕后，推荐按 `source_ref` 一次性级联清理所有测试录音产生的派生记忆：

- **AGY MCP**：指示 AGY 依次对 `lark:minute:obcnSoloDemo001`、`lark:minute:obcnDialogueDemo002`、`lark:minute:obcnMeetingDemo003` 调用 `memory_delete_by_source(source_type="anker_voice", source_ref="...")`。
- **REST API**：
  ```bash
  curl -sS -X DELETE "${MEMORY_BASE_URL}/v1/sources/anker_voice/lark:minute:obcnDialogueDemo002" \
    -H "Authorization: Bearer ${AGY_TOKEN}"
  ```
- **CLI**：
  ```bash
  docker compose exec personal-memory personal-memory delete \
    --owner user:scarleast \
    --source-type anker_voice \
    --source-ref "lark:minute:obcnDialogueDemo002"
  ```

#### 4. 从 SQLite 归档全量重建索引（`replay`）

当你更换 Embedding 模型、调整 `DomainRouter` 路由规则或需要从 `ingestion_records` 重建向量索引时：

```bash
# 仅重建某个 owner 的 voice 域来源
docker compose exec personal-memory personal-memory replay \
  --owner user:scarleast \
  --source-type anker_voice

# 或全量重建（例如切换 Embedding 模型并清空 ./data/chroma 后）
docker compose exec personal-memory personal-memory replay --rebuild --re-route
```

预期输出 `processed`、`succeeded`、`failed`、`cleared_count` 等统计信息（可加 `--json` 输出结构化 JSON），且被标记为 `deleted` 的测试记录不会被重新导入。

---

## Part 3：v1.1 进阶能力真机联调清单

v1.1 新增的所有认知与可观测能力均为**显式手动触发、零后台自动消耗 Token**，并严格受 `TokenPolicy` 权限边界保护。可按以下清单逐项验证（只读检查不会修改正式记忆）。

### 3.1 L0 个人画像、统计与变更历史（只读）

```bash
# 1. L0 个人画像（零 LLM 成本；MCP: memory_profile；CLI: personal-memory profile --json）
curl -sS "${MEMORY_BASE_URL}/v1/memories/profile" \
  -H "Authorization: Bearer ${AGY_TOKEN}" | python3 -m json.tool

# 2. 治理层 + 引擎层统计（MCP: memory_stats；CLI: personal-memory stats --json）
curl -sS "${MEMORY_BASE_URL}/v1/memories/stats" \
  -H "Authorization: Bearer ${AGY_TOKEN}" | python3 -m json.tool

# 3. 全局近期变更历史（MCP: memory_recent_history；CLI: personal-memory recent-history -n 10 --json）
curl -sS "${MEMORY_BASE_URL}/v1/memories/history?limit=10" \
  -H "Authorization: Bearer ${AGY_TOKEN}" | python3 -m json.tool

# 4. 单条记忆变更历史（MCP: memory_history；CLI: personal-memory history <MEMORY_ID> --json）
curl -sS "${MEMORY_BASE_URL}/v1/memories/<MEMORY_ID>/history" \
  -H "Authorization: Bearer ${AGY_TOKEN}" | python3 -m json.tool
```

**检查点**：
- `GET /v1/memories/stats` 返回的 `by_domain` / `by_source_type` 仅包含当前 Token 有权读取的域；
- 用只写 Token（如 `MEMOS_WEBHOOK_TOKEN`）请求上述任一接口均返回 `403 Forbidden`。

### 3.2 跨主机 S3 原文溯源（`GET /v1/archives/text` & MCP `memory_get_archive`）

远端 AGY 无需本地 CLI 或 MinIO 密钥即可安全读取归档 `.md` 原文，同时越权路径会被直接拦截（不会触达 MinIO）：

```bash
# 正向验证：读取已归档且归属当前 owner/read_domains 的 .md URI（预期 200）
curl -sS -G "${MEMORY_BASE_URL}/v1/archives/text" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  --data-urlencode "uri=s3://personal-memory/voice/2026/10/2026-10-13_084954_obcnldukz6bfwbf9d5x8ezor.md" \
  | python3 -m json.tool

# 负向验证：未归属或伪造的 S3 key（预期 403 Forbidden）
curl -i -sS -G "${MEMORY_BASE_URL}/v1/archives/text" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  --data-urlencode "uri=s3://personal-memory/voice/not-owned.md"
```

在 AGY 中可直接调用 MCP `memory_get_archive(uri="<raw_ref.url>")` 验证同等效果；若服务端未配置 `S3_*`，接口将返回 `503 Service Unavailable`。

### 3.3 高级检索与引擎层列表（`search` & `list`）

```bash
# 高级检索：按时间下限 + L7 意图召回 + 返回 layer 字段（可选 search_mode="agentic" 按需开启 LLM 改写）
curl -sS -X POST "${MEMORY_BASE_URL}/v1/memories/search" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "最近计划推进的小项目",
    "domains": ["thought", "voice"],
    "limit": 5,
    "search_mode": "default",
    "intention_limit": 5,
    "created_after": "2026-01-01T00:00:00Z",
    "rerank": true
  }' | python3 -m json.tool

# 引擎层列表：传入 layers / statuses / with_evolution 任意一项即切换引擎层视图（默认不传则保持 v1 SQLite 列表）
curl -sS "${MEMORY_BASE_URL}/v1/memories?layers=l2_fact&statuses=active&with_evolution=true&limit=5" \
  -H "Authorization: Bearer ${AGY_TOKEN}" | python3 -m json.tool
```

对应 CLI 验证：

```bash
uv run personal-memory search "最近计划推进的小项目" \
  --owner user:scarleast -d thought -d voice \
  --intention-limit 5 --created-after 2026-01-01T00:00:00Z --json

uv run personal-memory list --owner user:scarleast -l l2_fact --status active --with-evolution -n 5 --json
```

### 3.4 预提取事实直写（`extracted_facts`）

当上游已完成事实提炼、希望跳过 LLM 提取直写 `L2_FACT` 时（仍保留 `content_hash` 幂等、级联删与 `replay` 能力）：

```bash
# 正向验证（测完请用 DELETE /v1/sources/manual/test-extracted-001 清理）
curl -sS -X POST "${MEMORY_BASE_URL}/v1/memories/ingest" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "manual",
    "source_ref": "test-extracted-001",
    "domain": "thought",
    "extracted_facts": [
      "测试事实：周六上午计划去奥森跑十公里"
    ],
    "language": "zh-Hans"
  }' | python3 -m json.tool

# 负向验证：同时提供 text 与 extracted_facts 必须返回 422
curl -i -sS -X POST "${MEMORY_BASE_URL}/v1/memories/ingest" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "manual",
    "source_ref": "test-extracted-invalid",
    "text": "冲突正文",
    "extracted_facts": ["冲突事实"]
  }'
```

### 3.5 CLI 专属向量无损快照备份与实体库回填

`export`、`import` 与 `build-entity-store` 仅开放于本地 CLI（不暴露 HTTP/MCP 攻击面）：

```bash
# 1. 导出当前 owner 全部记忆节点及原始向量（零 LLM/Embedding 成本）
uv run personal-memory export \
  --owner user:scarleast \
  --output /tmp/scarleast-memory-backup.json \
  --json

# 2. （迁移或空库恢复时）从快照无损恢复
uv run personal-memory import \
  --input /tmp/scarleast-memory-backup.json \
  --owner user:scarleast \
  --require-empty \
  --json

# 3. （可选）从现有 L2 事实回填实体索引（pro / ultra 均支持）
uv run personal-memory build-entity-store \
  --owner user:scarleast -d thought -d voice --json
```

验证完毕后记得清理 `/tmp/scarleast-memory-backup.json`。

### 3.6 前置条件 `409 Conflict` 校验（`evolve` / `sweep` / `build-graph`）

默认配置（`HY_MEMORY_MODE=pro`、`HY_MEMORY_ENABLE_GRAPH=false`）下，调用 System 2 或图谱回填接口必须快速返回清晰的 `HTTP 409 Conflict`（而非 500）：

```bash
# pro 模式下触发 evolve（预期 409 Conflict）
curl -i -sS -X POST "${MEMORY_BASE_URL}/v1/memories/evolve" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"domain": "thought"}'

# HY_MEMORY_ENABLE_GRAPH=false 时触发 build-graph（预期 409 Conflict）
curl -i -sS -X POST "${MEMORY_BASE_URL}/v1/memories/graph/build" \
  -H "Authorization: Bearer ${AGY_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"domain": "thought"}'
```

> 如需启用 System 2 认知演化或知识图谱：在 `.env` 将 `HY_MEMORY_MODE=ultra` 和/或 `HY_MEMORY_ENABLE_GRAPH=true` 后重启服务，再通过 `POST /v1/memories/evolve`（或 MCP `memory_evolve` / CLI `personal-memory evolve --max-batches 1`）、`POST /v1/memories/sweep`（CLI `sweep`）或 `POST /v1/memories/graph/build`（CLI `build-graph`）**按需手动触发**。

# Personal Memory & Family Cognitive Hub — Milestone Roadmap

> 最后更新：2026-12-28
> 状态：`emotion-store` 暂时冻结；当前主线全部围绕 `personal-memory` 推进，按 **M1（个人活水）-> M2（个人大脑与隐私防线）-> M3（飞书家人入口与双轨路由）-> M4（亲密关系闭环）** 演进。

## 1. 总体愿景与架构定位

本路线图将原本分散的个人记忆存储、自动化同步与亲密关系辅助整合为三层解耦架构：

```text
+-------------------------------------------------------------------+
| 1. 前台输入与交互通道                                              |
|    个人无感活水: Memos / AFFiNE / 安克录音豆 / 钱迹账单             |
|    高频对话入口: 飞书机器人 (免 Tailscale, 家人手机即开即用)        |
+---------------------------------+---------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
| 2. 个人认知底座 + 后台大脑 (personal-memory, memory.gaficat.cn)    |
|    - 按 owner 强隔离, 按 domain 逻辑分域与授权                      |
|    - 定期后台状态快照 (精力 / 情绪基调 / 压力源 / 关注点 + 证据链)  |
|    - 双层隐私投影防火墙 (Private Full View vs Partner Weather)     |
+---------------------------------+---------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
| 3. 亲密关系应用层 (飞书关系顾问 + 按需极简 Web 控制台)              |
|    - 私密情绪倾诉 / 伴侣气象台问答 / 沟通建议 / 复盘笔记            |
|    - 原 emotion-store Web 聊天页暂时冻结, 保留 Prompt 与风控资产    |
+-------------------------------------------------------------------+
```

### 核心边界原则
- **气象台原则，而非窃听器原则**：个人原始笔记、消费明细、行踪、私密吐槽默认严格私有，永不跨人透传；跨伴侣仅暴露经本人授权、低分辨率、脱敏后的近期状态信号与沟通建议依据。
- **`emotion-store` 当前状态**：暂时冻结（不继续投入 Web 聊天页 `/chat`、`/chat/shared` 迭代），其已沉淀的 `Agent_Prompt_Strategy_v0.1.md` 与 `Risk_Safety_Strategy_v0.1.md` 将在 M3/M4 复用到飞书通道与关系顾问中；仅在 M4 确有可视化需要时，按需解冻为极简“隐私授权开关 + 月度复盘看板”。

---

## 2. 架构设计总纲：事实源分层与收 / 问 / 聊路由

### 2.1 事实源设计：两段式分层 + 三种入库模式

核心原则：**上游先用最合适的方式把脏数据洗进各自的“领域真值库”，下游再按信号形态稳稳汇总进 `personal-memory`**（不把脏数据硬塞向量库，也不让 LLM 干确定性算术活）。

```text
  [阶段 1: 上游采集与清洗 --> 领域真值库]       [阶段 2: 汇总/安检 --> 统一记忆底座]

  脏结构化源 (招行邮件/未来体检单)
    --[AI Agent/Workflow 清洗]--> 钱迹/专用库 --[模式A: 确定性代码聚合]-->+
                                                 (周/月汇总、环比、大额)  |
                                                                          v
  纯文本碎片与笔记 (Memos / AFFiNE / 飞书随手记)                    +---------------------+
    --[各自原地存真值]-------------------------[模式B: 门卫安检直入]--->|   personal-memory   |
                                                 (黑名单/防重抽/防误归因) | (统一 ingest 契约:  |
                                                                          |  owner/domain/      |
  长音频与多轮会话 (录音豆 / 飞书长对话)                                  |  source_ref/raw_ref/|
    --[AI Workflow 听写提炼]--> S3/AFFiNE -----[模式C: 结构化提炼写入]-->|  content_hash 幂等) |
                                                 (说话人隔离/整段复盘)    +---------------------+
```

- **模式 A（量化 / 高频事实 -> 确定性代码聚合）**：
  - 适用：钱迹账单（已由部署在 LXC 的 `qianji-cmb-sync daemon` 每日 21:00 定时用 AI Agent 完成商户语义归类与模糊退款核销，源码位于 `152:/home/weipeiru/projects/qianji-cmb-sync`）、未来的健康/运动/轨迹。
  - 做法：上游真值留在专用库，下游纯代码按周/月/阈值计算总账、分类占比、环比波动与显著大额支出，零幻觉写入 `domain: finance / health`，绝不把逐笔小额流水塞进记忆库。
- **模式 B（纯文本碎片与笔记 -> 轻量门卫直入）**：
  - 适用：Memos Webhook、AFFiNE 增量同步、飞书“收（Capture）”。
  - 做法：不走重 Workflow，只过规则/可选轻 AI 安检门卫（黑名单过滤、防重抽标记如 `source: anker_voice`、引文防误归因包装、标签分域）+ `content_hash` 幂等直入。
- **模式 C（非结构化音视频与长会话 -> 多步提炼 Workflow）**：
  - 适用：安克录音豆（定时 `agy -p`）、飞书语音、飞书多轮对话结束后的慢轨复盘。
  - 做法：原始资产归档溯源（MinIO S3 / AFFiNE）+ AI 提炼说话人隔离或核心情绪/事实/行动项后写入记忆。
- **AI vs 代码分工准则**：**脏数据清洗、模糊语义判断、跨领域推理交给 AI；算术加总、幂等去重、权限与隐私防火墙交给确定性代码。**

### 2.2 收 / 问 / 聊设计：只在交互入口（飞书）分流

后台自动活水天然只有“收”，不进入交互路由器；只有**飞书机器人**这种单窗口对话入口，才走 **“连发聚合 -> 快轨三向分流 -> 慢轨异步沉淀”**：

```text
飞书消息 --> 1.5~3s 连发聚合 (防碎消息误判)
                 |
                 v
     +---------------------------------------------------+
     |  快轨轻量路由 (<500ms, 规则/命令 + 粘性 + 小模型)  |
     |   0. 显式命令优先: /note /ask /done (跳过分类)     |
     |   1. 安全风控正交前置: high/critical 立即短路中断  |
     |   2. 会话粘性状态机: 倾诉中夹杂事实不跳出情绪模式  |
     +---------------------------------------------------+
                 |
       +---------+-------------------+-------------------+
       |                             |                   |
       v                             v                   v
  [ 收 Capture ]                [ 问 Query ]        [ 聊 Converse ]
  (随手记/日程/想法)            (查记忆/状态/伴侣)   (情绪倾诉 / 闲聊)
       |                             |                   |
  复用模式 B 安检门卫            Tool-Use Agent      状态化专家 Prompt
  直接入 personal-memory        (不写死分类树!      (情绪陪伴 vs 普通助手
  前台只给极轻反馈:              模型按需组合调:      严格隔离, 防出戏)
  Emoji 或一句话确认             search / snapshot /         |
                                 partner_weather /           v (静默超时或/done)
                                 get_archive)        模式 C 慢轨异步复盘
                                                     (丢弃纯寒暄, 提炼入库)
```

- **收（Capture）= 零打扰**：直接复用模式 B 安检门卫入库，前台只给 Emoji 或一句话确认，绝不展开说教或长篇共情。
- **问（Query）= Tool-Use 自由组合**：不手写静态问题路由树，直接让 Agent 按需组合调用 `memory_search`、`memory_state_snapshot`、`memory_partner_weather`、`memory_get_archive`，天然支持跨领域关联问答，并受底层 `TokenPolicy` 与隐私投影硬边界约束。
- **聊（Converse）= 粘性陪伴 + 结束再记**：保持会话粘性防止中途出戏；聊的过程中不急于写库或生成笔记，等静默超时（10–15 分钟）或 `/done` 后由模式 C 慢轨整段复盘，过滤纯寒暄、沉淀高价值记忆。

---

## 3. 个人数据源（活水）接入就绪度总览

| 数据源 | 承载方式 / 宿主机 | 同步机制 | 目标 `domain` | 当前接入状态 | 下一步缺口 |
| --- | --- | --- | --- | --- | --- |
| **Memos 笔记** (`https://memos.gaficat.cn`) | LXC + `personal-memory` | `POST /v1/webhooks/memos` 实时增量 + `memos-backfill` 历史回填；内置两层门卫（规则 + 可选 AI）与标签分域路由（`bc735fd`/`8f36bba`/`fba5c25`） | 按标签分域（`thought` / `work` / `health` / `finance` / `emotion_private`） | **已上线（核心已通）**：LXC 已有 79 条记忆，Webhook 与两层门卫代码已合入 `main` | 核验 LXC 生产环境 Memos 后台 Webhook 投递健康度与 `MEMOS_GATEKEEPER_AI_ENABLED` 开关状态（M1.1） |
| **账单 / 钱迹** (源码 `152:/home/weipeiru/projects/qianji-cmb-sync`，**已部署于 LXC**) | LXC Docker 容器 (`qianji-cmb-sync daemon` 内置每日 21:00 定时任务 + `qianji-mcp:8080`) | 容器化 ephemeral `agy -p` 每日定时从 Gmail 拉取招行账单/交易通知，自动去重、退款处理并同步入钱迹账本 `喵家开销`，配 Certimate 163 SMTP 异常告警 | `finance` | **上游采集与 LXC 定时同步已上线运行**：每日自动同步钱迹已跑通；**尚未将摘要写入 `personal-memory`** | 在 LXC 新增定期财务摘要任务，直连同机 Docker 内网 `qianji-mcp` 汇总周/月分类消费与显著大额支出入库 `domain: finance`（避免逐笔小额流水污染记忆）（M1.2） |
| **安克录音豆** (飞书妙记 -> MinIO S3 -> `personal-memory`) | `lark-cli` + AGY Skill `sync-anker-voice` + MinIO `https://s3.gaficat.cn` | 飞书妙记仅作 `.ogg` 音频中转 -> AGY 原生听写与说话人隔离 -> S3 成对归档 `.ogg`/`.md` -> MCP `memory_save` | `voice` | **手动链路已跑通**：LXC 已有 81 条记忆与 18 份 S3 成对归档，支持 `memory_get_archive` 跨主机溯源 | ① 复用 `qianji-cmb-sync` 的容器化 ephemeral `agy -p` 模式实现定时无人值守同步与认证过期告警；② 同步创建 AFFiNE 人读版录音笔记（附 S3 链接并打 `source: anker_voice` 防重抽标记）（M1.1） |
| **AFFiNE 笔记** (`https://affine.gaficat.cn`) | 自托管 AFFiNE + 官方 AFFiNE MCP | 规划：官方 GraphQL 分页枚举全量/增量 `updatedAt` 文档 -> 拉取 Markdown 正文 -> `content_hash` 幂等入库 | `notes`（可配置/支持标签覆盖） | **尚未接入**（仅已配置官方 AFFiNE MCP，缺少全量列表与同步器） | 实现 `personal-memory affine-sync` CLI 与定时任务，跳过带 `source: anker_voice` 标记的录音归档页防重复入库（M1.1） |
| **个人博客 (`blog`)** | 历史导入 | 一次性/按需批量导入 | `thought` / `work` | **已历史回填**：LXC 已有 167 条记忆 | 非高频活水源，按需手动补充即可 |

---

## 4. 里程碑与 OpenSpec Change 拆分

### Milestone 1：个人数据活水打通（持续输入自动化）
**目标**：让 Memos、录音豆、AFFiNE、账单四大个人数据源持续、自动、幂等地流入 `personal-memory`，为后续“大脑”提供鲜活、高质量数据。

- **Change 1.1：`personal-memory-v1-2-ingestion-automation`**（优先启动）
  - 实现 `personal-memory affine-sync`（对接官方 `affine.gaficat.cn` GraphQL 文档枚举 + Markdown 正文读取，`source_type="affine"`、`source_ref="affine:doc:<doc_id>"`，默认路由 `notes`，自动跳过 `source: anker_voice` 归档页）。
  - 升级 `.agents/skills/sync-anker-voice/SKILL.md`：在保留 MinIO S3 `.ogg`/`.md` 成对归档与 `voice` 记忆抽取的基础上，新增创建 AFFiNE 人读版录音笔记（附 S3 链接 + `source: anker_voice` 防重抽标记）。
  - 参考 `qianji-cmb-sync`（源码 `152:/home/weipeiru/projects/qianji-cmb-sync`，已在 LXC 部署为容器化 `daemon`）的 ephemeral `agy -p` + 内置定时守护进程 + OAuth 回写 + Certimate SMTP 告警模式，提供录音豆 LXC 无人值守定期运行封装与 `lark-cli` 登录态失效告警。
  - 补充 Memos Webhook 生产巡检与就绪度检查清单。
- **Change 1.2：`personal-memory-v1-2b-finance-digest`**
  - 在 LXC 上直连已部署的 `qianji-mcp`（上游 `qianji-cmb-sync daemon` 已每日 21:00 定时保持钱迹数据最新），调用 `summarize_bills` / `query_bills` 定期产出周/月消费趋势、分类占比与显著大额支出摘要，按 `source_type="qianji_digest"`、`domain="finance"` 幂等写入同机 LXC 的 `personal-memory`（跳过逐笔小额流水，保持与 Memos 账单黑名单一致的高信噪比原则）。
- **里程碑验收标准**：连续无人值守运行 1 周，Memos、录音豆、AFFiNE、账单四路新增数据自动、去重、可溯源地进入 `https://memory.gaficat.cn/`。

---

### Milestone 2：个人大脑成型与隐私投影防线
**目标**：用 M1 持续流入的鲜活数据验证后台认知分析的准确度，并建立不可逾越的“本人完整版 vs 伴侣气象台版”隐私防火墙。

- **前置摸底（无代码）**：在 LXC 开启 `HY_MEMORY_MODE=ultra` 与 `HY_MEMORY_ENABLE_GRAPH=true`，对现有真实记忆跑一轮 `build-graph` + `evolve`，评估 Hy-Memory 原生慢思考边界。
- **Change 2.1：`personal-memory-v1-3-state-snapshot-and-privacy`**
  - **后台状态快照（State Snapshot）**：按 `7d` / `30d` 时间窗口结合 `ingestion_records` 原文与记忆生成结构化状态（精力与忙碌度、情绪基调、主要压力源、近期关注点、变化趋势），每条判断附带 `source_ref` 证据链，支持手动与定时触发。
  - **双层隐私投影（Private Full View vs Partner Weather View）**：在服务层与 `TokenPolicy` 中定义跨人投影策略，禁止透传原始消费、行踪、私密吐槽明细，仅输出脱敏状态档位与沟通建议依据，并支持被观察方按 `domain` 控制共享开关。
  - **接口补齐**：补齐 `memory_state_snapshot`、`memory_partner_weather`、`memory_build_graph`、`memory_sweep` 的 REST/MCP/CLI 接口。
- **里程碑验收标准**：基于个人真实活水生成的近期状态快照人工评估“抓得准、非套话”；伴侣视图越权与原始细节防泄露测试 100% 通过。

---

### Milestone 3：家人零门槛入口（飞书机器人 + 快慢双轨路由）
**目标**：解决家人无自托管环境、无 Tailscale、无复杂笔记流的问题，提供手机飞书即开即用的统一入口，并将“随手记 / 倾诉 / 问状态”丝滑分流。

- **Change 3.1：`feishu-inbox-and-dual-track-router`**
  - **飞书通道接入**：基于飞书事件流/长连接接入文字、语音与转发消息，实现 1.5–3 秒连发聚合（Debounce / Burst Merge）及极简显式逃生舱命令（`/note`、`/ask`、`/done`）。
  - **快轨响应路由（Fast Triage）**：复用原 `emotion-store` 风险安全分级（`low`/`medium`/`high`/`critical` 高风险短路中断）+ 会话粘性状态机（防止倾诉中途切出戏）+ 轻量模型分流 **Capture（静默归档，只轻确认不啰嗦）/ Converse（情绪陪伴 vs 普通问答）/ Query（查记忆与状态）**。
  - **慢轨沉淀（Async Session Commit）**：对话段静默超时或显式结束后整段复盘，过滤纯寒暄，按分域写入 `personal-memory` 与可选复盘笔记。
- **里程碑验收标准**：本人连续使用 1 周路由自然不别扭；至少 1 位家人免配置通过飞书完成随手记、倾诉与状态查询。

---

### Milestone 4：亲密关系闭环（伴侣气象台 + 关系顾问）
**目标**：在真实活水、隐私防线与家人飞书入口全部就绪后，跑通夫妻/家庭亲密关系辅助闭环。

- **Change 4.1：`relationship-advisor-and-partner-weather`**
  - 在飞书机器人中开放伴侣状态气象台问答（如“对方近期状态如何 / 沟通建议 / 自身可改善点”），严格只消费 M2 的 `partner_weather` 脱敏投影，绝不越权读取伴侣私有域。
  - 复用 `emotion-store` 既有共情陪伴、不站队调解、复盘笔记及低打扰晨间关怀策略。
  - 按需评估解冻 `emotion-store` 前端为极简 Web 控制台（仅提供隐私投影开关与月度情绪/复盘时间轴看板，不恢复 Web 聊天页）。
- **里程碑验收标准**：双方长期使用中认可“有帮助、有分寸、无被监视感”。

---

## 5. 变更索引与执行顺序

1. `openspec/changes/personal-memory-v1-2-ingestion-automation/`（M1.1 — 下一步优先 apply）
2. `openspec/changes/personal-memory-v1-2b-finance-digest/`（M1.2）
3. `openspec/changes/personal-memory-v1-3-state-snapshot-and-privacy/`（M2）
4. `openspec/changes/feishu-inbox-and-dual-track-router/`（M3）
5. `openspec/changes/relationship-advisor-and-partner-weather/`（M4）

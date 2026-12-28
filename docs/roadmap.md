# Personal Memory & Family Cognitive Hub — Milestone Roadmap

> 最后更新：2026-12-28
> 状态：`emotion-store` 暂时冻结；当前主线全部围绕 `personal-memory` 推进，按 **M1（个人活水）-> M2（个人大脑与隐私防线）-> M3（飞书家人入口与双轨路由）-> M4（亲密关系闭环）** 演进。

## 1. 总体愿景与架构定位

本路线图将原本分散的个人记忆存储、自动化同步与亲密关系辅助整合为三层解耦架构：

```text
+-------------------------------------------------------------------+
| 1. 前台输入与交互通道                                              |
|    被动自动 Inbox: Gmail / Memos / AFFiNE / 安克录音豆               |
|    主动交互 Inbox: 飞书机器人 (免 Tailscale, 家人手机即开即用)       |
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

## 2. 架构设计总纲：唯一角色定位 + 三步统一流 + 4 种落法

### 2.1 系统组件唯一角色与“进工具 ≠ 进记忆”底线

为避免工具角色重影与记忆库被外部资料污染，每个系统只承担**唯一清晰角色**，并坚守 **“存进工具 ≠ 必须进记忆”** 底线（`personal-memory` 只收关于本人的事实、经历、想法、情绪与决策；别人原文的纯摘抄、网页剪藏与原始账单流水留在原工具中，不抽进个人认知记忆）：

- **Inbox 入口层（4 个，全部允许分叉，单条支持 1 拆 N）**：
  - 被动自动 Inbox：**Gmail 邮箱**（招行账单只是首条已上线支线，未来可扩展其他邮件）、**Memos**（短想法/个人金句/随手截图，门卫只放行本人想法进记忆）、**安克录音豆**（原始语音）；
  - 主动交互 Inbox：**飞书机器人**（薄交互前端，上下文按会话 15 分钟或 `/done` 结案清空、永不无限膨胀；额外带实时安全风控与问/聊响应）。
- **领域真值库（2 个，干净专业，人可直接维护，不当杂物收件箱）**：
  - **钱迹**：唯一财务真值库（统一查重/分类，经 M1.2 周期与大额摘要向 `personal-memory` 供货）；
  - **AFFiNE**：长文知识与资料真值库（原创长笔记 + 录音/复盘人读纪要 + 网页剪藏；`affine-sync` 只抽原创长笔记进 `personal-memory`，黑名单跳过 `剪藏`/`clip` 与带 `source: anker_voice`/`source: feishu_reflection` 标记的归档页）。
- **原始不可变冷归档（1 个，不属于业务真值库）**：
  - **MinIO S3**：专存录音豆原始 `.ogg` 音频与不可变 `.md` 底稿，仅用于跨主机溯源回查、听原声和灾备重放。
- **统一认知底座（1 个）**：
  - **`personal-memory`**：唯一长期记忆、后台大脑状态快照与双层隐私投影交汇点。

### 2.2 统一三步数据流（无重影、无环、不重复）

全系统固定使用统一三步术语：**`1. 入口归一化（纯代码，0 LLM） --> 2. 意图与动作拆解（轻量决策） --> 3. 落盘/执行（4 种落法）`**：

```text
  【1. Inbox 入口层 (接原始输入, 允许分叉 1 拆 N)】
    * 被动自动 Inbox : Gmail 邮箱 / Memos (碎片与截图) / 安克录音豆 (原始语音)
    * 主动交互 Inbox : 飞书机器人 (文字/图片/语音, 有界会话 15m 结案永不膨胀)
                                  |
                      [Step 1: 入口归一化 (纯代码, 0 LLM)]
                      * 飞书 1.5~3s 连发聚合、提取图/语音、补齐发送人与时间
                      * 录音豆原始 .ogg/.md --> [MinIO S3 不可变冷归档]
                                  |
                                  v
                      [Step 2: 意图与动作拆解 (轻量决策输出 JSON)]
                      * 交互入口先过 /note /ask /done 直通与正交安全风控
                      * 拆出 mode (capture/query/converse) 与 actions (bill_record/memory_note)
                                  |
              +-------------------+-------------------+-------------------+
              | bill_record       | 录音/复盘人读纪要  | memory_note(短)   |
              v                   v                   v                   |
  【2. 领域真值库与写穿复用】                                               |
    +-----------------+   +-------------------+   +-------------------+   |
    |   钱迹 (管账)    |   | AFFiNE (长文与    |   | Memos (飞书短想法 |   |
    | 固定4步轻Workflow|   |  人读纪要/剪藏)   |   |  写穿专属账号,    |   |
    | 查重+分类+入账   |   |  跳过剪藏与归档页 |   |  复用Webhook+门卫)|   |
    +---+---------+---+   +---+-----------+---+   +---+-----------+---+   |
        |         |           |           |           |           |       |
        |  (账单唯一出口:     |  (原创长文增量,       |  (Webhook门卫入库) | (录音结构化 /
        |   M1.2周/月摘要)    |   跳过剪藏/归档)      |           |       |  对话结案复盘)
        |         |           |           |           |           |       |
        |         +-----------+-----------+-----------+-----------+-------+
        |                                 |
        |                                 v
        |  【3. 统一认知底座】  +---------------------+
        |                      |   personal-memory   |  <-- 唯一记忆 + 大脑 + 隐私防火墙
        |                      +----------+----------+
        |                                 |
        | (本人查精确账单)  (本人查剪藏/长文) | (记忆/快照/S3归档/伴侣气象台) (本人查原碎片)
        +-----------------------+---------+-----------------------+
                                |
                                v  [严格权限隔离: 跨人仅可读 partner_weather!]
                 飞书 [问 Query] / [聊 Converse] / M4 关系顾问
                 * 问: Tool-Use 自由组合查 personal-memory + 本人钱迹/AFFiNE/Memos/S3
                 * 聊: 默认轻读 personal-memory 保持共情, 按需回溯本人原文/真值库
```

### 2.3 三条防乱铁律与 4 种落法实现模式

#### 三条防乱铁律
1. **交汇点抽成共享原子动作**：不论账单来自 Gmail（招行支线）、飞书截图、Memos 截图还是录音豆口述，统一调用同一套 **【记入钱迹】共享能力**，代码只写一份、永不重复记账。
2. **每类事实只有一个向 `personal-memory` 供货的唯一出口**：
   - 账单类 -> **只从钱迹经 M1.2 摘要出口进 `finance`**（任何入口拆出的 `bill_record` 绝不直接把流水写进记忆）；
   - 录音类 -> **只从 `anker_voice` 进 `voice`**（AFFiNE 跳过 `source: anker_voice` 归档页）；
   - 飞书短想法 -> **写穿至该用户的 Memos 账号**，由 Memos Webhook 自动走门卫入库（飞书不重复写记忆，且改/删 Memos 自动级联更新/删除记忆；无 Memos 账号的用户可直写 `personal-memory`）；
   - 飞书对话复盘 -> 结案后直接写 `personal-memory`，可选同步一份人读复盘到 AFFiNE（打 `source: feishu_reflection` 标记供 `affine-sync` 跳过）；
   - AFFiNE 网页剪藏 -> 留在 AFFiNE 当资料库，由黑名单规则（`剪藏`/`clip`）跳过不入个人记忆。
3. **AI vs 代码工程分工（绝不每层堆 Agent）**：
   - **纯代码（0 LLM）**：所有入口归一化、连发聚合、规则门卫与黑名单、钱迹周/月算术统计、哈希幂等、TokenPolicy 与隐私硬隔离、缓存读取；
   - **AI / Agent**：脏源清洗与识图听写、1 次轻量决策 JSON 分类（`deepseek-flash`，约 300ms）、问答 Tool-Use、有界对话陪伴、后台状态快照与关系建议。

#### 飞书交互入口的 4 种落法实现（1 个进程，每轮只唤醒 1 个处理器）
- **落法 A（`bill_record` -> 钱迹）**：**固定 4 步轻 Workflow**（AI 提金额/商户 -> 代码查 `qianji:query_bills` 去重 + `list_categories` 分类 -> `add_bill` 入账 -> 飞书回确认），不直接写记忆。
- **落法 B（`memory_note` -> Memos）**：**纯 Python HTTP 函数（0 额外 LLM）**，直接 `POST /api/memos` 写入该用户专属 Memos 账号（Memos 多租户天然支持为家人建独立账号），由 Memos Webhook 自动走门卫入记忆，飞书只回 Emoji 或一句话确认。
- **落法 C（`query` 问）**：**Tool-Use 只读 Agent**，不仅可查 `personal-memory`（`memory_search`、`memory_state_snapshot`、`memory_partner_weather`、`memory_get_archive` 读 S3 录音原文），还可按需**直查本人的领域真值库与事实源**（如查钱迹精确单笔账单、查 AFFiNE 网页剪藏与长文原文、查本人 Memos 近期碎片），答完即走、不落库；**跨人查询严格禁止直查伴侣任何真值库，只能读 `partner_weather`**。
- **落法 D（`converse` 聊）**：**有界对话 Agent（近 10~20 轮，保持情绪粘性）+ 1 个后台异步结案函数**；默认轻读 `personal-memory` 保持共情流畅，聊到具体事件需要核对细节时也允许按需只读回溯**本人**的 S3 录音原文或 AFFiNE/钱迹记录；静默 15 分钟或 `/done` 时清空当前上下文（永不膨胀），后台过滤纯寒暄，有价值会话沉淀进 `personal-memory` 并可选落一篇 AFFiNE 复盘（打 `source: feishu_reflection` 标记）。

---

## 3. 个人数据源（活水）接入就绪度总览

| 数据源 | 承载方式 / 宿主机 | 同步机制 | 目标 `domain` | 当前接入状态 | 下一步缺口 |
| --- | --- | --- | --- | --- | --- |
| **Memos 笔记** (`https://memos.gaficat.cn`) | LXC + `personal-memory` | `POST /v1/webhooks/memos` 实时增量 + `memos-backfill` 历史回填；内置两层门卫（规则 + 可选 AI）与标签分域路由（`bc735fd`/`8f36bba`/`fba5c25`） | 按标签分域（`thought` / `work` / `health` / `finance` / `emotion_private`） | **已上线（核心已通）**：LXC 已有 79 条记忆，Webhook 与两层门卫代码已合入 `main` | 核验 LXC 生产环境 Memos 后台 Webhook 投递健康度与 `MEMOS_GATEKEEPER_AI_ENABLED` 开关状态（M1.1） |
| **Gmail 邮箱（首条支线：招行账单 -> 钱迹）** (源码 `152:/home/weipeiru/projects/qianji-cmb-sync`，**已部署于 LXC**) | LXC Docker 容器 (`qianji-cmb-sync daemon` 内置每日 21:00 定时任务 + `qianji-mcp:8080`) | Gmail 作为通用被动自动化 Inbox；首条已上线支线通过容器化 ephemeral `agy -p` 每日拉取招行账单/交易通知，去重与退款处理后写入钱迹账本 `喵家开销`，配 Certimate 163 SMTP 告警（未来可扩展行程/健康/订阅等邮件支线） | `finance`（首条支线） | **Gmail 账单支线与 LXC 定时同步已上线运行**：每日自动同步钱迹已跑通；**尚未将摘要写入 `personal-memory`** | 在 LXC 新增定期财务摘要任务，直连同机 Docker 内网 `qianji-mcp` 汇总周/月分类消费与显著大额支出入库 `domain: finance`（避免逐笔小额流水污染记忆）（M1.2） |
| **安克录音豆** (飞书妙记 -> MinIO S3 -> `personal-memory`) | `lark-cli` + AGY Skill `sync-anker-voice` + MinIO `https://s3.gaficat.cn` | 飞书妙记仅作 `.ogg` 音频中转 -> AGY 原生听写与说话人隔离 -> S3 成对归档 `.ogg`/`.md` -> MCP `memory_save` | `voice` | **手动链路已跑通**：LXC 已有 81 条记忆与 18 份 S3 成对归档，支持 `memory_get_archive` 跨主机溯源 | ① 复用 `qianji-cmb-sync` 的容器化 ephemeral `agy -p` 模式实现定时无人值守同步与认证过期告警；② 同步创建 AFFiNE 人读版录音笔记（附 S3 链接并打 `source: anker_voice` 防重抽标记）（M1.1） |
| **AFFiNE 笔记** (`https://affine.gaficat.cn`) | 自托管 AFFiNE + 官方 AFFiNE MCP | 规划：官方 GraphQL 分页枚举全量/增量 `updatedAt` 文档 -> 拉取 Markdown 正文 -> 黑名单跳过网页剪藏（`剪藏`/`clip`）与归档页 -> `content_hash` 幂等入库 | `notes`（可配置/支持标签覆盖） | **尚未接入**（仅已配置官方 AFFiNE MCP，缺少全量列表与同步器） | 实现 `personal-memory affine-sync` CLI 与定时任务，跳过网页剪藏及 `source: anker_voice`/`source: feishu_reflection` 归档页防重复与防污染（M1.1） |
| **个人博客 (`blog`)** | 历史导入 | 一次性/按需批量导入 | `thought` / `work` | **已历史回填**：LXC 已有 167 条记忆 | 非高频活水源，按需手动补充即可 |

---

## 4. 里程碑与 OpenSpec Change 拆分

### Milestone 1：个人数据活水打通（持续输入自动化）
**目标**：让 Memos、录音豆、AFFiNE、账单四大个人数据源持续、自动、幂等地流入 `personal-memory`，为后续“大脑”提供鲜活、高质量数据。

- **Change 1.1：`personal-memory-v1-2-ingestion-automation`**（优先启动）
  - 实现 `personal-memory affine-sync`（对接官方 `affine.gaficat.cn` GraphQL 文档枚举 + Markdown 正文读取，`source_type="affine"`、`source_ref="affine:doc:<doc_id>"`，默认路由 `notes`，自动跳过网页剪藏黑名单 `剪藏`/`clip` 与 `source: anker_voice`/`source: feishu_reflection` 归档页）。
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
  - **飞书通道接入**：基于飞书事件流/长连接接入文字、图片（含支付截图）、语音与转发消息，实现 1.5–3 秒连发聚合（Debounce / Burst Merge）及极简显式逃生舱命令（`/note`、`/ask`、`/done`）。
  - **快轨三步处理与 4 种落法（入口归一化 -> 意图与动作拆解 -> 落盘/执行）**：复用原 `emotion-store` 风险安全分级（`low`/`medium`/`high`/`critical` 高风险短路中断）+ 有界会话粘性状态机（近 10~20 轮，静默 15 分钟或 `/done` 自动结案清空、永不膨胀）+ 1 次轻量决策 JSON 分类，按结果只唤醒 1 个处理器：**落法 A**（`bill_record` 走固定 4 步轻 Workflow 写钱迹）、**落法 B**（`memory_note` 纯 HTTP 写穿用户专属 Memos 账号，自动复用 Memos Webhook + 门卫入记忆）、**落法 C**（`query` 走 Tool-Use 只读问答）、**落法 D**（`converse` 陪伴，结案后慢轨过滤纯寒暄并沉淀复盘至 `personal-memory` 及可选 AFFiNE `source: feishu_reflection`）。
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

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

## 2. 架构设计总纲：全入口可分叉 + 共享动作落地点 + 唯一供货出口

### 2.1 整体数据流与防乱铁律

现实中**每一个入口本质上都是通用可分叉的 Inbox，且单条输入允许“一拆多”**——无论是被动自动的 **Gmail 邮箱**（招行账单邮件只是其中一条支线，未来还会有行程单、体检/医疗通知、订阅与重要提醒）、Memos（感悟与支付截图混存）、安克录音豆（一段语音里同时提到开销与工作想法），还是主动交互的 **飞书机器人**（文字/图片/语音/提问/倾诉）。

为了避免不同入口各自重写一套分叉逻辑、或造成“同一件事被重复抽进记忆库”，整个系统统一采用 **“通用 Inbox 归一化 -> 动作拆解（支持 1 拆 N）-> 共享领域动作 -> 唯一记忆供货出口”** 的无环有向图（DAG）设计：

```text
  【所有通用 Inbox (全部允许分叉, 无特例)】
    * 被动自动 Inbox: Gmail 邮箱(招行账单只是其一) / Memos(文/图) / 录音豆(语) / AFFiNE
    * 主动交互 Inbox: 飞书机器人(文/图/语)
                                     |
                      (1. 入口归一化 + 原始归档)
                      * Gmail  -> 按发件人/主题/语义过滤有效邮件 (招行账单等)
                      * 录音豆 -> 原始 .ogg/.md 存 [MinIO S3 不可变归档 (溯源/重放)],
                                  人读纪要写 [AFFiNE (打 source: anker_voice 标记)]
                      * Memos / AFFiNE -> 原地真值留档
                      * 飞书   -> 1.5~3s 连发聚合 + 图/语归一化
                                     |
                                     v
           +---------------------------------------------------+
           |  2. 意图与动作拆解 (单条输入可拆出 0 / 1 / N 个动作)|
           |     * 交互入口(飞书)额外处理: 安全风控 + 问 / 聊响应 |
           |     * 所有入口的“收”统一产出标准化 Action:          |
           |         - bill_record  (账单/支付截图/口述开销)    |
           |         - memory_note  (想法/经历/情绪/工作记录)   |
           +-------------------------+-------------------------+
                                     |
                    +----------------+----------------+
                    | (同一条录音/消息可同时触发多个动作!)
                    v                                 v
        +-----------------------+         +-----------------------+
        | 共享动作: 记入钱迹     |         | 共享动作: 写记忆       |
        | (统一识图/查重/分类    |         | (安检门卫 + 去重       |
        |  -> qianji MCP 入账)  |         |  + 防误归因)           |
        +-----------+-----------+         +-----------+-----------+
                    |                                 |
                    v                                 |
            [真值库: 钱迹]                            | (原地真值库:
                    |                                 |  Memos / AFFiNE)
           (账单唯一供货出口:                         |
            M1.2 确定性周/月+大额摘要)                | (按 domain 入库:
                    |                                 |  thought / voice / notes / work)
                    +----------------+----------------+
                                     |
                                     v
                          +---------------------+
                          |   personal-memory   |  <-- 唯一认知交汇点 (永不重复入库)
                          |  记忆 + 大脑 + 隐私  |
                          +---------------------+
```

> **关于存储角色区分**：
> - **领域真值库（活数据，支持业务增删改查）**：**钱迹**（管账）、**AFFiNE**（管长文笔记与人读录音纪要）、**Memos**（管短碎片）。
> - **原始不可变归档（冷存储，仅用于溯源与重放）**：**MinIO S3**（存录音豆原始 `.ogg` 音频与不可变 `.md` 底稿），不属于业务真值库。

#### 保持系统长期不乱的三条铁律
1. **交汇点做成“共享原子动作”，入口只做分发**：
   - 不论账单来自 Gmail 邮箱（如招行账单支线）、飞书支付截图、Memos 截图还是录音豆口述，全部调用同一套 **【记入钱迹】共享能力**（统一查钱迹去重、智能分类、`add_bill`），绝不在每个入口各写一套记账逻辑。
2. **每类事实只有一个向 `personal-memory` 供货的“唯一出口”（杜绝循环与重复）**：
   - **账单类 -> 唯一出口是【钱迹】（M1.2 周期/大额摘要）**：任何入口拆出的 `bill_record` 只写钱迹，**绝不直接把流水写进记忆库**（若同条消息附带“后悔冲动消费”等真实反思，只把反思拆成 `memory_note` 入库）。
   - **录音类 -> 唯一出口是【录音豆流程】（`anker_voice`）**：顺手写入 AFFiNE 供人阅读的笔记打 `source: anker_voice` 标记，AFFiNE 同步器跳过，**绝不二次抽取**。
   - **普通文本/对话 -> 各自原地出货**：Memos 非账单笔记、AFFiNE 普通笔记、飞书随手想法与对话复盘互不重叠。
3. **AI vs 代码的工程分工（绝不每层堆一个 Agent）**：
   - **纯代码（0 LLM）**：所有入口收发与连发聚合、规则黑名单/防重抽标记、钱迹周/月算术汇总与大额阈值筛选、`content_hash` 幂等、TokenPolicy 与隐私投影硬边界、缓存快照读取。
   - **AI / Agent（精准用在刚需点）**：脏数据语义清洗与识图/听写（招行邮件、录音豆 `.ogg`、支付截图）、飞书快轨意图分诊与情绪陪伴、跨领域状态快照与关系建议。

### 2.2 交互入口（飞书机器人）的“收 / 问 / 聊”三向设计

只有**飞书机器人**这种人工对话窗口需要实时三向分流（1 个服务进程，按轻量分诊结果只调用 1 个对应处理器）：

- **安全风控前置 + 显式命令优先**：命中 `/note`、`/ask`、`/done` 直接跳过分类；正交安全风控（`high`/`critical`）立即短路中断。
- **收（Capture）= 动作分发 + 零打扰确认**：拆解出标准化动作分发到对应共享落地点（支付截图/口述开销 -> 钱迹共享流并回入账确认；纯想法 -> 文本门卫直入 `personal-memory` 并回 Emoji/一句话确认；支持一拆多），不展开说教或长篇共情。
- **问（Query）= Tool-Use 自由组合**：不手写静态问题路由树，由问答 Agent 按需组合调用只读工具（`memory_search`、`memory_state_snapshot`、`memory_partner_weather`、`memory_get_archive`，必要时查 `qianji`），天然支持跨领域关联查询。
- **聊（Converse）= 粘性陪伴 + 结束再沉淀**：维护会话粘性状态机（防止倾诉中途夹杂事实而跳出陪伴模式）；聊完静默 10–15 分钟或 `/done` 后由后台慢轨整段通读，过滤纯寒暄，提炼高价值记忆（及可选动作）入库。

---

## 3. 个人数据源（活水）接入就绪度总览

| 数据源 | 承载方式 / 宿主机 | 同步机制 | 目标 `domain` | 当前接入状态 | 下一步缺口 |
| --- | --- | --- | --- | --- | --- |
| **Memos 笔记** (`https://memos.gaficat.cn`) | LXC + `personal-memory` | `POST /v1/webhooks/memos` 实时增量 + `memos-backfill` 历史回填；内置两层门卫（规则 + 可选 AI）与标签分域路由（`bc735fd`/`8f36bba`/`fba5c25`） | 按标签分域（`thought` / `work` / `health` / `finance` / `emotion_private`） | **已上线（核心已通）**：LXC 已有 79 条记忆，Webhook 与两层门卫代码已合入 `main` | 核验 LXC 生产环境 Memos 后台 Webhook 投递健康度与 `MEMOS_GATEKEEPER_AI_ENABLED` 开关状态（M1.1） |
| **Gmail 邮箱（首条支线：招行账单 -> 钱迹）** (源码 `152:/home/weipeiru/projects/qianji-cmb-sync`，**已部署于 LXC**) | LXC Docker 容器 (`qianji-cmb-sync daemon` 内置每日 21:00 定时任务 + `qianji-mcp:8080`) | Gmail 作为通用被动自动化 Inbox；首条已上线支线通过容器化 ephemeral `agy -p` 每日拉取招行账单/交易通知，去重与退款处理后写入钱迹账本 `喵家开销`，配 Certimate 163 SMTP 告警（未来可扩展行程/健康/订阅等邮件支线） | `finance`（首条支线） | **Gmail 账单支线与 LXC 定时同步已上线运行**：每日自动同步钱迹已跑通；**尚未将摘要写入 `personal-memory`** | 在 LXC 新增定期财务摘要任务，直连同机 Docker 内网 `qianji-mcp` 汇总周/月分类消费与显著大额支出入库 `domain: finance`（避免逐笔小额流水污染记忆）（M1.2） |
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
  - **飞书通道接入**：基于飞书事件流/长连接接入文字、图片（含支付截图）、语音与转发消息，实现 1.5–3 秒连发聚合（Debounce / Burst Merge）及极简显式逃生舱命令（`/note`、`/ask`、`/done`）。
  - **快轨响应路由与共享动作分发（Fast Triage & Multi-Action Sink Dispatch）**：复用原 `emotion-store` 风险安全分级（`low`/`medium`/`high`/`critical` 高风险短路中断）+ 会话粘性状态机 + 轻量分流 **Capture（支持一拆多动作分发：支付截图/口述开销派给共享【记入钱迹】流写钱迹并回入账确认；纯想法过门卫写 `personal-memory` 并轻确认）/ Converse（情绪陪伴 vs 普通问答）/ Query（Tool-Use 自由组合查记忆、状态与账本）**；同时让 Memos 账单截图与录音豆口述账单也可按需复用同一套共享记账能力。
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

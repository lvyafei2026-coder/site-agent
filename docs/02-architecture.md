# 02 · 架构

> 一篇讲完：分成哪几层、依赖为什么只能单向、谁负责装配、一次请求在运行时怎么走、
> 部署在哪里、和站群其它系统怎么划界。

## 1. 分层

```
┌──────────────────────────────────────────────────────────────┐
│ 入口      main.py:serve() 只起 uvicorn；两个业务入口各一条线                       │
│           线1 用户线 POST /run；线2 热词线 POST /hotwords；线3 建页线 POST /page（前端按需触发）          │
│           python -m src.app.main 常驻 HTTP；run() 可单跑用户线                     │
├──────────────────────────────────────────────────────────────┤
│ 编排      graph/（user_graph · hotword_graph〔图+运行入口〕· state · constants · edges）│
├──────────────────────────────────────────────────────────────┤
│ 节点      nodes/（intent · processing · validation · output · error · hotword_nodes）│
├──────────────────────────────────────────────────────────────┤
│ 服务      services/（llm · prompt · tool · evaluation · hotword_service）      │
├──────────────────────────────────────────────────────────────┤
│ 工具      tools/（base 契约 · 6 个域 · registry 装配 · adapters）│
├──────────────────────────────────────────────────────────────┤
│ 外围      memory/ · llm/ · prompts/ · observability/ · utils/   │
└──────────────────────────────────────────────────────────────┘
        config.py（Settings 单例 + 站群清单 + 意图枚举）贯穿全局
```

| 层 | 职责 | 允许依赖 |
|---|---|---|
| `api` / `main` | 收请求、构造入口 state、常驻拉起双线、返回结果 | graph |
| `graph` | 图组装、状态契约、路由条件、运行入口 | nodes、memory（后台图只依赖 nodes） |
| `nodes` | 单个步骤的逻辑，读 state 写 state | services、models |
| `services` | 跨节点复用的能力（LLM、prompt、工具分发、评分、单词分析） | tools、prompts、llm、observability |
| `tools` | 25 个工具的定义与实现、外部 IO 适配器 | adapters（+ 包内 base） |
| `adapters` | 真实外部系统（D1 / KV / GitHub / radar / GSC / Reddit / Dev.to / Resend） | 标准库、requests、config |
| `memory` `llm` `prompts` `observability` `utils` | 基础设施 | config |

## 2. 唯一一条依赖规则

> **服务层可以依赖工具层，工具层绝不能依赖服务层。**

工具层还要再守三条更细的（全仓共四条）：

1. `tools/base.py` 是包内叶子：只依赖标准库与 pydantic，不 import 任何 `src.app.*`。
2. 没有函数内 `import` 解环：装配顺序由模块层级保证（`registry → *_tools → base`）。
   入口与编排层同样如此——两张图在 `graph/` 下对称命名（`user_graph` / `hotword_graph`），
   节点在 `nodes/hotword_nodes.py`，运行入口 `graph/hotword_graph.py` 顶层静态取图；
   统一门面是 `graph/__init__.py`，`main.py` 与 `api/routes.py` 只从 graph 包取能力，
   不穿透 services / tools / adapters。环从结构上消除而非靠延迟导入绕过。
3. 全仓禁止函数内 `import src.app.*`：包内依赖一律在模块顶层声明。
   `adapters/` 里第三方可选依赖（`google-api-python-client` / `langsmith` / `openai`）的
   按需加载不在此列——那是零开销设计，不是拿延迟导入解加载期环。

四条都由 `test/test_architecture.py` 用 AST 扫描守着，违反了先在测试里红，
而不是部署后 `ModuleNotFoundError`。

## 3. 谁负责装配

项目里只有五处「组装」，位置都是固定的：

| 装配物 | 位置 | 说明 |
|---|---|---|
| 配置 | `config.py:settings` | 唯一读 `.env` 的地方；其余模块只 import 常量 |
| 站群清单 | `config.py:SITES` ← `config/sites.json` | 站点信息是数据不是代码，重名直接抛错 |
| 实现门面 | `tools/registry.py:RuntimeService` | 6 个域 Ops 的多继承组合，本身没有实现 |
| 工具实例 | `tools/registry.py:tool_registry` | 把门面注入 25 个工具，一次构造 |
| 图（用户线） | `graph/user_graph.py:get_user_graph()` | `lru_cache(1)`，checkpointer 连接跟着复用 |
| 图（热词线） | `graph/hotword_graph.py:get_hotword_graph()` | 热词逐词循环图，`lru_cache(1)`，无 checkpointer |
| 运行入口 | `graph/hotword_graph.py:run_hotwords()` | 构造 state → invoke 循环图 → summarize，与图同文件 |

工具拿实现的唯一途径是构造注入：

```python
class RuntimeTool(BaseTool):
    def __init__(self, ops):        # registry 传进来
        self.ops = ops
    def run(self, **kwargs):
        return getattr(self.ops, self.method)(...)
```

好处是「换实现只换一处」：生产是模块级 `tool_registry`，测试是
`tool_registry.bind(FakeRuntime())`，25 个工具同时切换，没有全局单例要找。

## 4. 运行时：一次 `/run`

```mermaid
sequenceDiagram
  participant C as 调用方(cron/人)
  participant A as api/routes.py
  participant G as graph(state)
  participant N as nodes
  participant S as services
  participant T as tools
  participant X as adapters

  C->>A: POST /run {input_text, intent?, tools?, thread_id?}
  A->>G: initial_state() + thread_id 默认 run-<ms>
  G->>N: classify_intent
  N->>S: prompt_service + llm_service（无 key 则回退）
  G->>N: run_processing
  N->>S: extract_fields()
  N->>S: tool_service.execute_for_intent()
  S->>T: 逐个工具 run()
  T->>X: D1 / KV / radar / GSC / GitHub …
  X-->>T: 结果或异常
  T-->>S: ToolOutput{ok, result, error}
  G->>N: validate_result（覆盖率 + 置信度 + 全失败判定）
  alt 通过
    G->>N: build_output → WorkflowResult.render()
  else 未通过且 retry_count < MAX_VALIDATION_RETRIES
    G->>N: run_processing（重跑一轮）
  else 重试耗尽
    G->>N: handle_error → "ERROR: <原因>"
  end
  A-->>C: 完整 state（含 output / error / tool_results / validation）
```

关键点：

- **工具失败不抛异常**。`RuntimeTool.run` 把任何异常收成 `ToolOutput(ok=false)`，
  一轮不会因为某个数据源挂掉而中断。
- **全失败不算通过**。`validation_node` 额外判一条：本轮所有工具都 `ok=false`
  时强制 `is_valid=false`，避免「字段抽全了但一个事实都没拿到」被当成成功。
- **重试是整段重跑**。`run_processing` 每次 `retry_count + 1`，
  `MAX_VALIDATION_RETRIES` 默认 2，所以最多 3 次取数。
- **线程只是归属**。`thread_id` 决定 checkpointer 里这份状态落在哪个会话，
  不参与业务判断；不传就用 `run-<毫秒>`。

## 5. 部署拓扑

站群全景（site-agent 与其它四层系统的关系）：

```mermaid
flowchart LR
  visitor(["访客 / 浏览器"]) -->|"HTTPS"| proxy["tool-proxy（通用网关）<br/>热点采集 /_ev.js 埋点 · Google 轻登录 /_auth<br/>代理转发 · 共享资源池 · 301 轮询生成<br/>robots / sitemap 生成"]

  proxy -->|"埋点 / 登录写入"| d1[("D1 · web-clicks-analytics<br/>events · auth_users")]
  agent["site-agent"] -->|"业务读写"| radar[("D1 · radar-db<br/>radar_* · agent_*")]
  proxy -->|"service binding 转发"| sub["cloudflare Worker 子域函数<br/>总站互链流量计数 · 各站点互 rel 链<br/>新增站点接入（DOMAIN_MAP）"]
  sub -->|"页面产物"| gh[("github<br/>32 个子站仓库")]

  console["site-console（运营工作台）<br/>站点数据 tabs（只读 D1）<br/>AI 手动分析额度 5/天 · 工作台 + CSV"]
  console -->|"站点埋点 / 登录"| d1
  console -->|"热词 / Agent 页面"| radar
  console <-->|"读写"| kv[("KV<br/>QuotaKV · RadarKV")]

  src["Google Trends 热词<br/>Suggest / DDG SERP 探子池"] --> radar["google-trend-radar（抓取器）<br/>抓取 · 打分 · 候选 · 编辑器<br/>SERP 竞争度 · 30 天趋势曲线"]
  radar -->|"抓取结果落盘"| kv
  radar -->|"候选入库"| d1

  agent["site-agent（LangGraph）<br/>单轮多步编排<br/>sense → decide → execute → verify"]
  agent -->|"读 /api/candidates"| radar
  agent -->|"读台账 · 写任务/状态"| d1
  agent -->|"调 CF API"| cf["cloudflare<br/>CF API · Workers 部署"]
  agent -->|"改代码 → push"| gh
  ext["GSC · Reddit · Dev.to"] -->|"sense 数据源"| agent
  agent -->|"通知 / 容错邮件"| mail["Resend（如配邮件）"]
  agent -->|"decide"| llm["OpenAI 兼容 LLM"]
```

`render.yaml` 是完整定义：`plan: free`（实例文件系统临时，重启即丢，故 checkpointer
用 memory 后端，单轮流水线无跨轮状态、重启无损失），`buildCommand: pip install -e .`，
`startCommand: python -m src.app.main`（直接进 serve），健康检查 `/health`。要持久化再换
starter + 1GB 磁盘挂 `/data` 并设 `MEMORY_BACKEND=sqlite` +
`DATABASE_URL=sqlite:////data/agent.sqlite`。

触发方式：进程只起 uvicorn（见 `main.py:serve`），两条业务线各是一个 HTTP 入口——
`POST /run`（用户线主图，console「Agent入口」页透传或手动 POST）和
`POST /hotwords`（热词逐词循环图，console 页面按需触发，跑完即返回）。
**进程内没有后台线程、没有定时循环**，因此也没有后台周期配置。
console 的 `*/10 1-15 * * *`（UTC）cron 只做心跳保活与额度预警，不触发 agent 任务。

为什么不用 Workers：需要持久化图状态与本地 git 仓库副本，Workers 两者都给不了；
Workers AI 是账户级额度，出图站已经占了大部分。

## 6. 与站群其它系统的边界

| 系统 | 归属 | 与本项目的关系 |
|---|---|---|
| `tool-proxy` | 入口层 | 它往 D1 `events` 写埋点，本站**只读**；不改它的路由与注入逻辑 |
| `radar` | 数据层 | 本站读 `/api/candidates`（Basic Auth），不做采集、不做判死 |
| `site-console` | 界面层 | 共享 D1 / KV，但页面与统计都在那边；本站不提供 UI |
| 32 个子站仓库 | 内容 | 本站只往 `<asset_dir>/` 写页面文件并 push，不改样式与既有页面 |
| GSC / Dev.to / Resend | 外部 | 按需读写，凭据缺失即降级 |

一句话：**只在边缘新增，不改存量**。

## 7. 扩展点

| 想加什么 | 改哪里 | 副作用 |
|---|---|---|
| 一个只读能力 | 对应域 `*_tools.py` 加 `XxxOps` 方法 + 工具类；`registry.py` 的 `TOOL_CLASSES` 加一行 | 需要出现在默认编排里就再改 `INTENT_TOOLS` |
| 一个新业务域 | 新建 `xxx_tools.py`（Ops + 工具类），在 `registry.py` 的 `RuntimeService` 基类列表里加一项 | `TOOL_CLASSES` 同步登记 |
| 一个新站 | 只改 `config/sites.json` | 前提：仓库是资产目录布局、能套 `templates/site-page.html`、有 Contents 写权限 |
| 一个新意图 | `config.INTENTS` + `INTENT_TOOLS` + 需要时加 prompt 版本 | 意图是枚举，非法值会被回退成 `general` |
| 换一段 prompt | 到 `/rules/prompts` 新增版本 + 切默认，请求里可传 `prompt_versions` 覆盖 | 真源在 D1，不发版；版本缺失回退该 task 默认版本 |
| 新节点 | `graph/constants.Names` + `nodes/` + 对应 `graph/*_graph.py` 一条边 | 节点名必须带动词前缀，不能与 state 字段同名 |

## 8. 关键决策

| 决策 | 理由 |
|---|---|
| 编排跑在 Render（长驻进程） | 需要持久化图状态与本地 git 仓库副本，Workers 两者都给不了 |
| 用 LangGraph，但只做单轮 | 一张有向图 + 一条条件边就够；调度与重试都在外部，进程不需要跨轮状态 |
| checkpointer 用 SQLite（memory 仅本地） | 单进程、单写入者，SQLite 够用；D1 留给业务台账 |
| 写动作靠 `tools` 显式声明 | 闸门放在请求体而不是代码分支，进程不用保存「等谁批」的状态 |
| SQL 集中在 `adapters/cloudflare/sql.py` | 表名与列名只来自白名单契约，值一律占位符，热路径不拼字符串 |
| 工具实现用构造注入 | 装配在一个文件里看得见，测试一次性替换 25 个工具 |
| 两图并列不嵌套 | 用户线 / 热词线各自一张 StateGraph、各自一个 HTTP 入口，不把编排塞进工具层 |
| trace 靠切面不靠手写 | `observability.observed` 在函数定义处声明 span，父子由 contextvar 继承 |

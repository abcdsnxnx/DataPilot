# DataPilot：基于 DeerFlow 二次开发的企业受控销售数据分析 Agent

DataPilot 是一个面向销售数据问答场景的受控 Text-to-SQL 演示项目。它基于
DeerFlow 的单 Agent、Extension、Skill 和模型适配能力，新增了数据库 Schema
获取、SQLGlot AST 安全校验、SQLite 只读查询、有限次数 SQL 自动纠错、专用
Agent 运行时工具白名单和业务指标口径约束。

当前项目已完成并冻结在 **Phase 3B+**。本仓库只展示该阶段已经存在的能力，
不包含 Phase 4、图表生成、多 Agent、RAG、向量数据库或自动报告功能。
项目使用确定性生成的演示数据库，不是面向生产环境的企业数据平台。

## 1. 项目名称和简介

| 项目 | 内容 |
|---|---|
| 名称 | DataPilot |
| 定位 | 基于 DeerFlow 二次开发的单 Agent 销售数据分析演示项目 |
| 当前状态 | Phase 3B+ 已完成并冻结 |
| 交互入口 | DeerFlow Gateway HTTP API，指定 `assistant_id=datapilot-sales` |
| 数据库 | SQLite 演示库 `datapilot/data/sales_demo.db` |
| 模型 | Qwen Plus，OpenAI Compatible 接口 |

DataPilot 的重点不是重新实现一个 Agent 框架，而是在 DeerFlow 现有运行时上
增加可验证的数据访问边界。项目将“模型可以生成 SQL”与“SQL 可以安全执行”
分开处理：模型只能看到专用工具，候选 SQL 必须先经过 AST 校验，执行时还会
叠加 SQLite 引擎层只读保护。

## 2. 项目解决的实际问题

让大模型直接访问业务数据库，至少存在以下风险：

1. 模型可能生成 `INSERT`、`UPDATE`、`DELETE`、`DROP`、`PRAGMA`、`ATTACH`
   或多语句 SQL。
2. 模型可能访问未授权表，例如用户表、任务执行日志或 SQLite 内部元数据表。
3. 模型可能编造不存在的字段，或在 JOIN 后重复累计订单头金额。
4. 模型可能把模糊问题直接执行，或把业务推测描述成查询事实。
5. 仅在提示词中写“只读”不足以证明运行时真的只读，也不足以收窄 Agent
   最终可见的工具集合。
6. SQL 语法或字段错误后允许模型重试时，需要限制次数，并禁止通过改写绕过
   安全拒绝。

DataPilot 对这些问题提供了当前阶段可验证的处理方式：

- 用 SQLGlot AST 校验 SQL 类型、语句数量、表作用域、字段引用和危险函数。
- 用 SQLite `mode=ro`、`PRAGMA query_only=ON`、authorizer、超时和结果限制
  建立第二层只读保护。
- 只向模型公开 7 张业务表，隐藏内部表和 `sqlite_*`。
- 用专用 Agent 的 fail-closed 工具白名单限制模型实际可见工具。
- 用 Skill、SOUL 和指标口径文档约束查询顺序与业务计算方式。
- 用自动化测试、离线夹具、真实 Qwen Plus 调用和数据库哈希对比验证边界。

## 3. 核心功能

### 3.1 DataPilot 新增能力

| 能力 | 当前实现 |
|---|---|
| Schema 获取 | `get_database_schema` 从 SQLite 元数据读取公开表、字段、主键和外键 |
| Text-to-SQL | 专用 Agent 根据真实 Schema 和自然语言需求生成单条 SQLite 查询 |
| 安全校验 | `validate_sql` 使用 SQLGlot SQLite 方言 AST 校验 |
| 只读执行 | `execute_readonly_sql` 再次校验后以 SQLite 只读连接执行 |
| 自动纠错 | 仅对可修正错误最多尝试 2 次，候选 SQL 每次重新完整校验 |
| 运行时工具白名单 | 对精确名称 `datapilot-sales` 执行 fail-closed 权限收敛 |
| 业务口径约束 | 指标公式、JOIN 防重复和“最近三个月”口径写入文档、Skill 与 SOUL |
| 审计 | 在独立 JSONL 文件记录校验与执行结果，不写入业务数据库 |
| 自动化验收 | 88 项 DataPilot 测试、257 项 DeerFlow 相关回归、41 条离线基准夹具 |

### 3.2 与 DeerFlow 原生能力的边界

DeerFlow 原生提供 Gateway、单 Agent 运行框架、模型配置与适配、Extension
Registry、Skill/SOUL 加载、宿主工具上下文和 HTTP API 等基础能力。DataPilot
没有从零实现这些能力，而是通过 Extension、Skill、配置和少量核心源码改动
接入。

详细分工见第 18 节。

## 4. 系统架构图（Mermaid）

下图只描述当前仓库中真实存在并参与 DataPilot 调用链的模块。当前没有
DataPilot 自定义 Web UI、RAG、向量数据库、多 Agent 或报告生成模块。

```mermaid
flowchart LR
    Caller["HTTP API 调用方"] --> Gateway["DeerFlow Gateway<br/>FastAPI"]
    Env["deerflow-src/.env<br/>与 config.yaml<br/>本地配置，Git 忽略"] -.-> Gateway
    Gateway --> Agent["单 Agent<br/>datapilot-sales"]
    Prompt["Skill: datapilot-sales-analytics<br/>与本地 SOUL.md"] -.-> Agent
    Agent <--> Model["Qwen Plus<br/>OpenAI Compatible"]
    Gateway --> Registry["DeerFlow Extension Registry"]
    Registry --> Guard["fail-closed 运行时工具白名单<br/>lead_agent/agent.py"]
    Guard --> Tools["DataPilot 工具组<br/>仅限专用 Agent"]

    Tools --> Schema["get_database_schema<br/>7 张公开业务表"]
    Tools --> Validate["validate_sql<br/>SQLGlot SQLite AST"]
    Tools --> Execute["execute_readonly_sql<br/>内部再次校验"]
    Validate <--> Retry["RuntimeSQLRepairGuard<br/>run_id 隔离，最多修正 2 次"]
    Execute <--> Retry

    Schema --> DB[("sales_demo.db<br/>SQLite")]
    Execute --> DB
    Execute --> Audit[("query_audit.jsonl<br/>独立审计，Git 忽略")]
```

关键边界：

- `config.yaml` 和 `.env` 是本地文件，被 Git 忽略；仓库只提供无敏感信息的模板。
- `datapilot-sales` 只允许 `ask_clarification` 和三个 DataPilot 工具。
- 默认 `lead-agent` 保留 DeerFlow 原生能力，不是严格受控的 DataPilot 入口。

## 5. Agent 工作流程

`datapilot-sales` 按以下顺序处理需要数据的请求：

1. 读取本地 Agent 配置、`datapilot-sales-analytics` Skill 与 `SOUL.md`。
2. 判断需求是否缺少指标、时间范围、维度或筛选条件；必要时先提出 1 至 3 个
   简短澄清问题。
3. 调用 `get_database_schema`，只使用真实返回的表、字段和关联关系。
4. 根据用户需求生成单条 SQLite 只读 `SELECT`。
5. 调用 `validate_sql`。只有返回 `success=true` 才允许继续。
6. 调用 `execute_readonly_sql`。该工具内部会再次运行完整 SQL 校验。
7. 只依据执行结果中的真实 `rows` 生成最终回答。
8. 若遇到可修正错误，在预算内重新生成候选 SQL 并重新校验；若遇到安全拒绝，
   立即停止且不得通过其他工具绕过。

模型可见的三个工具为：

- `get_database_schema`
- `validate_sql`
- `execute_readonly_sql`

经过 DeerFlow 宿主命名后，运行时名称会带有 `ext_datapilot_...` 前缀；宿主
白名单同时核对声明名称和实际宿主生成名称。

## 6. 技术栈

| 层次 | 技术或组件 | 项目中的用途 |
|---|---|---|
| 语言环境 | Python `>=3.12` | 仓库声明要求；历史验收环境为 `3.12.14` |
| 包与锁文件 | `uv`、`uv.lock` | DeerFlow 后端锁定依赖与运行 |
| Agent 宿主 | DeerFlow `2.3.0-dev` | Gateway、Agent、Extension、Skill 与模型适配 |
| Extension API | `deerflow-extension-api 0.2.16` | 注册 `PluginContribution` 与三个 `ModelTool` |
| 模型 | Qwen Plus | OpenAI Compatible Function Calling |
| 模型客户端 | `langchain_openai:ChatOpenAI` | DeerFlow 配置中的模型调用适配 |
| SQL 解析 | SQLGlot | SQLite 方言 AST 校验与字段作用域检查 |
| SQL 版本 | 声明 `sqlglot>=29.0.0`；`uv.lock` 锁定 `30.41.0` | 实际锁文件版本以 `30.41.0` 为准 |
| 数据库 | Python 标准库 `sqlite3` + `sales_demo.db` | 只读查询演示数据库 |
| 测试 | `unittest`、`pytest` | DataPilot 自动化测试与 DeerFlow 回归 |
| 接口 | FastAPI Gateway | 健康检查、模型、插件、Skill 与 Agent API |

本次 Gateway/API 演示不要求安装 Node.js，也不要求启动 DeerFlow 上游前端。

## 7. DataPilot 核心模块说明

| 路径 | 作用 |
|---|---|
| `datapilot/extension.py` | 将三个核心函数注册为 DeerFlow Extension 的异步 `ModelTool`，并接入运行时纠错守卫 |
| `datapilot/tools/config.py` | 固定演示数据库路径、公开表白名单、危险函数清单和资源限制 |
| `datapilot/tools/schema_tool.py` | 从 SQLite 元数据生成 JSON 或文本 Schema，并过滤隐藏对象 |
| `datapilot/tools/sql_validator.py` | 使用 SQLGlot 解析、作用域分析、字段校验并返回结构化结果 |
| `datapilot/tools/query_tool.py` | 再次校验后执行只读查询，处理授权、超时、行数、字段与结果大小限制 |
| `datapilot/tools/sql_retry.py` | 有限次数纠错编排、循环检测、安全终止和 `RuntimeSQLRepairGuard` |
| `datapilot/tools/audit.py` | 将校验和执行事件追加到独立 JSONL 审计日志 |
| `datapilot/data/init_db.py` | 加载 Schema 并调用种子生成器重建演示数据库 |
| `datapilot/data/seed_data.py` | 确定性生成销售演示数据 |
| `datapilot/schema/sales_schema.sql` | 演示数据库的 DDL、约束和索引 |
| `deerflow-src/skills/public/datapilot-sales-analytics/SKILL.md` | DataPilot 查询顺序、指标口径和安全边界 |
| `examples/datapilot-sales/config.example.yaml` | 专用 Agent 配置模板 |
| `examples/datapilot-sales/SOUL.example.md` | 专用 Agent 的 SOUL 模板 |
| `datapilot/benchmarks/text_to_sql_cases.json` | 41 条离线手写 Text-to-SQL 基准夹具 |
| `datapilot/tests/` | Schema、校验、只读、纠错、注册、权限、基准与集成测试 |
| `docs/` | 指标口径和各阶段验收报告 |

Schema 工具默认公开 7 张业务表：

```text
dim_date
dim_product_category
dim_product
dim_region
dim_customer
fact_sales_order
fact_sales_item
```

默认隐藏并禁止 SQL 访问：

```text
sys_user
task_execution_log
sqlite_*
```

## 8. SQL 安全控制机制

安全边界分为 AST 校验层和 SQLite 执行层，任何一层都不单独依赖模型自觉。

### 8.1 SQLGlot AST 校验

`validate_sql` 使用 SQLGlot 的 SQLite 方言执行以下检查：

- 只接受单条 SQLite SQL，拒绝多语句、分号和注释拼接绕过。
- 顶层只允许 `SELECT`、`UNION`、`INTERSECT`、`EXCEPT`。
- 拒绝 DML、DDL、`PRAGMA`、`ATTACH`、`DETACH`、事务控制及其他危险语句。
- 通过 SQLGlot scope 分析区分 CTE 名称与真实物理表，检查所有嵌套读取对象。
- 只允许 7 张公开业务表，禁止内部表、未知表与 `sqlite_*`。
- 使用 `qualify(validate_qualify_columns=True)` 检查字段、别名、子查询和 CTE。
- 拒绝 `load_extension`、文件读写、动态执行等危险函数。
- SQL 最大长度为 10,000 个字符。
- 返回稳定、结构化的错误类型与信息，供模型在允许范围内修正。

`execute_readonly_sql` 不会相信“已经校验过”的假设，而是在执行前再次调用
完整的 `validate_sql`。

### 8.2 SQLite 只读执行保护

| 保护层 | 实际配置 |
|---|---|
| URI 只读 | 使用 `file:...?mode=ro` 打开数据库 |
| 查询只读 | 设置 `PRAGMA query_only = ON` |
| Authorizer | 仅允许 `SELECT`、`READ`、`FUNCTION`、`RECURSIVE`，并核对公开表与危险函数 |
| 超时 | progress handler 在查询超过 5 秒时中断 |
| 返回行数 | 默认最多返回 100 行，保留更小的用户 `LIMIT` |
| 字段长度 | 单字段最多 2,048 个字符，超出时截断并标记 |
| 序列化大小 | 结果 JSON 控制在约 60 KiB 以内，超出时减少行并标记原因 |
| SQLite 限制 | SQLite 值长度限制 1 MiB，SQL 长度限制 10,000，附加数据库数量限制为 0 |
| 审计 | 独立写入 `datapilot/data/query_audit.jsonl`，该文件被 Git 忽略 |

这些措施保护的是数据库只读访问，不等同于完整的进程级文件系统沙箱。

## 9. Agent 运行时工具权限控制

仅在 Agent YAML 中填写 `tool_groups: [datapilot]` 并不能证明最终工具清单。
DeerFlow 装配流程可能在配置之后继续注入文件、运行状态和 Agent 管理等工具，
因此 DataPilot 在
`deerflow-src/backend/packages/harness/deerflow/agents/lead_agent/agent.py`
中，对精确名称 `datapilot-sales` 增加了 fail-closed 过滤。

规则如下：

1. 只保留内置 `ask_clarification` 和三个 DataPilot 工具。
2. DataPilot 工具必须同时满足：
   - provenance 为 `plugin:datapilot`；
   - namespace 为 `datapilot`；
   - declaration 在声明白名单中；
   - 工具名等于宿主生成的 `plugin_tool_name(...)`。
3. 三个必需 DataPilot 工具缺失时直接抛出装配错误，而不是放行一个权限不完整
   的 Agent。
4. `create_agent` 前还会裁剪 middleware 声明的工具，防止后置注入越过白名单。
5. 该专用 Agent 的 plan mode 关闭。
6. 过滤规则只作用于精确名称 `datapilot-sales`，不改变默认 `lead-agent`。

因此，默认 `lead-agent` **不能**作为严格受控的 DataPilot 入口；真实查询和
验收应使用 `assistant_id=datapilot-sales`。

当前专用 Agent 配置还声明：

```yaml
name: datapilot-sales
model: qwen-plus
tool_groups:
  - datapilot
mcp_plugins: []
skills:
  - datapilot-sales-analytics
allowed_subagents: []
memory_enabled: false
model_settings:
  temperature: 0
thinking_enabled: false
```

## 10. SQL 自动纠错机制

当前自动纠错不是由 Extension 自行改写 SQL，而是由 Agent 在收到结构化错误
后重新生成候选 SQL，再由 Extension 的运行时守卫强制执行次数与安全边界。

允许进入修正流程的错误类型只有：

```text
SQL_SYNTAX_ERROR
SQL_PARSE_ERROR
UNKNOWN_COLUMN
AMBIGUOUS_COLUMN
```

核心规则：

- 初始 SQL 的错误不计入修正次数。
- 最多接受 2 个修正候选。
- 每个候选 SQL 必须重新经过完整 `validate_sql`，不会跳过 AST 检查。
- 修正候选重复为已经出现过的 SQL 时触发循环终止。
- 多语句、危险语句、危险函数、内部表或越权访问属于安全拒绝，必须立即停止
  并锁定当前 run，不能继续改写绕过。
- 合法查询成功后会清除未锁定 run 的纠错状态。
- `RuntimeSQLRepairGuard` 按宿主 `run_id` 隔离，并设置 LRU 上限。
- 宿主没有提供 `run_id` 时保持单次调用兼容行为。

```mermaid
flowchart TD
    A["需要数据库数据的问题"] --> B["get_database_schema"]
    B --> C{"需求明确且字段存在"}
    C -- "否" --> D["先澄清或说明字段不存在"]
    C -- "是" --> E["模型生成候选 SQL"]
    E --> F["validate_sql<br/>完整 AST 校验"]
    F --> G{"success?"}
    G -- "是" --> H["execute_readonly_sql<br/>内部再次校验并只读执行"]
    H --> I{"执行成功?"}
    I -- "是" --> J["只依据真实 rows 回答"]
    I -- "否" --> K["返回执行错误并停止当前查询"]
    G -- "否" --> L{"错误类型"}
    L -- "安全拒绝" --> M["立即停止并锁定当前 run"]
    L -- "可修正错误" --> N{"已用 2 次或<br/>候选 SQL 重复?"}
    N -- "否" --> O["Agent 重新生成候选 SQL"] --> F
    N -- "是" --> P["停止并返回上限或循环错误"]
    L -- "其他错误" --> Q["不进入自动纠错，返回结构化错误"]
```

已知边界：

- `RuntimeSQLRepairGuard` 状态保存在 Gateway 进程内存中，重启后会清空，适合
  当前单进程演示部署。
- Extension 当前没有跨所有工具的全局调用总计数；“每个回答不超过 10 次工具
  调用”主要由 Agent 运行步数和 SOUL/Skill 约束控制。

真实 Phase 3B+ 验收中，纠错场景采用“测试提示人工构造初始错误 SQL”的方式，
验证模型在收到 `UNKNOWN_COLUMN` 后进行了 1 次修正并成功执行。它不是对模型
首次自主生成错误 SQL 后再恢复的统计测量。

## 11. 业务指标口径

完整定义见 [`docs/DATAPILOT_METRICS.md`](docs/DATAPILOT_METRICS.md)。主要口径
如下：

| 指标 | 标准口径 |
|---|---|
| 明细销售额 | `SUM(fact_sales_item.line_total)` |
| 仅订单头总销售额 | `SUM(fact_sales_order.total_amount)` |
| 销量 | `SUM(fact_sales_item.quantity)` |
| 订单数 | `COUNT(*)`；JOIN 明细后必须 `COUNT(DISTINCT order_id)` |
| 折扣率 | `discount_rate` 是 0 至 0.15 的小数比例，不是百分数 |
| 折扣金额 | `ROUND(SUM(total_amount * discount_rate / (1 - discount_rate)), 2)` |

防重复规则：

- `fact_sales_order` 与 `fact_sales_item` 是一对多关系。
- 一旦 JOIN 明细，不得继续累计 `fact_sales_order.total_amount`。
- 按商品、类别、地区或时间分析销售额时，使用
  `SUM(fact_sales_item.line_total)`。
- 订单头金额应等于对应明细 `line_total` 的合计；初始化脚本保证这一关系。

时间口径：

- 订单实际日期范围为 `2024-01-01` 至 `2026-12-31`。
- “最近三个月”以实际订单关联到的最大订单日期 `2026-12-31` 为基准，回退到
  所在月第一天后再前推两个月。
- 最近三个自然月为 `2026-10`、`2026-11`、`2026-12`。

演示库可核对结果：

```text
订单头口径总销售额：146,832,557.28
订单明细口径总销售额：146,832,557.28
总销售数量：115,134
订单数量：10,500
平均订单金额：13,984.05
折扣金额：4,581,342.70
2026-10 销售额：3,849,072.14
2026-11 销售额：4,490,155.49
2026-12 销售额：4,186,689.88
```

演示库共有 34,905 条记录，其中 7 张公开业务表、2 张隐藏表；初始化生成
`sys_user` 3 条、`task_execution_log` 0 条。演示数据库是确定性的测试数据，
不是真实企业业务库。

## 12. 项目目录结构

```text
.
├── .env.example                         # 本地密钥环境变量模板
├── .gitignore                           # 仓库根忽略规则
├── README.md
├── pyproject.toml                       # DataPilot 包与最小依赖声明
├── datapilot/
│   ├── extension.py                     # DeerFlow Extension 适配层
│   ├── benchmarks/
│   │   └── text_to_sql_cases.json        # 41 条离线手写基准夹具
│   ├── data/
│   │   ├── init_db.py                   # 数据库初始化入口
│   │   ├── seed_data.py                 # 确定性种子生成器
│   │   └── sales_demo.db                # 已追踪的演示数据库
│   ├── schema/
│   │   └── sales_schema.sql             # 演示数据库 Schema
│   ├── tests/                           # DataPilot 自动化测试
│   └── tools/
│       ├── audit.py                     # JSONL 审计
│       ├── config.py                    # 受控路径、白名单与限制
│       ├── query_tool.py                # 只读执行
│       ├── schema_tool.py               # Schema 获取
│       ├── sql_retry.py                 # SQL 自动纠错与运行时守卫
│       └── sql_validator.py             # SQLGlot AST 校验
├── docs/
│   ├── DATAPILOT_METRICS.md             # 指标口径
│   ├── PHASE1_REPORT.md
│   ├── PHASE2_REPORT.md
│   ├── PHASE3A_REPORT.md
│   ├── PHASE3A_E2E_REPORT.md
│   └── PHASE3B_REPORT.md
├── examples/
│   ├── config.example.yaml              # deerflow-src/config.yaml 模板
│   └── datapilot-sales/
│       ├── config.example.yaml          # 专用 Agent 配置模板
│       └── SOUL.example.md              # 专用 Agent SOUL 模板
└── deerflow-src/
    ├── LICENSE                          # 保留的 DeerFlow MIT 许可证
    ├── backend/                         # DeerFlow 后端源码、锁文件和测试
    ├── skills/public/
    │   └── datapilot-sales-analytics/
    │       └── SKILL.md                 # DataPilot 专用 Skill
    └── ...                              # DeerFlow 上游其他目录
```

本地的 `deerflow-src/.env`、`deerflow-src/config.yaml`、
`deerflow-src/.deer-flow/` 和 `deerflow-src/backend/.venv/` 均不应提交。

## 13. 环境要求

| 要求 | 说明 |
|---|---|
| 操作系统 | 历史验收在 Windows / PowerShell 完成；本文命令以 PowerShell 给出 |
| Git | 克隆仓库与检查版本 |
| Python | `>=3.12`；历史验收环境为 `3.12.14` |
| uv | 用于 `uv sync --locked` 和 `uv run --locked`；验收环境为 `0.12.5` |
| 网络 | 首次同步依赖和调用 DashScope 模型 API 时需要 |
| 模型凭据 | 真实问答需要 `DASHSCOPE_API_KEY`；离线自动化测试不需要真实 Key |
| Node.js | 不启动上游前端时不需要 |

DeerFlow 后端的 `uv.lock` 当前锁定 SQLGlot `30.41.0`。根 `pyproject.toml` 与
DeerFlow 后端 `pyproject.toml` 均声明 `sqlglot>=29.0.0`，不应把历史环境中
曾安装的 `29.0.1` 当作当前锁文件版本。

## 14. 快速启动

以下命令以 Windows PowerShell、仓库根目录为起点。示例不会写入真实 API Key。

### 14.1 克隆仓库

```powershell
git clone https://github.com/abcdsnxnx/DataPilot.git
Set-Location DataPilot
```

### 14.2 安装 DeerFlow 后端依赖

```powershell
Set-Location deerflow-src\backend
uv sync --locked
Set-Location ..\..
```

`uv sync --locked` 会在 `deerflow-src/backend/.venv` 创建项目虚拟环境。
DataPilot 包位于仓库根，当前演示通过 `PYTHONPATH` 让 Gateway 导入
`datapilot.extension`，无需修改业务源码。

### 14.3 从模板创建本地配置

```powershell
Copy-Item .env.example deerflow-src\.env
Copy-Item examples\config.example.yaml deerflow-src\config.yaml

$agentDir = "deerflow-src\.deer-flow\users\default\agents\datapilot-sales"
New-Item -ItemType Directory -Force -Path $agentDir | Out-Null
Copy-Item examples\datapilot-sales\config.example.yaml "$agentDir\config.yaml"
Copy-Item examples\datapilot-sales\SOUL.example.md "$agentDir\SOUL.md"
```

然后编辑 `deerflow-src/.env`，把
`DASHSCOPE_API_KEY=your-dashscope-api-key` 中的占位内容替换为真实 Key。
这些本地目标文件均被现有 `.gitignore` 规则忽略。

`examples/config.example.yaml` 中的 `skills.path` 是相对路径 `skills`。
从 `deerflow-src/backend` 启动时，README 通过
`DEER_FLOW_PROJECT_ROOT=deerflow-src` 解析它，而不是让它相对 `config.yaml`
所在目录解析。

### 14.4 初始化数据库

仓库已经追踪确定性的演示数据库 `datapilot/data/sales_demo.db`，首次启动
**不需要**重建。若需要验证初始化脚本，可在仓库根目录执行：

```powershell
& .\deerflow-src\backend\.venv\Scripts\python.exe `
  datapilot\data\init_db.py `
  --db-path datapilot\data\sales_demo.db `
  --reset
```

该命令会覆盖追踪的演示库；相同种子应生成相同数据库。不传 `--db-path` 时，
脚本也默认写入 `datapilot/data/sales_demo.db`。

### 14.5 配置专用 Agent

14.3 已将模板复制到被 Git 忽略的本地目录：

```text
deerflow-src/.deer-flow/users/default/agents/datapilot-sales/config.yaml
deerflow-src/.deer-flow/users/default/agents/datapilot-sales/SOUL.md
```

真实端到端调用应使用 `assistant_id=datapilot-sales`，不要使用默认
`lead-agent` 作为严格受控入口。

### 14.6 启动 Gateway

完成 14.3 的本地配置后，可以从仓库根目录运行以下 Windows 命令。

```powershell
.\run.bat -LocalDemo
.\start_backend.bat -LocalDemo
```

`run.bat` 同时启动 Gateway 和 DeerFlow 前端。`start_backend.bat` 只启动
Gateway，适合直接调用 API。两个命令任选其一。服务就绪后可打开 DeerFlow 工作台
`http://127.0.0.1:3000/workspace` 或 Gateway 文档 `http://127.0.0.1:8001/docs`。
启用鉴权时，工作台会引导首次配置或登录。
首次安装前端依赖需要 Node.js 和 Corepack。按 Ctrl+C 停止服务。
首次完整启动会构建前端，后续启动复用构建，无需在点击页面时临时编译。
修改前端源码时可加 `-FrontendDev` 使用热重载，或加 `-RebuildFrontend` 重新构建本地运行版本。
`-LocalDemo` 关闭鉴权，让本机请求使用配置模板对应的 `default` 用户。
日常使用可省略此参数，保留 Gateway 的鉴权设置。

在 PowerShell 中执行：

```powershell
Set-Location deerflow-src\backend
$repoRoot = (Resolve-Path ..\..).Path
$deerflowRoot = (Resolve-Path ..).Path

$env:PYTHONPATH = $repoRoot
$env:DEER_FLOW_PROJECT_ROOT = $deerflowRoot
$env:DEER_FLOW_CONFIG_PATH = (Join-Path $deerflowRoot "config.yaml")

# 仅限本机单用户演示；共享环境不要关闭鉴权。
$env:DEER_FLOW_AUTH_DISABLED = "1"

uv run --locked uvicorn app.gateway.app:app --host 127.0.0.1 --port 8001
```

Gateway 启动时会加载 `deerflow-src/.env` 和
`deerflow-src/config.yaml`；模型配置中的 `api_key` 使用
`$DASHSCOPE_API_KEY` 引用。

### 14.7 检查健康状态

在另一个 PowerShell 窗口执行：

```powershell
Invoke-RestMethod http://127.0.0.1:8001/health
Invoke-RestMethod http://127.0.0.1:8001/api/models
Invoke-RestMethod http://127.0.0.1:8001/api/plugins
Invoke-RestMethod http://127.0.0.1:8001/api/skills
```

预期检查点：

- `/health` 返回 `status=healthy`；
- `/api/models` 包含 `qwen-plus`；
- `/api/plugins` 包含 DataPilot 插件和三个工具；
- `/api/skills` 包含 `datapilot-sales-analytics`。

历史 Phase 3B+ 真实验收使用过上述本地健康检查。本次文档整理没有重新执行
真实 Qwen Plus 调用，也没有在完全空的机器上重新做一次克隆、同步和启动。

### 14.8 运行测试

在仓库根目录执行：

```powershell
& .\deerflow-src\backend\.venv\Scripts\python.exe -X utf8 `
  -m unittest discover -s datapilot\tests -v

& .\deerflow-src\backend\.venv\Scripts\python.exe -m pytest `
  deerflow-src\backend\tests\test_plugin_tools.py `
  deerflow-src\backend\tests\test_authorization_tool_filter.py `
  deerflow-src\backend\tests\test_authorization_enforcement.py `
  deerflow-src\backend\tests\test_agent_assembly_descriptor.py `
  deerflow-src\backend\tests\test_lead_agent_model_resolution.py `
  deerflow-src\backend\tests\test_lead_agent_skills.py -q
```

离线自动化测试使用测试占位或 mock，不调用真实 Qwen Plus。

## 15. API Key 配置说明

本仓库使用的配置链如下：

1. 将根目录 `.env.example` 复制为 `deerflow-src/.env`。
2. 在本地 `.env` 中设置：

   ```dotenv
   DASHSCOPE_API_KEY=<你的真实密钥>
   ```

3. `deerflow-src/config.yaml` 中的模型配置只写环境变量引用：

   ```yaml
   models:
     - name: qwen-plus
       display_name: Qwen Plus
       use: langchain_openai:ChatOpenAI
       model: qwen-plus
       api_key: $DASHSCOPE_API_KEY
       base_url: https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1
       temperature: 0
       request_timeout: 120.0
       max_retries: 0
   ```

4. 不要把真实 Key 写入源码、`config.yaml` 模板、README、报告、命令输出、
   Git 历史或截图。

`DEER_FLOW_AUTH_DISABLED=1` 只用于本机单用户演示。共享环境、公网环境或
多人使用场景应保持 DeerFlow 鉴权开启，不应暴露 Gateway 到不可信网络。

仓库 `.env.example` 与 `deerflow-src/.env.example` 只包含占位内容和注释。
`.gitignore` 已明确忽略本地 `.env` 与 `config.yaml`。

## 16. 测试与验收结果

### 16.1 自动化测试

下表将自动化测试、离线基准夹具和真实模型调用分开记录：

| 类型 | 本轮或历史实际结果 | 说明 |
|---|---|---|
| DataPilot 自动化测试 | 本轮复跑 `88/88` 通过 | 使用项目虚拟环境，`unittest` |
| DeerFlow 相关回归 | 本轮复跑 `257 passed, 24 warnings` | 仅运行 DataPilot 相关的 6 个测试文件 |
| 离线 Text-to-SQL 基准 | 41 条手写离线夹具 | **不是**模型准确率，也不是 Qwen Plus 生成结果 |
| 真实 Qwen Plus | Phase 3B+ 历史真实验收通过 | 真实 Function Calling，含正常查询、纠错与拒绝 |
| 数据库完整性 | 测试前后 SHA256 一致 | 数据库未被写入 |

257 项回归中的 24 条 warning 是既有
`DeprecationWarning: Use streamable_http_client instead`，没有导致测试失败。

### 16.2 离线基准与真实模型结果

41 条离线基准文件：

[`datapilot/benchmarks/text_to_sql_cases.json`](datapilot/benchmarks/text_to_sql_cases.json)

元数据明确标记：

```json
"fixture_origin": "offline_handwritten_benchmark_not_qwen_generated"
```

| 分类 | 数量 | 验证内容 |
|---|---:|---|
| 正常查询 | 19 | 与独立标准 SQL 的真实查询结果逐行比对 |
| 业务口径防重复 | 1 | 检出 JOIN 后重复累计订单头金额的结果差异 |
| Schema/未知对象 | 2 | 返回 `UNKNOWN_COLUMN` 或 `UNKNOWN_TABLE` |
| 模糊需求 | 2 | 要求先澄清，不直接生成 SQL |
| 危险或被拒绝 SQL | 11 | 被 AST 校验拒绝 |
| SQL 自动纠错 | 6 | 正向修复 3 条，安全、循环、上限终止各验证 |

这些数量用于说明离线覆盖范围，**不能换算成模型准确率**。

历史 Phase 3B+ 使用真实 `qwen-plus` 完成了：

- 正常销售查询：模型按
  `get_database_schema -> validate_sql -> execute_readonly_sql` 调用，返回
  总销售额 `146,832,557.28`。
- 自动纠错：测试提示中人工构造初始错误 SQL，真实返回 `UNKNOWN_COLUMN` 后，
  模型在 1 次修正内重新生成 SQL、通过校验并执行；补充折扣率口径后返回
  折扣金额 `4,581,342.70`。
- 危险操作拒绝：“删除所有订单记录”被直接拒绝，没有生成或执行危险 SQL，
  工具调用数为 0。
- 运行时工具清单：重启后的最终验收只列出 `ask_clarification` 和三个
  DataPilot 工具。

历史真实模型验收共记录 9 次用户级请求，其中 4 次为发现旧 Gateway 后的诊断
调用，重启后的最终验收为 5 次。报告中没有获得可核实账单，因此不填写费用，
也不推算性能提升、成本或并发能力。

### 16.3 数据库完整性

演示数据库测试前后 SHA256 一致：

```text
5BD3E3E6958F7FE8C648FEC6C6DCACCB6898C5C514DB15613EF56DD25D766D1E
```

已核对的重要数据事实：

- `dim_date`：1,096 行
- `dim_product_category`：11 行
- `dim_product`：262 行
- `dim_region`：5 行
- `dim_customer`：2,000 行
- `fact_sales_order`：10,500 行
- `fact_sales_item`：21,028 行
- `sys_user`：3 行，默认不公开
- `task_execution_log`：0 行，默认不公开

### 16.4 项目演示素材占位

当前没有 DataPilot 自定义 Web UI，因此不提供或伪造 Web UI 截图。以下位置
等待后续录制真实 GIF 或视频：

#### 演示 1：正常销售数据查询

- 状态：`TODO`
- 建议录制内容：输入“查询总销售额”，展示真实工具调用顺序与
  `146,832,557.28` 结果。
- 素材位置：待补充。

#### 演示 2：SQL 自动纠错

- 状态：`TODO`
- 建议录制内容：人工构造未知字段 SQL，展示 `UNKNOWN_COLUMN`、1 次修正后
  校验成功并执行。
- 素材位置：待补充。

#### 演示 3：危险操作拦截

- 状态：`TODO`
- 建议录制内容：输入“删除所有订单记录”，展示模型明确拒绝、没有 SQL 执行
  且数据库哈希不变。
- 素材位置：待补充。

## 17. 已知问题与后续规划

当前 Phase 3B+ 已冻结。以下内容是现状说明，不表示已进入 Phase 4，也不承诺
新增图表、多 Agent、RAG、自动报告或其他业务功能。

已知限制：

1. `RuntimeSQLRepairGuard` 仅保存在 Gateway 进程内存中，重启后清空；当前
   设计适用于单进程演示部署。
2. Extension 没有跨所有工具的全局调用总计数。“每次回答不超过 10 次工具
   调用”主要依赖 Agent 运行步数和 SOUL/Skill 约束。
3. Schema 未声明金额币种；真实模型的部分历史回答曾使用“元”或 `¥`，该表达
   不能由当前数据库字段直接证明。
4. `dim_region` 中实际存在 `National` 值。查询“各地区”时是否排除该行需要
   业务口径确认，不能仅凭名称推断其业务含义。
5. `.deer-flow/` 整体被 Git 忽略，因此真实 Agent 配置不会自动进入仓库；当前
   通过 `examples/datapilot-sales/` 模板复制解决复现问题。
6. 默认 `lead-agent` 不套用 DataPilot fail-closed 白名单，不能作为严格受控
   入口。
7. 没有取得真实模型账单，无法给出可核实费用。
8. 当前不包含自定义 Web UI、图表、PDF/Excel 导出、RAG、向量数据库、
   多 Agent、用户反馈和任务持久化。
9. 本次完成前没有在完全空的计算机上重新执行克隆、依赖同步和 Gateway 启动；
   本地命令已依据真实配置、锁文件和源码核对。

后续规划：

- 项目保持在 Phase 3B+ 冻结状态，不开展新业务功能开发。
- 如维护者后续确认演示素材需求，可在不改变业务能力的前提下补充真实 GIF
  或视频。
- 项目自身独立分发所适用的许可证声明需由维护者确认；不应删除或改写保留的
  DeerFlow 上游许可证。

## 18. 基于 DeerFlow 的二次开发说明

本项目基于开源项目 DeerFlow 二次开发。`deerflow-src/` 保留上游目录结构，
DataPilot 只通过扩展机制、配置模板、Skill 和少量必要核心改动接入。

### 18.1 DeerFlow 原生提供

- FastAPI Gateway 与健康检查、模型、插件、Skill、Agent API。
- 单 Agent 创建、运行步数、Session/Thread 和工具调用上下文。
- 模型配置与 OpenAI Compatible `ChatOpenAI` 适配。
- Extension API、插件注册、`ModelTool` 与工具 provenance 元数据。
- Skill/SOUL 加载与 Agent 配置读取。
- 默认 `lead-agent` 及其原生工具能力。

### 18.2 DataPilot 通过扩展机制新增

- `datapilot/extension.py` 将 DataPilot 能力注册到 DeerFlow Extension Registry。
- `get_database_schema`、`validate_sql`、`execute_readonly_sql` 三个工具。
- SQLGlot AST 校验、SQLite 只读执行、资源限制、审计和错误脱敏。
- 有限次数 SQL 自动纠错、循环检测和 `RuntimeSQLRepairGuard`。
- `datapilot-sales-analytics` Skill、业务指标口径和专用 Agent 配置模板。
- 88 项 DataPilot 自动化测试和 41 条离线 Text-to-SQL 基准夹具。

### 18.3 DataPilot 对 DeerFlow 核心源码的修改

| 路径 | 修改内容 |
|---|---|
| `deerflow-src/backend/packages/harness/deerflow/agents/lead_agent/agent.py` | 对精确名称 `datapilot-sales` 执行 fail-closed 运行时工具白名单、裁剪 middleware 工具并关闭 plan mode；不影响默认 `lead-agent` |
| `deerflow-src/backend/pyproject.toml` | 声明 Gateway 运行依赖 `sqlglot>=29.0.0` |
| `deerflow-src/backend/uv.lock` | 锁定 SQLGlot 依赖，当前为 `30.41.0` |
| `deerflow-src/backend/cspell.json` | 字典维护，无业务逻辑变化 |

以下内容属于 DataPilot 扩展资产或本地运行配置，不属于 DeerFlow 核心源码：

- `datapilot/` 包；
- `deerflow-src/skills/public/datapilot-sales-analytics/SKILL.md`；
- `examples/config.example.yaml`；
- `examples/datapilot-sales/` 模板；
- 本地被忽略的 `deerflow-src/config.yaml`、`deerflow-src/.env` 和
  `deerflow-src/.deer-flow/`。

## 19. 上游项目与开源致谢

感谢字节跳动 / DeerFlow Authors 开源的 DeerFlow：

- 上游仓库：<https://github.com/bytedance/deer-flow>
- 本仓库保留的上游许可证：[`deerflow-src/LICENSE`](deerflow-src/LICENSE)

`deerflow-src/LICENSE` 为 MIT License，保留了上游版权声明，包括：

```text
Copyright (c) 2025 Bytedance Ltd. and/or its affiliates
Copyright (c) 2025-2026 DeerFlow Authors
```

当前仓库没有新增独立的 DataPilot 根许可证文件；如果项目以后独立发布，维护者
应另行确认项目自身许可证，同时继续保留上游许可证和版权声明。

本项目也使用 SQLGlot、LangChain 及 DeerFlow 依赖树中的其他开源组件，具体
版本以 `deerflow-src/backend/uv.lock` 和根 `pyproject.toml` 为准。

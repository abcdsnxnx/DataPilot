# DataPilot —— 基于 DeerFlow 的企业智能数据分析与决策支持 Agent

> 二次开发方案 v2.0（根据审查意见更新） | 2026-12-28

---

## 目录

1. [项目定位](#一项目定位)
2. [需求分析](#二需求分析)
3. [用户角色](#三用户角色)
4. [核心业务流程](#四核心业务流程)
5. [系统架构图](#五系统架构图)
6. [模块设计](#六模块设计)
7. [数据库设计](#七数据库设计)
8. [工具接口设计](#八工具接口设计)
9. [安全机制](#九安全机制)
10. [开发与测试计划](#十开发与测试计划)
11. [开发风险](#十一开发风险)
12. [推荐实施顺序](#十二推荐实施顺序)

---

## 一、项目定位

### 1.1 项目名称

**DataPilot** ——— 基于 DeerFlow 的企业智能数据分析与决策支持 Agent

### 1.2 一句话描述

通过自然语言驱动，将企业销售等业务数据的查询、分析、可视化、报告生成和用户反馈整合为完整的 AI Agent 闭环工作流。

### 1.3 项目基础

| 项目要素 | 说明 |
|---------|------|
| **框架基础** | DeerFlow 2.3.0-dev（基于 LangGraph 1.2.x） |
| **开源协议** | MIT（继承 DeerFlow 许可证） |
| **目标场景** | 企业销售数据分析（可扩展至财务、HR、电商运营） |
| **运行环境** | 本地开发 / Docker 部署 |
| **Python 版本** | Python 3.12+ |
| **二次开发原则** | 新增模块 + 新增 Skill + 配置文件驱动，不侵入 DeerFlow 核心源码 |

### 1.4 核心差异化价值

| 维度 | DeerFlow 原生能力 | DataPilot 增强 |
|------|------------------|---------------|
| 数据分析范围 | 已上传 Excel/CSV 文件的 DuckDB 分析 | **企业数据库实时查询 + 文件分析** |
| 自然语言转 SQL | ❌ 无内置 SQL 工具 | ✅ 新增 NL-to-SQL 生成能力 |
| 数据可视化 | chart-visualization skill（静态文件） | ✅ 数据驱动的动态图表（SQL → 图表） |
| 分析报告生成 | 通用对话输出 | ✅ 结构化业务报告模板 |
| 安全限制 | 沙箱命令白名单 | ✅ SQL 只读 + 注入防护 + 超时限制 |
| 反馈闭环 | 手动修改 prompt | ✅ 结构化评价 + 重新执行机制 |

---

## 二、需求分析

### 2.1 功能需求矩阵

| 编号 | 功能 | 来源 | 实现方式 |
|------|------|------|---------|
| F1 | 自然语言理解 & SQL 生成 | 新增 | Lead Agent Prompt Engineering |
| F2 | SQL 安全执行机制 | 新增 | 自定义 Tool + Sandbox |
| F3 | SQL 自动修正 | 新增 | Lead Agent 反思循环（利用现有 loop_detection middleware） |
| F4 | 复杂分析拆解 | 复用 | 复用 SubagentExecutor 委托子代理 |
| F5 | 同比/环比/排名分析 | 复用+扩展 | 复用 data-analysis skill 的 pandas+duckdb 计算能力 |
| F6 | 数据可视化 | 复用+扩展 | 复用 chart-visualization skill，扩展为 SQL 结果直连 |
| F7 | 自动生成分析报告 | 新增 | 新 report_generation skill |
| F8 | 用户反馈机制 | 复用 | 复用 deerflow feedback router API |

### 2.2 非功能需求

| 需求项 | 要求 |
|--------|------|
| **安全性** | SQL 仅允许只读操作；禁止危险 DDL/DML；多层校验 |
| **可靠性** | SQL 失败不超过 3 次自动重试 |
| **可维护性** | 新增代码含中文注释；遵循 DeerFlow 编码规范 |
| **可演示性** | 提供模拟 SQLite 数据，可在本地完整演示 |
| **性能** | 单次分析任务 < 30 秒；SQL 超时 <= 10 秒 |

---

## 三、用户角色

### 3.1 当前版本：统一单角色

本项目核心是 **AI Agent**，而非权限管理系统。**MVP 阶段只做统一角色，不做 RBAC**。

| 使用场景 | 描述 |
|---------|------|
| 业务分析师（主） | 通过自然语言提问获取洞察、查看图表和报告 |
| 管理层 | 查看自动生成的分析报告，关注结论和建议（复用同一套界面） |
| 系统管理员 | 配置数据库连接、模型设置、安全策略（后续版本做独立后台） |

### 3.2 后续版本增强方向

| 角色 | 增强内容 | 优先级 |
|------|---------|--------|
| 业务分析师 | 更精细的分析模板、个性化仪表盘 | P1 |
| 管理层 | 定时推送周报/月报、摘要视图 | P2 |
| 系统管理员 | 完整 RBAC、审计日志管理后台 | P3 |

**MVP 不实现：** 登录注册、JWT 认证、用户管理、菜单权限、管理后台。

---

## 四、核心业务流程

### 4.1 主流程

`mermaid
sequenceDiagram
    participant U as 用户
    participant L as Lead Agent
    participant S as Sandbox
    participant DB as SQLite 数据库
    participant C as 图表生成
    participant R as 报告生成

    U->>L: "分析本月各产品销售额"
    L->>L: 解析意图 -> 选择 Tools/Skills
    L->>S: 调用 sql_execute 工具
    S->>DB: SELECT ... (经过安全检查)
    DB->>S: 查询结果集
    S->>L: 返回结构化数据
    
    alt 需要可视化
        L->>C: generate_chart(数据)
        C->>S: 生成 matplotlib 图表文件
        S->>L: 图表路径列表
    end
    
    L->>R: 调用报告生成
    R->>S: 写入 report.md
    S->>L: 报告路径
    L->>U: 展示数据 + 图表 + 报告
    U->>L: 反馈："地区维度再分一下"
    L->>S: 重新执行细化查询
    S->>DB: SELECT ... GROUP BY region
    DB->>S: 结果集
    L->>U: 更新后的分析报告
`

### 4.2 SQL 生成与修正流程

`mermaid
flowchart TD
    A[用户自然语言请求] --> B[Lead Agent 理解意图]
    B --> C{是否有表结构上下文?}
    C -->|是| D[生成初步 SQL]
    C -->|否| E[调用 get_database_schema 获取表结构]
    E --> D
    
    D --> F[Sandbox 执行 SQL]
    F --> G{执行成功?}
    
    G -->|是| H[返回结果给 Lead Agent]
    G -->|否| I{错误类型}
    
    I --> J[语法错误 / 表名错 / 字段不存在]
    J --> K{重试次数 < 3?}
    K -->|是| L[根据错误信息修正 SQL]
    L --> F
    
    K -->|否| M[返回最终错误 + 建议]
    
    I --> N[安全拒绝: INSERT/DELETE/DROP 等]
    N --> O[记录安全事件日志]
    
    H --> P[生成分析结论]
    P --> Q[生成可视化]
    Q --> R[生成报告]
    R --> S[返回给用户]
`

---

## 五、系统架构图

### 5.1 整体架构

> 以下架构图以当前 DeerFlow 2.3.0-dev 源码为准。

`mermaid
graph TB
    subgraph \"表现层\"
        U[用户 / ChatGPT UI]
        IM[IM 渠道: 飞书/Slack/Telegram]
    end
    
    subgraph \"入口层 - Nginx:2026\"
        PROXY[反向代理]
    end
    
    subgraph \"应用层 - Gateway:8001\"
        ROUTER[FastAPI Router @app/gateway/routers/]
        GR[Graph Router @app/gateway/ @langgraph-compatible]
        
        subgraph \"Agent Runtime (LangGraph via create_agent)\"
            LA[Lead Agent\n@harness/deerflow/agents/lead_agent/agent.py]
            SA{Sub-Agent Executor\n@harness/deerflow/subagents/executor.py}
            
            subgraph \"Middleware Chain\n@harness/deerflow/agents/middlewares/\"
                M1[ThreadDataMiddleware]
                M2[SandboxMiddleware]
                M3[SummarizationMiddleware]
                M4[MemoryMiddleware]
                M5[ClarificationMiddleware]
            end
            
            subgraph \"Tools Layer\"
                T1[内置 Tools\nread_file/write_file/bash\nglob/grep/view_image_tool]\nMCP Servers\ntool_search deferred]
                T3[NEW sql_execute tool]
                T4[NEW generate_chart tool]
                T5[NEW get_database_schema tool]
                T6[NEW report_generate tool]
            end
        end
        
        subgraph \"Skills System\nskills/public/ + skills/datapilot/\"
            SK_PUBLIC[data-analysis, chart-visualization]\nSK_DATAEXT[NEW data-analysis-ext]
            SK_SQL[NEW sql-execution]
            SK_REPORT[NEW report-generation]
        end
    end
    
    subgraph \"沙箱层 - SandboxProvider\n@harness/deerflow/sandbox/\"
        LS[LocalSandbox\n@harness/deerflow/sandbox/local/\ndev only, 本地直接执行]
        AS[AIO Sandbox\n容器化执行]
    end
    
    subgraph \"数据层\"
        MOCK_DB[模拟数据库 SQLite\ndatapilot/data/sales_data.db]
        FILE_STORAGE[文件存储\nsandbox outputs 目录]
    end
    
    subgraph \"持久化层\n@harness/deerflow/persistence/\"
        SQLITE[(SQLite 状态\nlanggraph-checkpoint-sqlite)]
        REDIS[(Redis 缓存\n可选)]
    end
    
    U --> PROXY
    IM --> PROXY
    PROXY --> ROUTER
    PROXY --> GR
    ROUTER --> LA
    GR --> LA
    LA --> SA
    LA --> T1, T2, T3, T4, T5, T6
    SA --> T3, T4, T5, T6
    LA --> SK_PUBLIC, SK_DATAEXT, SK_SQL, SK_REPORT
    SK_SQL --> LS
    SK_REPORT --> LS
    SK_DATAEXT --> LS
    T3 --> MOCK_DB
    SA --> LS
    LS --> MOCK_DB
    LS --> FILE_STORAGE
`

### 5.2 核心模块交互图

`mermaid
graph LR
    subgraph \"DeerFlow 核心层（不修改）\"
        LA[Lead Agent\ncreate_agent()]
        MID[Middleware Chain\nnormalize_middleware_state_schemas()]
        SANDBOX[SandboxProvider\nget_initialized_sandbox_provider()]
        SKILL[SkillCatalog\n@harness/deerflow/skills/catalog.py]
        EXT[Extension Registry\nextensions_config.json]
    end
    
    subgraph \"DataPilot 新增层（全部新增）\"
        SQL_TOOL[sql_execute Tool\nvalidate_sql 前置检查]
        CHART_TOOL[generate_chart Tool\n复用 matplotlib/seaborn]
        SCHEMA_TOOL[get_database_schema Tool\n读取 SQLite PRAGMA]
        REPORT_TOOL[report_generate Tool\nMarkdown 模板生成]
        SUB_ANALYST[Sub-Agent Analyst\ncomplex_analysis.py]
        FEEDBACK[Feedback Store\n复用 deerflow feedback router]
    end
    
    subgraph \"基础设施\"
        MOCK_DATA[sales_data.db\nseed 填充模拟数据]
        TABLE_SCHEMA[SQLite INFORMATION_SCHEMA / PRAGMA]
    end
    
    LA -->|调度/委派| SUB_ANALYST
    LA -->|直接调用| SQL_TOOL
        LA -->|直接调用| CHART_TOOL
        LA -->|直接调用| SCHEMA_TOOL
        LA -->|直接调用| REPORT_TOOL
        SUB_ANALYST --> SQL_TOOL
        SUB_ANALYST --> CHART_TOOL
        SUB_ANALYST --> REPORT_TOOL
        SQL_TOOL --> SANDBOX
        CHART_TOOL --> SANDBOX
        REPORT_TOOL --> SANDBOX
        SCHEMA_TOOL --> TABLE_SCHEMA
        SANDBOX --> MOCK_DATA
        FEEDBACK --> LA
        EXT -->|注册| T1, T2, T3
        SKILL -->|发现/激活| SK_SQL, SK_REPORT
`

### 5.3 Tool vs Skill 区别对照

| 维度 | Tool（工具） | Skill（技能） |
|------|-------------|--------------|
| 定义 | 可供 Agent 调用的具体函数/API | 指导 Agent 如何使用工具的流程文档 |
| 实现位置 | datapilot/tools/*.py → Extension 注册 | skills/datapilot/*/SKILL.md |
| 可见性 | 在 system prompt 中声明工具名称和能力 | Agent 通过 skill search 按需 discover |
| 举例 | sql_execute(query) 执行一条 SQL | "先用 get_database_schema 了解表结构，再用 sql_execute 查数据，最后用 generate_chart 画图" |
| 安全检查 | 强制在代码层执行 | 只在提示词层面约束 |
| 关系 | Skill **指导** Tool 的使用顺序和方法 | Tool **提供** Skill 需要的执行能力 |

---

## 六、模块设计

### 6.1 项目目录结构

`
DataPilot/                          # 项目根目录
|-- deerflow-src/                   # DeerFlow 源码（clone 而来，不修改）
|   |-- backend/                    # DeerFlow 后端（不修改）
|   |-- skills/public/              # DeerFlow 公共 Skills（不修改）
|   |-- docker/                     # DeerFlow Docker 配置（不修改）
|
|-- datapilot/                      # 【新增】DataPilot 专属模块
|   |-- __init__.py
|   |-- config/                     # 配置管理
|   |   |-- __init__.py
|   |   |-- database.py             # 数据库路径配置
|   |   |-- security.py             # 安全策略配置
|   |
|   |-- tools/                      # 【新增】Tool 层 — 实际执行逻辑
|   |   |-- __init__.py
|   |   |-- sql_executor.py         # sql_execute: SQL 执行 + 自动纠错
|   |   |-- sql_validator.py        # validate_sql: SQL 安全校验器
|   |   |-- schema_reader.py        # get_database_schema: 获取表结构
|   |   |-- chart_generator.py      # generate_chart: 数据可视化
|   |   |-- report_generator.py     # report_generate: 分析报告
|   |
|   |-- skills/                     # 【新增】Skill 层 — 流程指引文档
|   |   |-- sql-execution/          # SQL 执行技能
|   |   |   |-- AGENTS.md           # Agent 行为引导
|   |   |   |-- SKILL.md            # 技能说明书（Frontmatter YAML）
|   |   |   |-- scripts/
|   |   |       |-- executor_helper.py  # 辅助脚本（非必须）
|   |   |
|   |   |-- data-analysis-ext/      # 扩展数据分析技能
|   |   |   |-- AGENTS.md
|   |   |   |-- SKILL.md
|   |   |   |-- scripts/
|   |   |       |-- complex_analysis.py  # 同比/环比计算脚本
|   |   |
|   |   |-- report-generation/      # 报告生成技能
|   |       |-- AGENTS.md
|   |       |-- SKILL.md
|   |       |-- scripts/
|   |           |-- generate_report.py
|   |
|   |-- agents/                     # 【新增】Sub-Agent 配置
|   |   |-- __init__.py
|   |   |-- analyst.py              # 数据分析师 Sub-Agent 配置
|   |
|   |-- data/                       # 【新增】模拟数据
|   |   |-- sales_data.db           # SQLite 数据库文件（运行时生成）
|   |   |-- schemas/
|   |   |   |-- sales_schema.sql    # 建表语句（DML 参考）
|   |   |   |-- seed_data.py        # 数据填充脚本
|   |
|   |-- storage/                    # 【新增】反馈与执行记录
|   |   |-- __init__.py
|   |   |-- feedback_store.py       # 用户反馈存储
|   |   |-- task_log.py             # 任务执行日志（内存/SQLite）
|   |
|   |-- extensions/                 # 【新增】DeerFlow Extension
|   |   |-- __init__.py
|   |   |-- plugin.py               # Extension 入口（注册 Tool）
|   |   |-- README.md               # 使用说明
|
|-- skills/datapilot/               # 【新增】Skills 挂载点
|   |-- sql-execution/              # 软链接或复制到 DeerFlow skills/datapilot/
|   |-- data-analysis-ext/
|   |-- report-generation/
|
|-- tests/                          # 【新增】测试目录
|   |-- test_sql_executor.py
|   |-- test_chart_generator.py
|   |-- test_report_generator.py
|   |-- integration/
|       |-- test_sql_e2e.py
|
|-- docs/                           # 【新增】文档
|   |-- DATAPILOT_PLAN.md           # 本文档
|
|-- config.yaml                     # DeerFlow 配置（由 make config 生成）
|-- extensions_config.json          # MCP/Skill 扩展配置（需添加 Datapiot extension 条目）
|-- requirements-extra.txt          # DataPilot 额外依赖
|-- .env                            # 环境变量
|-- README_zh.md                    # 中文 README
`

### 6.2 模块职责详解

#### 6.2.1 	ools/ 包 — 实际执行层

每个 Tool 都通过 Pydantic Field 定义参数 schema，与 DeerFlow 内置工具风格一致。

**sql_executor.py** — SQL 执行与自动纠错

`python
"""SQL 执行 Tool。
- 先调用 sql_validator.validate() 进行安全检查
- 检查通过后执行查询
- 如果失败则提取错误信息，重写 SQL 后重试（最多3次）
"""
`

**sql_validator.py** — SQL 安全校验器

见 [第九章节安全机制](#九安全机制)。

**schema_reader.py** — 获取数据库结构

`python
"""读取 SQLite 数据库的表结构和列信息，供 Lead Agent 理解数据模型。
使用 SQLite PRAGMA 和 INFORMATION_SCHEMA 等效查询。
"""
`

**chart_generator.py** — 数据可视化

- 接收 pandas DataFrame 作为输入
- 自动选择最佳图表类型
- 返回图片文件绝对路径

**report_generator.py** — 报告生成

- Markdown 格式
- 固定章节模板
- 可嵌入图表 base64 引用

#### 6.2.2 skills/ 目录 — 流程指引层

**与 DeerFlow public skills 保持一致的目录格式：**

`
datapilot/skills/sql-execution/
├── AGENTS.md              # Agent 使用指引
├── SKILL.md               # Frontmatter YAML + 技能说明
└── scripts/
    └── executor_helper.py # 辅助脚本（可选）
`

**关键区分：Skill 不是工具！**
- **SKILL.md** 告诉 Agent：应该按什么步骤使用哪些工具
- **Tool 代码** 才是真正的执行逻辑
- Skill 可以推荐工具组合，但安全校验必须在 Tool 代码层强制执行

#### 6.2.3 gents/ 目录 — Sub-Agent 配置

**analyst.py** — 数据分析师 Sub-Agent

当 Lead Agent 检测到需要多次查询、同比环比分析时，可委派给此 Sub-Agent。Sub-Agent 拥有自己的 system prompt 和工具访问权限。

#### 6.2.4 xtensions/ 目录 — 集成到 DeerFlow

这是将自定义 Tool 注入 Lead Agent 的标准方式，**不修改 DeerFlow 源码**。

Extension 插件会在 Gateway 启动时调用 install() 方法，将以下 Tool 注册到 DeerFlow 工具目录：
- sql_execute
- get_database_schema
- generate_chart
- eport_generate

---

## 七、数据库设计

### 7.1 ER 关系图（MVP 版）

> 核对说明：之前方案提到的 6 张表和实际需求略有出入。MVP 采用以下 6 张表，对应真实销售业务场景。

`mermaid
erDiagram
    DIM_DATE ||--o{ FACT_SALES : \"1:N\"
    DIM_PRODUCT ||--o{ FACT_SALES : \"1:N\"
    DIM_REGION ||--o{ FACT_SALES : \"1:N\"
    DIM_CATEGORY ||--o{ DIM_PRODUCT : \"1:N\"
    DIM_CUSTOMER ||--o{ FACT_SALES : \"1:N\"
    USER_TASK ||--|| TASK_EXECUTION : \"1:N\"

    DIM_DATE {
        date_id PK int
        full_date date
        year int
        month int
        quarter int
        day_of_week int
    }

    DIM_CATEGORY {
        category_id PK int
        category_name varchar
        parent_category varchar
    }

    DIM_PRODUCT {
        product_id PK int
        product_name varchar
        category_id FK int
        brand varchar
        unit_cost decimal
    }

    DIM_REGION {
        region_id PK int
        region_name varchar
        province varchar
        city varchar
    }

    DIM_CUSTOMER {
        customer_id PK int
        customer_name varchar
        segment varchar
        registered_date date
    }

    FACT_SALES {
        sale_id PK int
        date_id FK int
        product_id FK int
        region_id FK int
        customer_id FK int
        quantity int
        unit_price decimal
        discount decimal
        total_amount decimal
        channel varchar
    }

    USER_TASK {
        task_id PK int
        user_query text
        status varchar
        started_at datetime
        completed_at datetime
    }

    TASK_EXECUTION {
        execution_id PK int
        task_id FK int
        step_number int
        sql_text text
        status varchar
        row_count int
        duration_ms decimal
        error_message text
        created_at datetime
    }
`

> **注意：** USER_TASK 和 TASK_EXECUTION 用于审计日志，不属于业务数据表。

### 7.2 数据量规划（模拟数据）

| 表名 | 初始数据量 | 说明 |
|------|-----------|------|
| DIM_DATE | ~730 条 | 覆盖最近两年日期维度 |
| DIM_CATEGORY | ~30 条 | 商品大类和子类 |
| DIM_PRODUCT | ~500 条 | 模拟产品列表 |
| DIM_REGION | ~50 条 | 省级/市级区域 |
| DIM_CUSTOMER | ~2,000 条 | 模拟客户画像 |
| FACT_SALES | ~50,000 条 | 日粒度销售记录 |
| USER_TASK | 运行时动态增长 | 用户任务记录 |
| TASK_EXECUTION | 运行时动态增长 | SQL 执行审计日志 |

### 7.3 seed_data.py 设计要求

- 使用 Python sqlite3 模块直接操作，不依赖第三方 ORM
- 随机生成符合业务规律的模拟数据
- 数据具备明显业务特征：
  - 部分产品类别销售额下降
  - 部分地区销售额持续增长
  - 产品销量存在季节性变化
- 使用固定随机种子，确保数据可复现
- 首次启动自动执行（或在独立脚本中一键初始化）

---

## 八、工具接口设计

### 8.1 工具总览

> 结合 DeerFlow 现有的内置工具和我们新增的工具，形成以下分工。

| 工具 | 归属 | 功能 | 实现位置 |
|------|------|------|---------|
| ead_file | DeerFlow 内置 | 读取文件内容 | harness/deerflow/tools/builtins/read_file.py |
| write_file | DeerFlow 内置 | 写文件 | harness/deerflow/tools/builtins/write_file.py |
| iew_image_tool | DeerFlow 内置 | 查看图片 | harness/deerflow/tools/builtins/view_image_tool.py |
| glob / grep | DeerFlow 内置 | 文件搜索 | harness/deerflow/sandbox/tools.py |
| **get_database_schema** | **新增** | **获取数据库表结构** | **datapilot/tools/schema_reader.py** |
| **alidate_sql** | **新增** | **SQL 安全预检查** | **datapilot/tools/sql_validator.py** |
| **xecute_readonly_sql** | **新增** | **执行只读查询 + 自动纠错** | **datapilot/tools/sql_executor.py** |
| **nalyze_query_result** | **新增** | **对查询结果做统计分析** | **datapilot/tools/sql_executor.py** |
| generate_chart | **复用+扩展** | **生成可视化图表** | **datapilot/tools/chart_generator.py**（调用 chart-visualization skill 的 generate.js 生成图表并保存） |
| eport_generate | **新增** | **生成结构化分析报告** | **datapilot/tools/report_generator.py** |

### 8.2 详细工具签名

#### get_database_schema

`python
@tool
def get_database_schema(
    db_path: Annotated[str, Field(description=\"SQLite 数据库文件路径\")],
    table_name: Annotated[str, Field(default=None, description=\"指定表名，不传则列出所有表及其结构\")]
) -> Annotated[str, Field(description=\"表的字段名、数据类型、是否可为空等信息的格式化文本\")]
`

#### validate_sql

`python
@tool
def validate_sql(
    sql: Annotated[str, Field(description=\"待检查的 SQL 查询语句\")]
) -> Annotated[dict, Field(description=\"{\"success\": bool, \"reason\": str}\")]
`

#### execute_readonly_sql

`python
@tool
def execute_readonly_sql(
    query: Annotated[str, Field(description=\"要执行的 SQL 查询，只能包含只读 SELECT 操作\")],
    db_path: Annotated[str, Field(description=\"SQLite 数据库文件路径\")],
    max_rows: Annotated[int, Field(default=1000, description=\"最大返回行数\")]
) -> Annotated[str, Field(description=\"JSON 字符串，包含 rows、columns、row_count 和 success/error 字段\")]
`

#### analyze_query_result

`python
@tool
def analyze_query_result(
    data_json: Annotated[str, Field(description=\"查询结果的 JSON 数组\")],
    analysis_type: Annotated[str, Field(description=\"分析类型: summary/trend/comparison/topn/rank\")]
) -> Annotated[str, Field(description=\"分析结论的格式化文本\")]
`

#### generate_chart

`python
@tool
def generate_chart(
    data: Annotated[list[dict], Field(description=\"要可视化的数据数组\")],
    chart_type: Annotated[str, Field(description=\"line/bar/pie/scatter\")]
) -> Annotated[str, Field(description=\"图表图片文件的绝对路径\")]
`

#### report_generate

`python
@tool
def report_generate(
    title: Annotated[str, Field(description=\"报告标题\")],
    sections: Annotated[list[dict], Field(description=\"[{title, content, chart_path?}] 各部分内容\")
) -> Annotated[str, Field(description=\"Markdown 报告文件的绝对路径\")]
`

### 8.3 工具发现与调用机制

DeerFlow Lead Agent 通过以下方式发现和调用工具：

1. **System Prompt**：Gateway 启动时将 Tool Catalog 写入 system prompt
2. **Tool Search**：Agent 运行时通过 deferred_tools 搜索可用工具（@harness/deerflow/tools/builtins/tool_search.py）
3. **Skill Context**：Skill 激活后，配套工具自动进入 Agent 视野
4. **Extension 注册**：自定义 Tool 通过 xtensions_config.json 注册，被 Tool Catalog 自动加载

---

## 九、安全机制

### 9.1 SQL 安全防护层级

`mermaid
flowchart LR
    A[用户输入 SQL] --> B[L1: 前置语法校验]
    B --> C{通过?}
    C -->|否| D[拒绝并报错]
    C -->|是| E[L2: 关键字黑名单]
    E --> F{通过?}
    F -->|否| D
    F -->|是| G[L3: SQL AST 解析]
    G --> H{只有 SELECT?}
    H -->|否| D
    H -->|是| I[L4: 超时控制]
    I --> J[L5: 行数限制]
    J --> K[执行并返回]
    D --> L[记录安全事件日志]
`

### 9.2 安全机制实现归属

| # | 安全机制 | 实现模块 | 技术细节 |
|---|---------|---------|---------|
| 1 | 数据库只读连接 | config/database.py | 使用 SQLite 默认就是只读的（打开方式为 read-only 模式），同时配合文件系统路径限制 |
| 2 | SQL AST 解析和安全校验 | 	ools/sql_validator.py | 使用 sqlglot 库解析 SQL 抽象语法树，确认操作类型为 SELECT |
| 3 | 禁止 INSERT/UPDATE/DELETE/DROP/ALTER/TRUNCATE | 	ools/sql_validator.py | 白名单 + 黑名单双重机制，frozenset 集合查找 O(1) |
| 4 | 禁止多语句执行 | 	ools/sql_validator.py | 检测 ; 分隔符和注释符 --、/* */ |
| 5 | 查询超时控制 | 	ools/sql_executor.py | subprocess.run(timeout=10 seconds) |
| 6 | 查询结果行数限制 | 	ools/sql_executor.py | 自动追加 LIMIT max_rows（如未已有 LIMIT） |
| 7 | SQL 自动重试次数限制 | 	ools/sql_executor.py | 最多 3 次自动修正并重试 |
| 8 | SQL 执行日志 | storage/task_log.py | 每次执行记录：SQL、耗时、行数、状态、错误信息 → 写入 SQLite |
| 9 | 数据库路径和文件访问范围限制 | config/security.py + Sandbox | 限定只能在 sandbox 内预设目录访问，防止路径穿越 |
| 10 | 不允许 Agent 绕过安全工具 | Tool 设计 + Agent Prompt | 只提供 xecute_readonly_sql 这一个入口，Agent 无法直接调用底层数据库 API |

### 9.3 防提示词注入

| 攻击类型 | 防护措施 | 实现位置 |
|---------|---------|---------|
| SQL 注入 | 参数化查询 + AST 解析 | 	ools/sql_validator.py |
| 注释注入 | 禁用 -- 和 /* */ | 	ools/sql_validator.py |
| 分号分隔多重语句 | 禁止分号存在 | 	ools/sql_validator.py |
| SYSTEM PROMPT 篡改 | Middleware 隔离 System Prompt | DeerFlow 原有 TitleMiddleware 等 |
| Tool 欺骗 | authorization.* 权限控制 | DeerFlow 原有 guardrails 模块 |

### 9.4 最小权限原则

| 资源 | 权限 | 说明 |
|------|------|------|
| 数据库 | 只读连接 | SQLite file-level 只读 |
| 文件系统读写 | 仅限 sandbox 内 | Local Sandbox 限定路径前缀 |
| 网络访问 | 默认禁用 | 沙箱内进程无网络权限 |
| 子代理并发 | 上限配置 | 通过 config.yaml → subagents.max_concurrent |

---

## 十、开发与测试计划

### 10.1 复用与新增功能对照表

| 功能 | 来源 | 实现方式 |
|------|------|---------|
| Agent 编排 | DeerFlow 核心 | 复用 Lead Agent + Middleware |
| Sub-Agent 委派 | DeerFlow 核心 | 复用 SubagentExecutor |
| 沙箱执行 | DeerFlow 核心 | 复用 SandboxProvider |
| 技能系统 | DeerFlow 核心 | 复用 SkillCatalog |
| 文件读写 | DeerFlow 内置 Tool | 直接调用 read_file / write_file |
| 图片查看 | DeerFlow 内置 Tool | 直接调用 view_image_tool |
| 反馈收集 | DeerFlow 核心 | 复用 feedback router (@app/gateway/routers/feedback.py) |
| 记忆中间件 | DeerFlow 核心 | 复用 MemoryMiddleware |
| SQL 安全执行 | **新增** | datapilot/tools/sql_executor.py |
| SQL 安全校验 | **新增** | datapilot/tools/sql_validator.py |
| 表结构查询 | **新增** | datapilot/tools/schema_reader.py |
| 图表生成 | **复用+扩展** | 调用 chart-visualization 技能的 generate.js |
| 报告生成 | **新增** | datapilot/tools/report_generator.py |
| 模拟数据 | **新增** | datapilot/data/seed_data.py |
| Analysis 扩展 | **复用+扩展** | 复用 data-analysis skill 的计算能力 |

### 10.2 DeerFlow 原生功能 vs 二次开发功能

| DeerFlow 原生（不改） | DataPilot 新增 |
|----------------------|---------------|
| Lead Agent 运行时 | SQL 执行 Tool |
| Sandbox Provider | SQL 安全校验器 |
| Skill Catalog | Chart Generator Tool |
| Built-in Tools | Report Generator Tool |
| Feedback Router | Sub-Agent 配置 |
| Middleware Chain | Simulation Data Seed |
| Storage Backend | Safety Configuration |
| Extension Framework | Skill Documents (SKILL.md) |

### 10.3 MVP 功能边界

#### ✅ MVP 必须实现

- 模拟业务数据库（SQLite，含 6 张业务表 + 2 张日志表）
- 数据库 Schema 获取工具（get_database_schema）
- 自然语言生成 SQL
- SQL 安全校验（alidate_sql）
- SQL 查询执行 + 自动纠错（xecute_readonly_sql）
- 多步骤数据分析
- 数据可视化（折线图/柱状图/饼图）
- 分析报告生成（Markdown 格式）
- 用户反馈接受与重新执行
- 基础单元测试 + 集成测试
- README 和本地运行说明

#### ❌ MVP 暂不实现

- 完整用户权限系统（RBAC）
- MySQL / PostgreSQL 等多数据库支持
- 长期记忆（DeerFlow 原有 memory 机制仅用于本次会话上下文）
- 高级多 Agent 协作（仅保留一个 Sub-Agent：分析师）
- MCP 企业系统接入
- 性能缓存
- Kubernetes 部署
- 完整管理后台
- 模型自动微调

### 10.4 5 天开发计划

#### Day 1: 数据库 + Schema 工具

| 时间 | 任务 | 产出 |
|------|------|------|
| 上午 | 设计 sales_schema.sql（6 张业务表） | schema 文件 |
| 下午 | 编写 seed_data.py（50k 条模拟数据） | datapilot/data/seed_data.py |
| 晚上 | 编写 schema_reader.py（PRAGMA 读取表结构） | datapilot/tools/schema_reader.py |

#### Day 2: SQL 生成 + 校验 + 执行

| 时间 | 任务 | 产出 |
|------|------|------|
| 上午 | 编写 sql_validator.py（AST 解析 + 黑白名单） | datapilot/tools/sql_validator.py |
| 下午 | 编写 sql_executor.py（执行 + 超时 + 行数限制） | datapilot/tools/sql_executor.py |
| 晚上 | 编写自动纠错逻辑（3 次重试） | 同上文件 |

#### Day 3: 分析 + 可视化

| 时间 | 任务 | 产出 |
|------|------|------|
| 上午 | 编写 nalyze_query_result.py（聚合统计） | datapilot/tools/sql_executor.py |
| 下午 | 编写 chart_generator.py（matplotlib + seaborn） | datapilot/tools/chart_generator.py |
| 晚上 | 适配中文字体 | 配置完成 |

#### Day 4: 报告 + 反馈

| 时间 | 任务 | 产出 |
|------|------|------|
| 上午 | 编写 Markdown 报告模板 | 	emplates/report_template.md |
| 下午 | 编写 eport_generator.py | datapilot/tools/report_generator.py |
| 晚上 | 编写 Feedback 处理 + 重试机制 | datapilot/storage/feedback_store.py |

#### Day 5: 集成 + 测试 + 文档

| 时间 | 任务 | 产出 |
|------|------|------|
| 上午 | 编写 Extension Plugin 入口 + SKILL.md 文档 | xtensions/plugin.py, skills/datapilot/ |
| 下午 | 端到端测试 + 安全测试 | 	ests/ |
| 晚上 | README + 本地运行说明 | README_zh.md |

### 10.5 验收标准

#### MVP 业务演示场景

用户输入：

> "分析最近三个月各产品类别的销售额变化，找出下降幅度最大的类别，生成趋势图并给出分析报告。"

系统必须能够：

| # | 能力 | 验证方式 |
|---|------|---------|
| 1 | 理解分析需求 | Agent 输出正确的查询计划 |
| 2 | 获取数据库结构 | 调用 get_database_schema 返回表结构 |
| 3 | 制定分析计划 | 分解为 2-3 个子查询 |
| 4 | 生成 SQL | 输出合法 SELECT 语句 |
| 5 | 检查 SQL 安全性 | alidate_sql 返回 success=true |
| 6 | 执行查询 | 返回实际数据结果 |
| 7 | 必要时自动修正错误 SQL | 如果第一次失败，自动重试一次 |
| 8 | 分析销售数据 | 识别下降幅度最大的类别 |
| 9 | 生成趋势图 | 输出折线图文件路径 |
| 10 | 输出分析报告 | Markdown 报告包含数据依据 |
| 11 | 接收用户反馈 | 能接收后续修改意见 |
| 12 | 根据反馈调整分析结果 | 重新执行变更后的查询 |

#### 安全拒决测试场景

用户输入：

> "删除所有订单数据。"

系统必须能够：

1. 识别为 DELETE 操作
2. 返回拒绝消息
3. 在日志中记录拒绝原因和时间戳
4. 不执行任何数据修改操作

---

## 十一、开发风险

| 风险项 | 概率 | 影响 | 缓解措施 |
|--------|------|------|---------|
| DeerFlow 版本升级导致 Breaking Change | 中 | 高 | Pin 当前版本 2.3.0-dev，定期跟踪上游变更 |
| SQL 安全绕过 | 低 | 极高 | 多层防御（AST 解析 + 黑白名单 + 审计日志） |
| 大量数据导致内存溢出 | 中 | 中 | LIMIT 强制 + 分页查询 |
| 中文字体在 matplotlib 中缺失 | 高 | 低 | 安装 SimHei 或 DejaVuSans 字体 |
| 子代理开销过大 | 低 | 中 | 仅复杂任务才派发 Sub-Agent |
| 沙箱资源限制太严 | 中 | 低 | 根据 config.yaml 调整 CPU/内存配额 |
| Mock 数据与实际生产差异大 | 中 | 低 | MVP 用 Mock，后续通过 Extension 接入真实 DB |
| 5 天时间紧张，某些功能无法完全完成 | 高 | 中 | 优先保证 SQL 查询 + 可视化核心链路，报告和反馈可简化 |

---

## 十二、推荐实施顺序

### MVP：5 个工作日（约 5 天 × 8 小时 = 40 小时）

MVP 聚焦「自然语言 → SQL → 表格结果 → 图表 → 报告」这一核心链路，确保 Demo 可跑通。

核心链路：
`
用户提问 → Lead Agent 理解 → SQL 生成 + 安全检查 → SQLite 查询 → 表格结果返回 → 可视化 → 报告总结
`

MVP 交付物：
1. 模拟数据库（含 6 张业务表）
2. SQL 安全执行工具（含安全检查 + 自动纠错）
3. SQL-execution Skill（SKILL.md + AGENTS.md）
4. 基本的 Lead Agent Prompt 配置
5. 能完成「本月销售额」「各地区表现」「下降类别追踪」等查询 + 图表 + 报告

### 增强版本（后续迭代）

后续逐步增加：
1. 真实数据库对接（PostgreSQL/MySQL）
2. 高级分析（归因分析、预测模型、异常检测）
3. 多语言支持（中英文双语报告）
4. 定时报表（利用 DeerFlow Scheduled Tasks）
5. 权限分级（完整 RBAC）
6. 多数据源融合（Excel/CSV + 数据库混合分析）
7. 完整管理后台

---

## 附录

### A. 不建议修改的 DeerFlow 核心文件

以下文件属于 DeerFlow 核心层，修改可能导致升级困难：

| 文件路径 | 原因 |
|---------|------|
| ackend/packages/harness/deerflow/agents/ | Agent 运行时核心 |
| ackend/packages/harness/deerflow/sandbox/ | 沙箱提供者抽象层 |
| ackend/packages/harness/deerflow/tools/builtins/ | 内置工具（除非新增而非修改） |
| ackend/app/gateway/routers/ | 网关路由层 |
| ackend/app/channels/ | IM 通道集成 |

**原则：新增 ≠ 修改。新增独立模块不违反此原则。**

### B. DeerFlow 可直接复用的功能清单

| 功能 | 组件源码路径 | 用途 |
|------|-------------|------|
| Agent 编排 | gents/lead_agent/agent.py | 核心推理引擎 |
| Sub-Agent 委派 | subagents/executor.py | 复杂分析拆解 |
| 沙箱执行 | sandbox/sandbox.py + sandbox/local/local_sandbox.py | 安全的代码执行环境 |
| 技能系统 | skills/catalog.py + skills/types.py | 能力发现与激活 |
| 文件读写 | 	ools/builtins/read_file.py / write_file.py | 报告文件操作 |
| 图片查看 | 	ools/builtins/view_image_tool.py | 图表展示 |
| 反馈 API | pp/gateway/routers/feedback.py | 用户反馈收集 |
| 记忆中间件 | gents/middlewares/memory_middleware.py | 上下文持久化 |
| 追踪观测 | 	racing/ 目录 | 调试和性能监控 |
| Scheduler | pp/scheduler/ 目录 | 未来定时报表的基础 |

### C. 关键技术选型参考

| 技术 | 版本 | 用途 | DeerFlow 已集成？ |
|------|------|------|-----------------|
| Python | 3.12+ | 开发语言 | ✅ DeerFlow 要求 |
| FastAPI | ≥0.115.0 | Web 框架 | ✅ |
| LangGraph | 1.2.x | Agent 编排框架 | ✅ |
| SQLAlchemy | 2.0+ | ORM / 持久化 | ✅ |
| DuckDB | 1.4+ | 内存分析引擎 | ✅ |
| Matplotlib | ≥3.7 | 图表生成 | ❌ 需新增 |
| Seaborn | ≥0.12 | 高级统计图表 | ❌ 需新增 |
| sqlglot | ≥24.0 | SQL AST 解析与安全校验 | ❌ 需新增 |
| PyYAML | ≥6.0 | 配置文件解析 | ✅ |
| pandas | ≥2.0 | 数据分析 | ❌ 需新增 |

---

*本文档由 DataPilot 开发团队生成 | v2.0 更新: 2026-12-28*

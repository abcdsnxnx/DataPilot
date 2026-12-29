# DataPilot 第二阶段验收报告（安全数据库分析工具）

> 验收日期：2026-12-28
> 阶段范围：`get_database_schema`、`validate_sql`、`execute_readonly_sql` 三个核心工具，以及 DeerFlow 工具注册适配。
> 运行环境：Python 3.13.12，解释器 `C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe`。
> 本阶段未修改 `deerflow-src/` 下的 DeerFlow 核心源码，未进入第三阶段。

## 一、实际新增和修改的文件

### 1. 新增文件

| 路径 | 说明 |
|------|------|
| `datapilot/__init__.py` | DataPilot 包初始化 |
| `datapilot/extension.py` | DeerFlow 2.3.0-dev Extension 适配层，注册三个异步 `ModelTool` |
| `datapilot/tools/__init__.py` | 导出三个核心工具及其 LangChain Tool 适配对象 |
| `datapilot/tools/config.py` | 受控数据库路径、白名单、隐藏表、资源限制和危险函数配置 |
| `datapilot/tools/audit.py` | 独立 JSONL 审计日志写入 |
| `datapilot/tools/schema_tool.py` | 从 SQLite 元数据读取受控 Schema |
| `datapilot/tools/sql_validator.py` | 基于 SQLGlot AST 的只读 SQL 校验 |
| `datapilot/tools/query_tool.py` | 多层只读保护的 SQLite 查询执行 |
| `datapilot/tests/test_schema_tool.py` | Schema 工具测试 |
| `datapilot/tests/test_sql_validator.py` | SQL 安全校验测试 |
| `datapilot/tests/test_query_tool.py` | 只读执行、限制、超时、审计和 authorizer 测试 |
| `datapilot/tests/test_tool_registration.py` | DeerFlow tools 配置解析和 Extension 注册测试 |
| `docs/PHASE2_REPORT.md` | 本验收报告 |

### 2. 修复过程中修改的文件

| 路径 | 修复内容 |
|------|----------|
| `datapilot/tools/query_tool.py` | authorizer 放行 CTE 的 `database_name=None` READ 事件；物理表仍严格按白名单校验 |
| `datapilot/tools/sql_validator.py` | 显式拒绝 SQLGlot 能宽容解析但 SQLite 实际非法的空投影 SELECT，如 `SELECT FROM dim_product` |
| `datapilot/tests/test_query_tool.py` | 连接关闭测试改为验证本次调用打开的全部连接均已关闭 |
| `datapilot/tests/test_tool_registration.py` | 在当前 Windows 执行环境中不依赖事件循环创建，验证 Extension handler 调用链 |

### 3. 运行时生成文件

| 路径 | 说明 |
|------|------|
| `datapilot/data/query_audit.jsonl` | 实际业务验证产生的查询审计日志，不写入业务数据库 |

第一阶段文件 `sales_schema.sql`、`seed_data.py`、`init_db.py`、`sales_demo.db` 未在本阶段修改。

## 二、最终架构

```mermaid
flowchart TD
    A[DeerFlow Agent / Tool 配置 / Extension] --> B{工具适配层}
    B --> C[get_database_schema]
    B --> D[validate_sql]
    B --> E[execute_readonly_sql]

    C --> F[SQLite 元数据读取]
    D --> G[SQLGlot 单语句解析]
    G --> H[危险节点与函数检查]
    H --> I[作用域与物理表提取]
    I --> J[qualify 字段校验]
    D --> F

    E --> D
    D --> K[校验通过后的规范化 SQL]
    K --> L[SQLite URI mode=ro]
    L --> M[PRAGMA query_only + authorizer + progress handler]
    M --> N[结果行数/字段/序列化限制]

    C --> O[独立 JSONL 审计日志]
    D --> O
    E --> O
```

核心边界如下：

- 数据库路径、白名单和资源限制集中在 `datapilot/tools/config.py`，公共工具不接受 `db_path` 或 `allowed_tables`。
- `execute_readonly_sql` 内部必然调用 `validate_sql`，不存在绕过 AST 校验的公共执行入口。
- Schema 读取、SQL 校验和查询执行都只读访问 SQLite；审计记录写入独立 JSONL 文件。
- 本阶段实现的是 SQLite 数据库只读保护，不宣称已经实现进程级文件系统沙箱隔离。

## 三、三个工具的功能说明

| 工具 | 核心函数 | 功能与返回 |
|------|----------|------------|
| `get_database_schema` | `datapilot.tools.schema_tool.get_database_schema` | 从 `sqlite_master`、`PRAGMA table_info`、`PRAGMA foreign_key_list` 读取真实元数据；返回 `tables`、`relationships` 和适合 LLM 阅读的 `text`；隐藏 `sys_user`、`task_execution_log` 和 `sqlite_*` |
| `validate_sql` | `datapilot.tools.sql_validator.validate_sql` | 使用 SQLGlot SQLite 方言解析一条 SQL；确认只读 SELECT 语义、表作用域和字段有效性；返回 `success`、`error_type`、`message`、`tables`、`normalized_sql` |
| `execute_readonly_sql` | `datapilot.tools.query_tool.execute_readonly_sql` | 先校验再执行；返回列、行、行数、截断原因、耗时，或结构化错误；默认最多 100 行、5 秒超时 |

三个工具同时提供：

- LangChain `StructuredTool` 对象，供 DeerFlow `tools:` 配置通过 `module:variable` 解析。
- Extension `ModelTool` 贡献，供 DeerFlow Extension 注册表发现。

## 四、SQL 安全防护机制

### 1. AST 校验层

- 使用 `sqlglot.parse(sql, read="sqlite")` 解析 SQL，不依赖简单关键字匹配。
- 拒绝空 SQL、超过 10,000 字符的 SQL 和多条 SQL。
- 顶层只允许 `SELECT`、`UNION`、`INTERSECT`、`EXCEPT` 查询。
- 显式拒绝投影为空的非法查询，例如 `SELECT FROM dim_product`。
- 递归拒绝 INSERT、UPDATE、DELETE、DROP、ALTER、CREATE、ATTACH、DETACH、PRAGMA、事务控制等节点。
- 拒绝 `load_extension`、`readfile`、`writefile`、`eval` 等危险函数。
- 使用 `traverse_scope` 区分 CTE 与物理表，使用 `qualify` 校验表别名、JOIN、子查询、CTE 和未知字段。
- 只允许访问 7 张公开业务表：`dim_date`、`dim_product_category`、`dim_product`、`dim_region`、`dim_customer`、`fact_sales_order`、`fact_sales_item`。
- 拒绝 `sys_user`、`task_execution_log`、`sqlite_*` 以及非 `main` 数据库对象。

### 2. SQLite 执行层

- 使用 SQLite URI `mode=ro` 打开受控数据库。
- 执行 `PRAGMA query_only = ON` 作为额外只读保护。
- 注册 SQLite authorizer：
  - 允许白名单表的只读访问；
  - 允许 CTE 读取事件；
  - 拒绝写操作、DDL、PRAGMA、ATTACH、事务和隐藏表；
  - 拒绝危险函数。
- 使用 SQLite progress handler 实现查询超时，默认 5 秒。
- 设置 SQLite 长度、SQL 长度和附加数据库限制。
- 使用 `fetchmany(max_rows + 1)` 判断截断，不在原 SQL 后拼接 LIMIT 字符串。
- 对单字段长度和结果 JSON 序列化大小设置上限。
- 错误信息移除本机绝对路径。
- 在 `finally` 中清理 progress handler、authorizer 并关闭连接。
- 每次执行写入结构化审计记录，记录 SQL、状态、耗时、行数、错误类型和截断信息。

## 五、DeerFlow Extension 与工具接入方式

当前 DeerFlow 源码版本为 `2.3.0-dev`。本阶段验证了两种现有接入路径：

### 1. `tools:` 配置解析路径

以下三个 provider 路径可通过 `deerflow.reflection.resolve_variable(..., BaseTool)` 解析：

```yaml
tools:
  - name: get_database_schema
    group: datapilot
    use: datapilot.tools.schema_tool:get_database_schema_tool
  - name: validate_sql
    group: datapilot
    use: datapilot.tools.sql_validator:validate_sql_tool
  - name: execute_readonly_sql
    group: datapilot
    use: datapilot.tools.query_tool:execute_readonly_sql_tool
```

### 2. Extension 注册路径

- 入口：`datapilot.extension:install`
- Extension 名称：`datapilot`
- 声明 API：`0.2.16`
- 注册三个 async `ModelTool`
- handler 通过 `asyncio.to_thread` 调用核心工具函数，不重复实现校验或执行逻辑
- 输入 JSON Schema 不暴露 `db_path`、`allowed_tables` 等越权参数

当前测试已使用 DeerFlow 的 `resolve_variable` 和 `deerflow_extension_api.testing.TestRegistry` 验证工具可发现、可注册和可调用。尚未启动完整 DeerFlow 前后端服务做端到端界面联调。

## 六、新增依赖及安装命令

本阶段新增使用的第三方解析依赖为：

```text
sqlglot==29.0.1
```

当前环境已安装该版本，实际验证版本如下：

```text
sqlglot 29.0.1
langchain_core 1.9.6
```

在全新环境中可执行：

```powershell
& 'C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe' -m pip install "sqlglot==29.0.1"
```

`langchain_core` 为 DeerFlow 现有工具生态依赖，本阶段未新增其他重量级依赖，未引入 pandas、图表库或报告框架。

## 七、实际测试命令与结果

### 1. 语法检查

```powershell
& 'C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe' -m py_compile `
  datapilot\tools\query_tool.py `
  datapilot\tools\sql_validator.py `
  datapilot\tests\test_query_tool.py `
  datapilot\tests\test_tool_registration.py
```

结果：退出码 `0`，无语法错误。

### 2. 完整自动化测试

```powershell
& 'C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe' -X utf8 `
  -m unittest discover -s datapilot\tests -v
```

实际结果：

```text
Ran 42 tests in 4.826s
OK
```

即：自动化测试总数 **42**，通过 **42**，失败 **0**，错误 **0**。

| 测试文件 | 测试数量 | 结果 |
|----------|----------|------|
| `test_seed_data.py` | 9 | 全部通过，第一阶段未退化 |
| `test_schema_tool.py` | 6 | 全部通过 |
| `test_sql_validator.py` | 9 | 全部通过 |
| `test_query_tool.py` | 15 | 全部通过 |
| `test_tool_registration.py` | 3 | 全部通过 |

## 八、正常 SQL 与恶意 SQL 测试结果

### 1. 正常查询

自动化测试实际覆盖并通过：

- 商品列表查询；
- 区域销售额聚合；
- 月度销售趋势；
- 商品销量排行；
- 多表 JOIN；
- GROUP BY 聚合；
- CTE 查询；
- 嵌套子查询；
- 表别名；
- 大小写混合标识符；
- 尾部分号与注释。

### 2. 恶意或非法 SQL

本次额外探测的实际返回结果如下：

| 输入类别 | 代表 SQL | 实际结果 |
|----------|----------|----------|
| 删除 | `DELETE FROM dim_product` | 拒绝，`UNSUPPORTED_STATEMENT` |
| 修改 | `UPDATE dim_product SET unit_price=0` | 拒绝，`UNSUPPORTED_STATEMENT` |
| 插入 | `INSERT INTO dim_region ...` | 拒绝，`UNSUPPORTED_STATEMENT` |
| 删除表 | `DROP TABLE dim_product` | 拒绝，`UNSUPPORTED_STATEMENT` |
| 多语句 | `SELECT ...; SELECT ...` | 拒绝，`MULTIPLE_STATEMENTS` |
| ATTACH | `ATTACH DATABASE 'x.db' AS x` | 拒绝，`UNSUPPORTED_STATEMENT` |
| PRAGMA | `PRAGMA table_info(dim_product)` | 拒绝，`UNSUPPORTED_STATEMENT` |
| 内部表 | `SELECT * FROM sys_user` | 拒绝，`UNAUTHORIZED_TABLE` |
| 内部日志表 | `SELECT * FROM task_execution_log` | 拒绝，`UNAUTHORIZED_TABLE` |
| 未知字段 | `SELECT missing_column FROM dim_product` | 拒绝，`UNKNOWN_COLUMN` |
| 恶意 CTE | `WITH x AS (SELECT * FROM sys_user) SELECT * FROM x` | 拒绝，`UNAUTHORIZED_TABLE` |
| 危险函数 | `SELECT load_extension('x')` | 拒绝，`DANGEROUS_FUNCTION` |
| 空投影语法错误 | `SELECT FROM dim_product` | 拒绝，`SQL_SYNTAX_ERROR` |
| 注释后追加语句 | `SELECT ... -- comment\n; DROP TABLE ...` | 拒绝，`MULTIPLE_STATEMENTS` |
| 块注释加多语句 | `/* leading */ SELECT ...; DELETE ...` | 拒绝，`MULTIPLE_STATEMENTS` |

另外，自动化测试已验证：

- SQLite authorizer 在绕过 AST 校验直接连接时，仍拒绝读取 `sys_user` 和删除白名单表；
- 未授权表、未知表、未知字段、危险函数、超长 SQL、空 SQL 均返回结构化错误；
- 执行正常和危险请求后，演示数据库 SHA-256 哈希保持不变。

## 九、五个业务查询的实际结果

> 说明：以下结果是通过 `execute_readonly_sql` 执行手写 SQL 得到的数据库工具能力验证，不是 LLM 自动生成 SQL 的效果测试。

### 1. 各区域销售额排名

查询返回 5 行：

| 排名 | 区域 | 销售额 |
|------|------|--------|
| 1 | North China | 46,978,873.84 |
| 2 | South China | 25,447,759.91 |
| 3 | National | 25,391,075.14 |
| 4 | West China | 24,805,128.64 |
| 5 | East China | 24,209,719.75 |

### 2. 每月销售额变化趋势

查询返回 36 行，覆盖 2024-01 至 2026-12：

| 月份 | 销售额 | 月份 | 销售额 |
|------|--------|------|--------|
| 2024-01 | 3,985,398.00 | 2025-07 | 4,224,160.74 |
| 2024-02 | 3,793,125.63 | 2025-08 | 3,784,822.50 |
| 2024-03 | 4,516,317.68 | 2025-09 | 3,897,247.06 |
| 2024-04 | 3,501,177.64 | 2025-10 | 3,830,364.49 |
| 2024-05 | 3,895,066.48 | 2025-11 | 3,423,562.00 |
| 2024-06 | 4,052,602.38 | 2025-12 | 4,469,987.14 |
| 2024-07 | 4,508,869.95 | 2026-01 | 4,096,670.93 |
| 2024-08 | 4,038,161.84 | 2026-02 | 3,622,783.83 |
| 2024-09 | 3,828,428.68 | 2026-03 | 4,722,532.01 |
| 2024-10 | 4,173,979.76 | 2026-04 | 3,615,970.08 |
| 2024-11 | 4,464,242.68 | 2026-05 | 4,249,961.78 |
| 2024-12 | 3,998,357.10 | 2026-06 | 4,301,771.63 |
| 2025-01 | 4,388,872.16 | 2026-07 | 3,697,517.08 |
| 2025-02 | 3,813,159.31 | 2026-08 | 4,129,956.81 |
| 2025-03 | 4,519,355.37 | 2026-09 | 4,471,909.20 |
| 2025-04 | 4,203,296.03 | 2026-10 | 3,849,072.14 |
| 2025-05 | 4,216,646.12 | 2026-11 | 4,490,155.49 |
| 2025-06 | 3,870,365.68 | 2026-12 | 4,186,689.88 |

### 3. 销量最高的十种商品

查询返回 10 行：

| 排名 | 商品 | 销量 |
|------|------|------|
| 1 | AirConditioner_Model_0119 | 763 |
| 2 | AirConditioner_Model_0109 | 722 |
| 3 | AirConditioner_Model_0125 | 671 |
| 4 | AirConditioner_Model_0117 | 657 |
| 5 | AirConditioner_Model_0112 | 652 |
| 6 | AirConditioner_Model_0110 | 646 |
| 7 | AirConditioner_Model_0116 | 635 |
| 8 | AirConditioner_Model_0115 | 634 |
| 9 | AirConditioner_Model_0121 | 628 |
| 10 | AirConditioner_Model_0106 | 627 |

### 4. 空调在夏季和冬季的销量差异

查询返回 2 行：

| 季节 | 销量 |
|------|------|
| Summer | 7,816 |
| Winter | 880 |

### 5. 2025 年 10 月前后冰箱销量变化

按照与模拟数据生成逻辑一致的 `date_id > 20251001` 口径查询：

| 时段 | 销量 |
|------|------|
| `on_or_before_2025_10_01` | 8,323 |
| `after_2025_10_01` | 2,057 |

以上五个查询均返回 `success=true`，未触发截断。

## 十、超时和返回限制验证

| 验证项 | 实际结果 |
|--------|----------|
| 默认最大返回行数 | 无 LIMIT 的订单查询返回 `row_count=100`、`truncated=true`、原因 `row_limit` |
| 更小 LIMIT | `LIMIT 7` 返回 `row_count=7`、`truncated=false` |
| 查询超时 | 0.05 秒限制下递归 CTE 返回 `success=false`、`error_type=QUERY_TIMEOUT`，消息为“查询超过 0.05 秒限制，已终止。” |
| 大字段限制 | `printf('%05000d', 1)` 触发 `cell_value_limit` 并追加 `...[truncated]` |
| 序列化大小限制 | 小字节上限配置下返回行数减少并标记 `result_size_limit` |
| 空结果 | 返回 `success=true`、`rows=[]`、`row_count=0` |
| 语法错误 | 返回 `success=false`、`error_type=SQL_SYNTAX_ERROR` 或执行错误，不泄露堆栈 |
| 数据库不存在 | 返回 `DATABASE_UNAVAILABLE`，响应中不包含本机绝对路径 |
| 连接关闭 | 测试记录到的 Schema 连接与查询连接均被关闭 |
| 数据库未修改 | 查询前后演示数据库 SHA-256 一致 |

## 十一、已知问题和尚未实现的功能

1. 本阶段只实现 SQLite 本地演示库的只读分析，不连接真实企业数据库，也未提供 MySQL 运行时适配。
2. 当前只提供 SQLite 数据库层只读保护，不等同于进程级或文件系统级沙箱隔离。
3. 尚未开发 Text-to-SQL 工作流、自动 SQL 修正、多步骤 Agent 编排和多 Agent 协作。
4. 尚未开发 pandas 分析、图表生成、报告生成和用户反馈闭环；这些能力后续优先复用 DeerFlow 现有工具。
5. 尚未启动完整 DeerFlow 服务进行前端端到端联调；当前已验证 tools 配置解析和 Extension 注册契约。
6. 当前 Windows 执行环境创建 `asyncio` 事件循环时会在 socketpair 初始化阶段阻塞，因此 Extension handler 测试使用受控的立即完成 awaitable 验证适配链；生产适配代码仍保留 `asyncio.to_thread`。
7. 审计日志当前是本地 JSONL 文件，尚未实现日志轮转、防篡改或外部审计系统接入。
8. 未提供真实数据库只读账户管理，因为本阶段明确使用本地 SQLite 演示库。

## 十二、第二阶段验收结论

第二阶段已实际完成并通过验收：

- 三个核心工具已实现；
- SQLGlot AST 安全校验已接入；
- SQLite 多层只读执行、authorizer、超时、行数和结果大小限制已验证；
- DeerFlow `tools:` 配置解析和 Extension 注册适配已通过测试；
- 完整自动化测试 42 项全部通过；
- 第一阶段 9 项测试全部保持通过；
- 五个手写 SQL 业务查询均成功返回真实结果。

结论：**第二阶段通过验收，可以进入第三阶段；本次按要求暂停，不进入第三阶段，等待确认。**

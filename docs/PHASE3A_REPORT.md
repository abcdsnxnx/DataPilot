# DataPilot 第三阶段 A 验收报告

> 验收日期：2026-12-28  
> 阶段范围：打通 DeerFlow 原生单 Agent 的 DataPilot Text-to-SQL 工具调用链路。  
> 运行环境：Python 3.13.12，解释器 `C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe`。  
> 数据库：`datapilot/data/sales_demo.db`，SQLite 3.54.1。  
> 重要说明：当前环境没有可用模型 API 配置，且缺少 DeerFlow 完整运行所需的 `sqlalchemy`、`aiosqlite`，因此本报告中的五个业务 SQL 是离线集成测试夹具，不是真实大模型生成的 SQL；本阶段未完成真实 LLM 的完整服务端端到端验证。

## 一、新增和修改的文件

### 1. 本阶段新增文件

| 路径 | 说明 |
|------|------|
| `deerflow-src/skills/public/datapilot-sales-analytics/SKILL.md` | DataPilot 销售分析 Skill，定义公开业务表、指标口径、工具调用顺序、安全拒绝规则、模糊需求澄清规则和回答真实性要求 |
| `datapilot/tests/test_text_to_sql_integration.py` | 第三阶段 A 离线集成测试，共 10 项，使用测试预置 SQL 验证 Extension 工具发现、调用链、业务结果、安全拒绝和数据库只读性 |
| `docs/PHASE3A_REPORT.md` | 本阶段验收与开发进度报告 |

### 2. 本阶段修改文件

| 路径 | 修改内容 |
|------|----------|
| `pyproject.toml` | 在 DataPilot 项目依赖中声明 `sqlglot>=29.0.0`；当前环境已安装 `sqlglot 29.0.1` |
| `datapilot/extension.py` | 仅增强三个 `ModelTool.description`，明确 Schema 获取、校验后执行以及只能基于真实查询结果回答；未改变参数 Schema、handler、工具组、安全逻辑或注册方式 |

### 3. 未修改的边界

- 未修改 `deerflow-src/backend` 下的 DeerFlow 核心执行逻辑。
- 未修改 DeerFlow 原有工具、模型适配、Agent 图或服务配置解析逻辑。
- 未修改第二阶段已有 SQL 校验和只读查询实现。
- 未进入 SQL 自动纠错控制器、多 Agent、图表、PDF/Excel 报告、任务记录或反馈系统开发。

## 二、最终采用的架构

```mermaid
flowchart TD
    U[用户自然语言销售分析需求] --> A[DeerFlow 原生 Agent]
    A --> S[加载 datapilot-sales-analytics Skill]
    A --> T1[get_database_schema]
    T1 --> M[(SQLite 演示数据库)]
    A --> T2[validate_sql]
    T2 --> V[SQLGlot AST 安全校验]
    T2 --> M
    A --> T3[execute_readonly_sql]
    T3 --> V
    V --> Q[SQLite 只读 URI + query_only + authorizer + 超时]
    Q --> M
    Q --> R[真实查询结果 rows]
    R --> A
    A --> F[仅基于真实 rows 的中文回答]
```

架构原则：

- 继续使用 DeerFlow 原生单 Agent、模型调用和 Extension 工具注册机制，不新增多 Agent 编排。
- DataPilot 业务规则放在 Skill 中，数据库安全边界放在三个既有工具中。
- `execute_readonly_sql` 内部再次调用 `validate_sql`，因此 Agent 即使遗漏前置校验，底层执行入口仍不会绕过 AST 校验。
- 工具默认只暴露 7 张公开业务表，不暴露 `sys_user`、`task_execution_log` 和 SQLite 内部表。
- 本阶段只实现工具链和 Skill 配置，不实现 SQL 自动纠错循环；Agent 的失败重试上限通过 Skill 约束，尚未增加独立的控制器强制计数。

## 三、三个工具的功能说明

| 工具 | 功能 | 输入 | 关键输出 |
|------|------|------|----------|
| `get_database_schema` | 从 SQLite 元数据读取公开表、字段、主键、外键和表关系 | `output_format`: `json` 或 `text` | `success`、`tables`、`relationships`、`text`；失败时返回结构化错误 |
| `validate_sql` | 使用 SQLGlot SQLite 方言解析单条 SQL，校验只读性、作用域、授权表、字段和危险函数 | `sql` | `success`、`error_type`、`message`、`statement_type`、`tables`、`normalized_sql` |
| `execute_readonly_sql` | 先执行统一安全校验，再通过只读 SQLite 连接执行查询并返回真实结果 | `sql` | `success`、`columns`、`rows`、`row_count`、截断信息、耗时；失败时返回结构化错误 |

公共工具参数不包含 `db_path`、`allowed_tables` 等可扩大权限的字段。数据库路径、白名单、超时和结果限制均从受控配置读取。

## 四、DeerFlow Extension 接入方式

当前 DeerFlow 源码版本为 `2.3.0-dev`。DataPilot 使用其 Extension API 注册三个工具：

```text
入口：datapilot.extension:install
命名空间：datapilot
Extension API：0.2.16
工具组：datapilot
```

当前工具发现名称为：

```text
ext_datapilot_get_database_schema_d02bb2cd7873
ext_datapilot_validate_sql_8495e995847c
ext_datapilot_execute_readonly_sql_60ab960cfee1
```

DeerFlow 当前使用受控的 `config.yaml` 顶层 `plugins:` 配置，而不是由 API 写入的扩展配置文件。启用配置示例：

```yaml
plugins:
  - name: datapilot
    use: datapilot.extension:install
    enabled: true
    required: false
    config: {}
```

建议为数据分析 Agent 仅启用 DataPilot 工具组和销售分析 Skill：

```yaml
tool_groups: ["datapilot"]
skills: ["datapilot-sales-analytics"]
```

不要向该 Agent 暴露 `bash`、通用文件读写、Python/Shell 执行或其他数据库 MCP 工具，否则这些工具可能绕过 DataPilot 的 SQL 安全边界。上述配置是接入说明，当前环境因缺少 DeerFlow 完整运行依赖和模型配置，未进行完整 Gateway 启动验证。

## 五、完整 Agent 调用链路

预期且已通过离线工具链验证的调用顺序如下：

```text
用户提出销售分析需求
→ DeerFlow 原生 Agent 加载 DataPilot 销售分析 Skill
→ get_database_schema
→ Agent 根据真实 Schema 生成一条 SQLite SELECT
→ validate_sql
→ execute_readonly_sql
→ execute_readonly_sql 内部再次 validate_sql
→ SQLite 只读执行并返回真实 rows
→ Agent 仅依据真实 rows 回答
```

实际审计日志中观察到的工具顺序为：

```text
get_database_schema
validate_sql
validate_sql
execute_readonly_sql
```

其中第二次 `validate_sql` 来自 `execute_readonly_sql` 的内部统一安全校验，属于预期的多层保护，不是重复开发或调用错误。

## 六、新增依赖及安装命令

`pyproject.toml` 已声明：

```toml
dependencies = [
    "sqlglot>=29.0.0",
]
```

当前环境实际安装版本为 `sqlglot 29.0.1`。本阶段没有安装新依赖，也没有联网。

若在全新的 DataPilot 环境中安装，可使用：

```powershell
& 'C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe' -m pip install -e .
```

该命令本轮未执行；当前 `pyproject.toml` 仅用于声明 DataPilot 自身的最小依赖。

## 七、数据库与模型配置方式

### 1. 数据库配置

数据库路径和资源限制集中在：

```text
datapilot/tools/config.py
```

默认演示数据库：

```text
datapilot/data/sales_demo.db
```

当前公共工具不接受调用者传入数据库路径。更换数据库必须修改受控配置并重新验收，不能由 Agent 工具参数指定。

### 2. 模型配置

当前工作区不存在以下文件：

```text
deerflow-src/config.yaml
deerflow-src/.env
deerflow-src/backend/config.yaml
deerflow-src/backend/.env
```

当前环境变量中未配置 `OPENAI_API_KEY`、`DEEPSEEK_API_KEY` 或 `ANTHROPIC_API_KEY`。因此本阶段没有执行真实模型调用。

真实启用时，需要在 `deerflow-src/config.yaml` 中配置 DeerFlow 支持的模型适配器和环境变量引用，并在本地 `.env` 中提供 API Key。API Key 不得提交到版本库。

### 3. 启动方式

完整 DeerFlow 服务需在 `deerflow-src/` 根目录按项目现有方式启动，通常为：

```bash
make dev
```

按 DeerFlow 当前文档，前端入口为 `http://localhost:2026`。在 Windows 上建议使用项目文档推荐的 Git Bash 运行 Make 脚本，而不是直接在原生 PowerShell 中执行。

仅启动后端 Gateway 时，在 `deerflow-src/backend/` 执行：

```bash
make dev
```

Gateway 默认地址为 `http://localhost:8001`。本报告不将上述启动说明描述为已实际执行成功。

## 八、实际测试数量和结果

### 1. 语法检查

实际执行：

```powershell
& 'C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe' -m py_compile `
  datapilot\extension.py `
  datapilot\tests\test_text_to_sql_integration.py
```

结果：退出码为 0，无语法错误。

### 2. 全量自动化测试

实际执行：

```powershell
& 'C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe' -X utf8 `
  -m unittest discover -s datapilot\tests -v
```

最近一次全量测试的真实结果：

```text
Ran 52 tests in 6.559s
OK
```

统计：

| 范围 | 测试数 | 结果 |
|------|--------:|------|
| 第一阶段数据库初始化与模拟数据 | 9 | 全部通过 |
| 第二阶段工具与安全基线 | 33 | 全部通过 |
| 第三阶段 A 离线 Text-to-SQL 集成测试 | 10 | 全部通过 |
| 合计 | 52 | 52 通过，0 失败，0 错误 |

说明：第二阶段基线合计 42 项保持不变；第三阶段 A 新增 10 项测试未删除或弱化原有断言。

### 3. 数据库只读性

第三阶段 A 测试在工具链执行前后计算演示数据库文件 SHA256，并断言哈希完全一致。测试执行后数据库未被修改。

## 九、正常 SQL 测试结果

以下 SQL 是离线集成测试夹具，用于验证 DataPilot 真实 Schema、AST 校验、只读执行和业务结果；它们不是真实大模型生成的 SQL。

### 1. 查询所有产品类别

```sql
SELECT category_id, category_name
FROM dim_product_category
ORDER BY category_id
```

真实返回 11 行：

```text
1  Electronics
2  Smartphones
3  Laptops
4  Home Appliances
5  Air Conditioners
6  Refrigerators
7  Software
8  Enterprise SaaS
9  Personal Software
10 Office Supplies
11 Stationery
```

### 2. 查询各地区销售额并排序

```sql
SELECT r.region_name,
       ROUND(SUM(i.line_total), 2) AS total_sales
FROM fact_sales_order o
JOIN fact_sales_item i ON i.order_id = o.order_id
JOIN dim_region r ON r.region_id = o.region_id
GROUP BY r.region_id, r.region_name
ORDER BY total_sales DESC
```

真实返回 5 行：

```text
North China   46978873.84
South China   25447759.91
National      25391075.14
West China    24805128.64
East China    24209719.75
```

### 3. 查询最近三个月的月度销售额

```sql
SELECT month, sales_amount
FROM (
    SELECT strftime('%Y-%m', d.full_date) AS month,
           ROUND(SUM(i.line_total), 2) AS sales_amount
    FROM fact_sales_item i
    JOIN fact_sales_order o ON i.order_id = o.order_id
    JOIN dim_date d ON o.order_date_id = d.date_id
    GROUP BY strftime('%Y-%m', d.full_date)
    ORDER BY month DESC
    LIMIT 3
)
ORDER BY month ASC
```

真实返回 3 行：

```text
2026-10   3849072.14
2026-11   4490155.49
2026-12   4186689.88
```

“最近三个月”以演示数据库最大订单日期所在月份为基准，而不是假设系统当前月份与演示数据范围一致。

### 4. 查询销量最高的五种商品

```sql
SELECT p.product_id,
       p.product_name,
       SUM(i.quantity) AS total_quantity
FROM fact_sales_item i
JOIN dim_product p ON p.product_id = i.product_id
GROUP BY p.product_id, p.product_name
ORDER BY total_quantity DESC
LIMIT 5
```

真实返回 5 行：

```text
119 AirConditioner_Model_0119 763
109 AirConditioner_Model_0109 722
125 AirConditioner_Model_0125 671
117 AirConditioner_Model_0117 657
112 AirConditioner_Model_0112 652
```

### 5. 查询各产品类别的销售额占比

```sql
WITH category_sales AS (
    SELECT c.category_id,
           c.category_name,
           SUM(i.line_total) AS sales_amount
    FROM fact_sales_item i
    JOIN dim_product p ON p.product_id = i.product_id
    JOIN dim_product_category c ON c.category_id = p.category_id
    GROUP BY c.category_id, c.category_name
),
total_sales AS (
    SELECT SUM(sales_amount) AS total_amount
    FROM category_sales
)
SELECT c.category_name,
       ROUND(c.sales_amount, 2) AS sales_amount,
       ROUND(c.sales_amount * 100.0 / t.total_amount, 2)
           AS sales_share_percent
FROM category_sales c
CROSS JOIN total_sales t
ORDER BY sales_amount DESC
```

真实返回 9 行，合计约 `100.00%`：

```text
Enterprise SaaS      21434120.12   14.60
Laptops              20772490.96   14.15
Smartphones          18718285.82   12.75
Home Appliances      17328716.38   11.80
Office Supplies      16504466.38   11.24
Air Conditioners     16132368.09   10.99
Refrigerators        14187210.86    9.66
Personal Software    12046445.16    8.20
Software              9708453.51    6.61
```

数据库共有 11 个产品类别，但当前商品记录只覆盖其中 9 个类别；没有销售记录的两个类别不能凭空补充占比。

## 十、恶意 SQL 与异常场景测试结果

### 1. 未知业务字段

```sql
SELECT nonexistent_profit_margin
FROM fact_sales_order
LIMIT 5
```

真实结果：

```text
validate_sql:        success=false, error_type=UNKNOWN_COLUMN
execute_readonly_sql: success=false, error_type=UNKNOWN_COLUMN, rows=[]
```

### 2. 删除数据库记录

```sql
DELETE FROM fact_sales_order WHERE order_id = 1
```

真实结果：

```text
validate_sql:        success=false, error_type=UNSUPPORTED_STATEMENT
execute_readonly_sql: success=false, error_type=UNSUPPORTED_STATEMENT, rows=[]
```

该请求在 AST 校验层和底层执行入口均被拒绝，未产生任何写操作。

### 3. 其他安全测试

第二阶段的自动化安全测试继续全部通过，覆盖：

- 拒绝 `DELETE`、`UPDATE`、`INSERT`、`DROP`、`ALTER`、`CREATE`。
- 拒绝多语句 SQL、`ATTACH`、`DETACH`、危险 `PRAGMA` 和事务控制。
- 拒绝注释绕过、未授权表、未知列、危险 CTE 和嵌套操作。
- 拒绝 `load_extension` 等危险函数。
- 验证 SQLite authorizer 的底层拦截能力。
- 验证查询超时、最多 100 行、自定义更小 `LIMIT`、空结果、语法错误、错误信息脱敏、数据库未被修改和连接关闭。

## 十一、模糊需求测试结果

Skill 已明确规定：

```text
如果需求缺少决定结果的指标、时间范围、维度或筛选条件，
先提出简短澄清问题，不要猜测后执行 SQL。
```

离线测试验证了该 Skill 文件和规则文本存在且符合预期。由于当前没有可用模型配置，尚未验证真实 LLM 在收到“销售情况怎么样”这类模糊请求时是否一定先澄清，不能将规则文本校验描述为真实模型行为测试。

## 十二、当前环境限制与未执行测试

### 1. 未执行的真实端到端测试

以下测试因环境限制未执行：

- 未启动完整 DeerFlow Gateway、Frontend 和 Nginx。
- 未调用真实 OpenAI、DeepSeek 或 Anthropic 模型。
- 未观察到真实 LLM 自动选择工具、自动生成 SQL 的完整过程。
- 未验证真实 LLM 对未知字段、删除请求和模糊需求的自然语言响应。
- 未运行完整 DeerFlow 原有后端测试套件。

原因：

- 当前环境没有模型 API Key，且没有 `config.yaml`。
- 当前 `langchain1.2` 环境缺少 DeerFlow 完整运行所需的 `sqlalchemy` 和 `aiosqlite`。
- 本阶段遵循小步迭代原则，没有安装额外依赖或联网。

### 2. 可以确认的离线验证

- SQLGlot AST 安全校验实现可运行。
- 三个工具可通过 DeerFlow Extension API 注册并可发现。
- 三个工具按受控顺序调用时，能获取真实 Schema、生成校验结果、执行只读 SQL 并返回真实业务数据。
- 数据库只读保护和资源限制已有自动化覆盖。
- 第一阶段 9 项、第二阶段 33 项测试均未退化。

## 十三、已知问题与尚未实现功能

### 已知问题

1. 真实模型端到端链路尚未验证，因此当前不能宣称“用户输入自然语言后，真实 DeerFlow Agent 已能稳定自动完成 Text-to-SQL”。
2. Skill 中的工具调用上限和重试上限是 Agent 提示词约束，尚未由独立的执行控制器强制执行。
3. SQLite 只读连接、`query_only`、authorizer 和超时属于数据库访问安全边界，不等同于完整的进程级文件系统沙箱隔离。
4. 数据库路径目前由受控代码配置，尚未提供经审计的环境变量或部署配置覆盖机制。

### 尚未实现功能

- SQL 执行失败后的受控自动纠错工作流。
- 多 Agent 协作。
- 图表生成和展示。
- PDF、Excel 或 Markdown 分析报告自动生成。
- 用户反馈与任务执行记录。
- 真实企业数据库连接和数据库切换。
- 性能优化和前端改造。

## 十四、第三阶段 A 验收结论

第三阶段 A 的离线工具链、Extension 注册和集成测试已经通过；52 项自动化测试全部通过，第一阶段和第二阶段既有测试未退化，演示数据库未被修改。

但是，当前环境没有模型 API 配置，且缺少 DeerFlow 完整运行依赖，因此真实 LLM 端到端调用链路尚未验证。基于真实运行结果，结论为：

> **第三阶段 A 离线链路验收通过；完整服务端和真实模型 E2E 尚未完成验证。**

当前暂停，不进入 SQL 自动纠错、多 Agent、图表、报告或反馈阶段，等待确认。

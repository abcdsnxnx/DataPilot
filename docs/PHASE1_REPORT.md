# DataPilot 第一阶段验收报告（模拟企业业务数据库）

> 验收日期：2026-12-28
> 阶段范围：仅第一阶段（数据库设计、模拟数据、验收测试），未进入第二阶段。

## 一、实际修改的文件

| 路径 | 状态 | 说明 |
|------|------|------|
| `datapilot/schema/sales_schema.sql` | 已有 | 9 张表的唯一 DDL 来源，含外键与 CHECK 约束 |
| `datapilot/data/seed_data.py` | 修改 | 修正订单金额与明细金额不一致；修正低权重类别被完全排除的问题 |
| `datapilot/data/init_db.py` | 修改 | 修正 `--db-path` 被改写为 `_clean.db` 的问题；默认路径固定；已存在时需 `--reset` |
| `datapilot/tests/test_seed_data.py` | 修改 | 新增建表辅助函数，测试初始化前先加载 `sales_schema.sql` |
| `datapilot/tests/__init__.py` | 已有 | 测试包初始化 |
| `datapilot/data/sales_demo.db` | 生成 | 本地演示数据库文件（SQLite） |
| `docs/PHASE1_REPORT.md` | 重写 | 本报告 |

DeerFlow 原有核心源码未修改。

## 二、最终数据库表数量与记录数

共 **9 张表**，实际记录数（来自最终 `datapilot/data/sales_demo.db`）：

| # | 表名 | 类型 | 记录数 |
|---|------|------|--------|
| 1 | `dim_date` | 日期维度 | 1,096 |
| 2 | `dim_product_category` | 产品类别维度 | 11 |
| 3 | `dim_product` | 产品维度 | 262 |
| 4 | `dim_region` | 地区维度 | 5 |
| 5 | `dim_customer` | 客户维度 | 2,000 |
| 6 | `sys_user` | 系统用户维度 | 3 |
| 7 | `fact_sales_order` | 订单头事实表 | 10,500 |
| 8 | `fact_sales_item` | 订单明细事实表 | 21,028 |
| 9 | `task_execution_log` | 审计日志表（预留） | 0 |

- **记录总数**：34,905 条（不含 `sqlite_sequence` 等内部表）。
- **订单数**：10,500；**订单明细数**：21,028；平均每单约 2.0 条明细。
- `PRAGMA foreign_key_check` 返回空列表，无外键违规。

## 三、ER 关系

```mermaid
erDiagram
    dim_date ||--o{ fact_sales_order : "order_date_id"
    dim_customer ||--o{ fact_sales_order : "customer_id"
    dim_region ||--o{ fact_sales_order : "region_id"
    fact_sales_order ||--|{ fact_sales_item : "order_id"
    dim_product ||--o{ fact_sales_item : "product_id"
    dim_product_category ||--o{ dim_product : "category_id"
    dim_product_category ||--o{ dim_product_category : "parent_id"
```

外键对应关系：

- `fact_sales_order.order_date_id -> dim_date.date_id`
- `fact_sales_order.customer_id -> dim_customer.customer_id`
- `fact_sales_order.region_id -> dim_region.region_id`
- `fact_sales_item.order_id -> fact_sales_order.order_id`
- `fact_sales_item.product_id -> dim_product.product_id`
- `dim_product.category_id -> dim_product_category.category_id`
- `dim_product_category.parent_id -> dim_product_category.category_id`

## 四、数据生成逻辑

- **固定种子**：`random.Random(42)`，相同代码每次生成结果一致（测试 T9 验证）。
- **固定日期范围**：2024-01-01 至 2026-12-31，共 1,096 天。
- **产品**：262 个，分布在 11 个类别中；空调为类别 5，冰箱为类别 6。
- **订单与明细**：单次遍历同时生成订单头与明细，共享同一 RNG 状态；每题 1~3 条明细，数量 1~10，单价取产品表 `unit_price`。
- **折扣与金额**：约 30% 的订单有 5%~15% 折扣；明细金额 `line_total = round(unit_price * quantity * (1 - discount_rate), 2)`；订单头 `total_amount = round(sum(line_total), 2)`，保证头与明细精确一致。
- **业务特征**：
  - 空调（类别 5）：夏季权重 4.0，冬季权重 0.3，春秋 1.0。实测夏季销量占比 0.568，冬季 0.062。
  - 冰箱（类别 6）：2025-10-01 之后/先按 `date_id > 20251001` 权重为 0.3，之前为 1.0。实测 2025-10 后日均明细数约 0.75，之前约 2.33，下降约 68%。
  - 华北（地区 1）：`date_id > 20250601` 后权重 3.0，之前 1.0。实测 2025-06 后日均订单约 4.03，之前约 1.91。

## 五、数据库初始化命令

当前机器上 `py` 启动器未注册解释器（`py -0p` 提示 No installed Pythons），因此使用实际的 Conda 环境解释器（Python 3.13.12）：

```powershell
cd "C:\Users\ZJJ\Desktop\基于 DeerFlow 二次开发 DataPilot 企业智能数据分析 Agent"
C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe datapilot\data\init_db.py --db-path datapilot\data\sales_demo.db --reset
```

行为说明：

1. 严格写入 `--db-path` 指定的路径，不再改写成 `_clean.db`。
2. 不传 `--db-path` 时，默认写入 `datapilot/data/sales_demo.db`（与当前工作目录无关）。
3. 目标数据库已存在且未传 `--reset` 时，脚本返回失败并提示使用 `--reset` 或更换路径，不会静默覆盖。
4. 传入 `--reset` 时先删除旧文件，再重新加载 Schema 并填充数据。

## 六、测试命令与实际结果

```powershell
C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe -m py_compile datapilot/data/seed_data.py datapilot/data/init_db.py datapilot/tests/test_seed_data.py
C:\Users\ZJJ\.conda\envs\langchain1.2\python.exe -m unittest discover -s datapilot/tests -v
```

实际结果（最终代码，2026-12-28）：

| 指标 | 结果 |
|------|------|
| 语法检查 | 通过 |
| 自动化测试总数 | 9 |
| 通过 | 9 |
| 失败 | 0 |
| 退出码 | 0 |
| 耗时 | 约 4.4 秒（`Ran 9 tests in 4.443s`） |

测试覆盖：

1. 数据库文件存在且大于 500KB
2. 9 张预期表全部存在
3. 外键无孤儿行
4. 无负数金额、折扣、数量
5. 订单头金额等于明细合计
6. 空调夏季销量高于冬季
7. 冰箱 2025-10 后日均销量下降
8. 华北 2025-06 后订单增长
9. 相同种子两次生成行数一致

## 七、已修复的问题

| 编号 | 问题 | 原因 | 修复 |
|------|------|------|------|
| FIX-1 | 测试报 `no such table: dim_date` | `MockDataGenerator.generate()` 只填充数据不建表，测试未加载 Schema | 测试新增 `init_test_database()`，先执行 `sales_schema.sql` 再生成数据 |
| FIX-2 | 订单头金额与明细合计不一致 | 订单头按折扣计价，明细按原价计价 | 明细按折后价计算并逐行四舍五入，订单头取明细合计 |
| FIX-3 | `--db-path` 未按指定路径生效 | 脚本自行改写为 `_clean.db` | 严格使用 `--db-path`，默认固定为 `datapilot/data/sales_demo.db` |
| FIX-4 | 重复初始化会覆盖数据库 | 无条件删除旧文件 | 已存在时默认拒绝，需显式 `--reset` |
| FIX-5 | 低权重类别被完全排除（销量为 0） | 候选过滤条件为 `weight > 0.5`，0.3 权重被过滤 | 改为 `weight > 0.0`，低权重类别按比例减少销量 |

## 八、未解决的问题与说明

- 当前 shell 的 `py` 启动器无已注册解释器，属于本机环境配置问题；已改用 Conda 环境 Python 3.13.12 完成实际运行。
- `seed_data.py` 单独运行时仍要求数据库已存在 Schema（这是设计分工，推荐使用 `init_db.py`）。
- 尚未提供 MySQL/PostgreSQL 适配（第一阶段明确只做 SQLite）。
- `task_execution_log` 仍为空表，属于第二阶段审计功能预留。

## 九、第一阶段验收结论

**通过验收，可以进入第二阶段。**

验收依据：语法检查通过；9 项自动化测试全部通过（`Ran 9 tests ... OK`，退出码 0）；最终演示库 9 张表、34,905 条记录；外键检查通过；数据库路径为 `datapilot/data/sales_demo.db`。

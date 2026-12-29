# DataPilot 销售业务指标口径

> 本文档只描述当前 SQLite 演示数据库
> `datapilot/data/sales_demo.db` 中已经存在并能由 SQL 计算出的口径。
> 本文档不定义数据库中没有的币种、利润、会员等级或因果关系指标。

## 一、事实来源与关联规则

当前公开业务表来自 `datapilot/schema/sales_schema.sql`。订单事实由两张表共同
表达：

- `fact_sales_order`：订单头，一行对应一个订单。`total_amount` 是该订单
  所有明细折后金额的合计，`discount_rate` 是该订单的统一折扣率。
- `fact_sales_item`：订单明细，一行对应一个订单中的一个商品。`quantity`
  是购买数量，`unit_price` 是商品下单时的单价，`line_total` 是该明细折后金额。

标准金额计算关系为：

```text
line_total = ROUND(unit_price * quantity * (1 - discount_rate), 2)
fact_sales_order.total_amount = ROUND(SUM(对应明细 line_total), 2)
订单折扣金额 = ROUND(SUM(total_amount * discount_rate / (1 - discount_rate)), 2)
```

其中 `discount_rate` 是 `0` 至 `0.15` 的小数比例（例如 `0.10` 表示九折），
不是百分数；由折后金额反推原价与折后价差额时不能直接乘以 `discount_rate`，
也不能再除以 `100`。

维度关联统一使用 Schema 声明的主外键：

```text
fact_sales_order.order_date_id -> dim_date.date_id
fact_sales_order.customer_id   -> dim_customer.customer_id
fact_sales_order.region_id     -> dim_region.region_id
fact_sales_item.order_id       -> fact_sales_order.order_id
fact_sales_item.product_id     -> dim_product.product_id
dim_product.category_id        -> dim_product_category.category_id
```

### 一对多 JOIN 防重复规则

`fact_sales_order` 与 `fact_sales_item` 是一对多关系。订单头的一行在 JOIN
明细后会被复制到多条结果行，因此：

1. 只按订单计算总销售额时，直接使用
   `SUM(fact_sales_order.total_amount)`。
2. 按产品、产品类别、地区或时间分析销售额时，使用
   `SUM(fact_sales_item.line_total)`。
3. 已经 JOIN `fact_sales_item` 后，**不得**直接累加
   `fact_sales_order.total_amount`，否则同一订单金额会被重复计算。
4. 类似地，已经 JOIN 明细后的订单数必须写成
   `COUNT(DISTINCT fact_sales_order.order_id)`，不能使用 `COUNT(*)`。

## 二、核心指标定义

### 1. 总销售额

整单总销售额：

```sql
SELECT ROUND(SUM(total_amount), 2) AS total_sales
FROM fact_sales_order;
```

按商品、类别、地区等明细维度汇总时：

```sql
SELECT ROUND(SUM(line_total), 2) AS total_sales
FROM fact_sales_item;
```

当前演示库只读核对结果：

```text
订单头口径总销售额：146,832,557.28
订单明细口径总销售额：146,832,557.28
```

两种口径一致，是因为初始化脚本按订单明细的 `line_total` 合计生成订单头
`total_amount`。新数据仍必须遵守上述防重复 JOIN 规则。

### 2. 商品销售额

商品销售额定义为对应商品全部订单明细的折后金额合计：

```sql
SELECT
    p.product_id,
    p.product_name,
    ROUND(SUM(i.line_total), 2) AS sales_amount
FROM fact_sales_item AS i
JOIN dim_product AS p ON p.product_id = i.product_id
GROUP BY p.product_id, p.product_name;
```

注意：商品表和订单明细是一对多关系，不能通过商品表直接汇总订单头金额。

### 3. 地区销售额

地区销售额有两种等价写法。若只使用订单头，可以写：

```sql
SELECT
    r.region_id,
    r.region_name,
    ROUND(SUM(o.total_amount), 2) AS sales_amount
FROM fact_sales_order AS o
JOIN dim_region AS r ON r.region_id = o.region_id
GROUP BY r.region_id, r.region_name;
```

若查询同时包含订单明细或商品维度，则改用：

```sql
SELECT
    r.region_id,
    r.region_name,
    ROUND(SUM(i.line_total), 2) AS sales_amount
FROM fact_sales_item AS i
JOIN fact_sales_order AS o ON o.order_id = i.order_id
JOIN dim_region AS r ON r.region_id = o.region_id
GROUP BY r.region_id, r.region_name;
```

当前演示库只读核对结果：

| region_name | sales_amount | order_count |
|---|---:|---:|
| North China | 46,978,873.84 | 3,320 |
| South China | 25,447,759.91 | 1,838 |
| National | 25,391,075.14 | 1,813 |
| West China | 24,805,128.64 | 1,776 |
| East China | 24,209,719.75 | 1,753 |

`National` 是数据库中的真实 `region_name` 值。仅凭名称不能断定它代表
“全国性业务”，除非业务数据字典另有说明；Agent 不应自行补充业务含义。

### 4. 销售数量

销售数量定义为订单明细中的商品数量合计：

```sql
SELECT SUM(quantity) AS sales_quantity
FROM fact_sales_item;
```

按商品或类别统计时使用相同的 `SUM(fact_sales_item.quantity)`，不要使用
订单数或明细行数代替销量。

当前演示库只读核对结果：

```text
总销售数量：115,134
订单明细行数：21,028
```

订单数量、订单明细数量和销售数量是三个不同指标，不能混用。

### 5. 订单数量

没有 JOIN 订单明细时：

```sql
SELECT COUNT(*) AS order_count
FROM fact_sales_order;
```

JOIN 订单明细后必须去重：

```sql
SELECT COUNT(DISTINCT o.order_id) AS order_count
FROM fact_sales_order AS o
JOIN fact_sales_item AS i ON i.order_id = o.order_id;
```

当前演示库只读核对结果：

```text
订单数量：10,500
```

### 6. 平均订单金额

平均订单金额定义为订单头金额的平均值，而不是明细行金额平均值：

```sql
SELECT ROUND(AVG(total_amount), 2) AS average_order_amount
FROM fact_sales_order;
```

如果查询已经 JOIN 订单明细，应按订单去重后再计算，避免明细行数改变权重：

```sql
WITH order_amounts AS (
    SELECT
        o.order_id,
        MAX(o.total_amount) AS total_amount
    FROM fact_sales_order AS o
    JOIN fact_sales_item AS i ON i.order_id = o.order_id
    GROUP BY o.order_id
)
SELECT ROUND(AVG(total_amount), 2) AS average_order_amount
FROM order_amounts;
```

当前演示库只读核对结果：

```text
平均订单金额：13,984.05
```

### 7. 时间范围

业务日期使用 `dim_date.full_date`，订单通过
`fact_sales_order.order_date_id = dim_date.date_id` 关联。

- 月标识推荐使用 `strftime('%Y-%m', full_date)` 或
  `substr(full_date, 1, 7)`。
- 当前演示库订单实际覆盖日期为 `2024-01-01` 至 `2026-12-31`。
- “最近三个月”必须以**实际订单关联到的最大日期**为基准，不能直接假设
  系统当前日期，也不能只从 `dim_date` 全表取最大值，因为维度表可能包含
  尚未发生订单的未来日期。

“最近三个月”的基准查询：

```sql
WITH latest AS (
    SELECT MAX(d.full_date) AS max_order_date
    FROM fact_sales_order AS o
    JOIN dim_date AS d ON d.date_id = o.order_date_id
)
SELECT o.order_id, o.total_amount
FROM fact_sales_order AS o
JOIN dim_date AS d ON d.date_id = o.order_date_id
CROSS JOIN latest
WHERE d.full_date >= date(
    latest.max_order_date,
    'start of month',
    '-2 months'
)
  AND d.full_date <= latest.max_order_date;
```

这里必须先回到最大订单日期所在月份的第一天，再向前推两个月。若直接写
`date(latest.max_order_date, '-2 months')`，在最大日期为 `2026-12-31` 时
只会得到 `2026-10-31`，从而漏掉 2026 年 10 月的大部分订单。

当前演示库实际基准日与最近三月结果：

```text
最大订单日期：2026-12-31
最近三个自然月：2026-10、2026-11、2026-12
2026-10 销售额：3,849,072.14
2026-11 销售额：4,490,155.49
2026-12 销售额：4,186,689.88
```

如果业务问题要求“连续自然月”且某月没有订单，直接对事实表分组可能缺失
该月。需要在回答中说明数据覆盖情况，不能擅自把空月补成零或用其他月份代替。

## 三、订单状态与币种

- Schema 允许 `Pending`、`Shipped`、`Completed`、`Cancelled`。
- 当前演示库只读核对显示全部 10,500 条订单均为 `Completed`。
- 当前 Schema 和初始化数据没有声明金额币种。Agent 不得自行写“人民币”、
  “美元”或 `¥`、`$` 等单位；如用户询问币种，应说明数据库未提供该信息。
- 当前阶段没有明确的取消订单排除规则。若用户需要按状态筛选，应在 SQL 中
  显式写出条件，并在答案中说明筛选口径。

## 四、趋势和占比的业务口径

### 1. 趋势

趋势分析按时间分组，至少应明确：

- 指标：销售额、销量或订单数中的哪一个；
- 粒度：日、月、季度或年；
- 时间范围及起止边界；
- 是否存在缺失月份；
- 比较的是绝对变化还是环比/同比百分比。

例如月度销售额的标准表达为：

```sql
SELECT
    substr(d.full_date, 1, 7) AS month_key,
    ROUND(SUM(i.line_total), 2) AS sales_amount
FROM fact_sales_item AS i
JOIN fact_sales_order AS o ON o.order_id = i.order_id
JOIN dim_date AS d ON d.date_id = o.order_date_id
GROUP BY substr(d.full_date, 1, 7)
ORDER BY month_key;
```

`GROUP BY` 中重复使用时间表达式，而不是只写可能和
`dim_date.month` 冲突的短别名，可以减少歧义。

### 2. 占比

占比的分母必须是同一时间范围、同一筛选条件下的相同指标总额。类别销售额
占比示例：

```sql
WITH category_sales AS (
    SELECT
        c.category_id,
        c.category_name,
        SUM(i.line_total) AS sales_amount
    FROM fact_sales_item AS i
    JOIN dim_product AS p ON p.product_id = i.product_id
    JOIN dim_product_category AS c ON c.category_id = p.category_id
    GROUP BY c.category_id, c.category_name
),
total_sales AS (
    SELECT SUM(sales_amount) AS total_amount
    FROM category_sales
)
SELECT
    c.category_name,
    ROUND(c.sales_amount, 2) AS sales_amount,
    ROUND(c.sales_amount * 100.0 / t.total_amount, 2) AS share_percent
FROM category_sales AS c
CROSS JOIN total_sales AS t
ORDER BY sales_amount DESC;
```

产品类别存在 `parent_id` 层级。层级汇总前必须确认用户要求的是叶子类别、
某一层级还是全体类别；不能未经说明把父类别和子类别重复相加。

## 五、事实与推测的边界

- 由真实查询结果直接得到的数值、排序、时间范围、占比和变化属于数据事实。
- “某类别下降是因为市场竞争”“某地区增长是因为渠道扩张”等因果解释，如果
  数据库中没有相关证据，必须明确标注为“推测”或“假设”。
- 查询结果为空只表示当前筛选条件下没有记录，不等同于全局没有销售。
- 结果被行数、字段长度或序列化大小限制截断时，不能把部分结果描述为完整
  总体。
- 单次查询的数值只能用于该查询定义的范围，不能外推到数据库未覆盖的月份、
  地区或其他业务线。


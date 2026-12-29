-- ================================================================
-- DataPilot Simulation Database Schema (v1.0)
-- Description: Enterprise Sales Data Model for AI Agent Development
-- ================================================================

-- 1. Dimension Table: Date
CREATE TABLE IF NOT EXISTS dim_date (
    date_id       INTEGER PRIMARY KEY,
    full_date     DATE NOT NULL UNIQUE,
    year          INTEGER NOT NULL,
    month         INTEGER NOT NULL,
    day           INTEGER NOT NULL,
    quarter       INTEGER NOT NULL,
    day_of_week   INTEGER NOT NULL CHECK(day_of_week BETWEEN 1 AND 7),
    is_holiday    INTEGER DEFAULT 0 CHECK(is_holiday IN (0, 1)),
    season        TEXT    CHECK(season IN ('Spring', 'Summer', 'Autumn', 'Winter'))
);

-- 2. Dimension Table: Product Category
CREATE TABLE IF NOT EXISTS dim_product_category (
    category_id   INTEGER PRIMARY KEY,
    parent_id     INTEGER REFERENCES dim_product_category(category_id),
    category_name TEXT NOT NULL,
    level         INTEGER NOT NULL CHECK(level BETWEEN 1 AND 3)
);

-- 3. Dimension Table: Product
CREATE TABLE IF NOT EXISTS dim_product (
    product_id   INTEGER PRIMARY KEY,
    product_name TEXT NOT NULL,
    category_id  INTEGER NOT NULL REFERENCES dim_product_category(category_id),
    brand        TEXT,
    unit_cost    DECIMAL(10, 2) NOT NULL,
    unit_price   DECIMAL(10, 2) NOT NULL
);

-- 4. Dimension Table: Region
CREATE TABLE IF NOT EXISTS dim_region (
    region_id  INTEGER PRIMARY KEY,
    region_name TEXT NOT NULL,
    province   TEXT NOT NULL,
    city       TEXT NOT NULL,
    level      TEXT    NOT NULL CHECK(level IN ('National', 'Province', 'City'))
);

-- 5. Dimension Table: Customer
CREATE TABLE IF NOT EXISTS dim_customer (
    customer_id   INTEGER PRIMARY KEY,
    customer_name TEXT NOT NULL,
    segment       TEXT    NOT NULL CHECK(segment IN ('Enterprise', 'SME', 'Retail')),
    registered_date DATE,
    status        TEXT    NOT NULL CHECK(status IN ('Active', 'Inactive'))
);

-- 6. Dimension Table: User (Internal System Users)
CREATE TABLE IF NOT EXISTS sys_user (
    user_id      INTEGER PRIMARY KEY,
    username     TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    role         TEXT    NOT NULL CHECK(role IN ('admin', 'analyst', 'viewer')),
    email        TEXT,
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 7. Fact Table: Order Header
CREATE TABLE IF NOT EXISTS fact_sales_order (
    order_id      INTEGER PRIMARY KEY,
    order_date_id INTEGER NOT NULL REFERENCES dim_date(date_id),
    customer_id   INTEGER NOT NULL REFERENCES dim_customer(customer_id),
    region_id     INTEGER NOT NULL REFERENCES dim_region(region_id),
    total_amount  DECIMAL(12, 2) NOT NULL,
    discount_rate DECIMAL(5, 2) DEFAULT 0.00,
    status        TEXT    NOT NULL CHECK(status IN ('Pending', 'Shipped', 'Completed', 'Cancelled'))
);

-- 8. Fact Table: Order Line Items
CREATE TABLE IF NOT EXISTS fact_sales_item (
    item_id       INTEGER PRIMARY KEY,
    order_id      INTEGER NOT NULL REFERENCES fact_sales_order(order_id),
    product_id    INTEGER NOT NULL REFERENCES dim_product(product_id),
    quantity      INTEGER NOT NULL CHECK(quantity > 0),
    unit_price    DECIMAL(10, 2) NOT NULL,
    line_total    DECIMAL(12, 2) NOT NULL
);

-- 9. Audit Table: Task Execution Log (For Monitoring Tool Usage)
CREATE TABLE IF NOT EXISTS task_execution_log (
    execution_id   INTEGER PRIMARY KEY,
    user_id        INTEGER REFERENCES sys_user(user_id),
    thread_id      TEXT NOT NULL,
    sql_query      TEXT,
    status         TEXT    NOT NULL CHECK(status IN ('Success', 'Failed', 'Timeout')),
    row_count      INTEGER DEFAULT 0,
    duration_ms    DECIMAL(8, 2),
    error_message  TEXT,
    executed_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

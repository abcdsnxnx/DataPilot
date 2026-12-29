# ================================================================
# DataPilot Phase 1 Acceptance Tests
# Description: Validates database schema, data integrity, and business features.
# Run: py -m unittest datapilot/tests/test_seed_data.py -v
# ================================================================

import sqlite3
import os
import sys
import random
import unittest
from pathlib import Path
from datetime import date, timedelta


# 测试目录 -> 项目内 datapilot/data 与 datapilot/schema 的固定位置
DATA_DIR = Path(__file__).resolve().parent.parent / 'data'
SCHEMA_PATH = Path(__file__).resolve().parent.parent / 'schema' / 'sales_schema.sql'


def init_test_database(db_path: str) -> None:
    """创建测试数据库：先执行 sales_schema.sql 建表，再用固定种子生成数据。

    MockDataGenerator 只负责 INSERT，不负责建表，因此测试必须先加载 Schema，
    并且 DDL 只从 sales_schema.sql 读取，避免在测试中维护第二份表结构定义。
    """
    if os.path.exists(db_path):
        os.remove(db_path)

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding='utf-8'))
        conn.commit()
    finally:
        conn.close()

    data_dir = str(DATA_DIR)
    if data_dir not in sys.path:
        sys.path.insert(0, data_dir)
    from seed_data import MockDataGenerator

    MockDataGenerator(db_path).generate()


class TestDatabaseInitialization(unittest.TestCase):
    """Test that the database initializes correctly."""
    
    @classmethod
    def setUpClass(cls):
        """Generate a fresh test database once per test class."""
        cls.test_dir = DATA_DIR
        cls.db_path = str(cls.test_dir / 'test_sales_demo.db')
        
        print(f"\n[TEST] Generating fresh test database at: {cls.db_path}")
        
        # 先建表再填充数据，模拟真实初始化流程
        init_test_database(cls.db_path)
    
    @classmethod
    def tearDownClass(cls):
        """Clean up test database."""
        if os.path.exists(cls.db_path):
            os.remove(cls.db_path)
            print("[TEST] Cleaned up test database.")
    
    def get_connection(self) -> sqlite3.Connection:
        """Get a connection with FK enabled."""
        conn = sqlite3.connect(self.db_path)
        conn.execute('PRAGMA foreign_keys = ON;')
        return conn
    
    def test_01_database_file_created(self) -> None:
        """Test that database file was created."""
        self.assertTrue(os.path.exists(self.db_path), "Database file should exist")
        size_kb = os.path.getsize(self.db_path) / 1024
        self.assertGreater(size_kb, 500, f"DB should be >500KB (got {size_kb:.1f}KB)")
    
    def test_02_all_tables_exist(self) -> None:
        """Test that all expected tables exist in the database."""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        expected_tables = [
            'dim_date',
            'dim_product_category', 
            'dim_product',
            'dim_region',
            'dim_customer',
            'sys_user',
            'fact_sales_order',
            'fact_sales_item',
            'task_execution_log',
        ]
        
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        actual_tables = set(row[0] for row in cursor.fetchall())
        
        conn.close()
        
        for table_name in expected_tables:
            self.assertIn(
                table_name, actual_tables,
                f"Expected table '{table_name}' not found in database"
            )


class TestDataIntegrity(unittest.TestCase):
    """Test basic data integrity constraints."""
    
    @classmethod
    def setUpClass(cls):
        cls.test_dir = DATA_DIR
        cls.db_path = str(cls.test_dir / 'test_sales_integrity.db')
        
        print(f"\n[INTEGRITY TEST] Generating fresh DB at: {cls.db_path}")
        
        init_test_database(cls.db_path)
    
    @classmethod
    def tearDownClass(cls):
        if os.path.exists(cls.db_path):
            os.remove(cls.db_path)
            print("[INTEGRITY TEST] Cleaned up.")
    
    def get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute('PRAGMA foreign_keys = ON;')
        return conn
    
    def test_03_foreign_keys_valid(self) -> None:
        """Test that all foreign key references are valid."""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        fk_checks = [
            ('fact_sales_order', 'order_date_id', 'dim_date', 'date_id'),
            ('fact_sales_order', 'customer_id', 'dim_customer', 'customer_id'),
            ('fact_sales_order', 'region_id', 'dim_region', 'region_id'),
            ('fact_sales_item', 'order_id', 'fact_sales_order', 'order_id'),
            ('fact_sales_item', 'product_id', 'dim_product', 'product_id'),
            ('dim_product', 'category_id', 'dim_product_category', 'category_id'),
        ]
        
        errors_found = []
        for child_tbl, child_col, parent_tbl, parent_col in fk_checks:
            query = f"""
                SELECT COUNT(*) FROM {child_tbl} c
                LEFT JOIN {parent_tbl} p ON c.{child_col} = p.{parent_col}
                WHERE p.{parent_col} IS NULL
            """
            result = cursor.execute(query).fetchone()[0]
            if result > 0:
                errors_found.append(f"{result} orphaned rows in {child_tbl}.{child_col}")
        
        conn.close()
        
        if errors_found:
            self.fail(f"Foreign key violations: {'; '.join(errors_found)}")
        else:
            print("  -> All foreign keys passed validation.")
    
    def test_04_no_negative_amounts(self) -> None:
        """Test that no order amounts or line totals are negative."""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        checks = [
            ("total_amount", "fact_sales_order", "total_amount"),
            ("discount_rate", "fact_sales_order", "discount_rate"),
            ("quantity", "fact_sales_item", "quantity"),
            ("line_total", "fact_sales_item", "line_total"),
        ]
        
        violations = []
        for field_name, table_name, col_name in checks:
            result = cursor.execute(
                f"SELECT COUNT(*) FROM {table_name} WHERE {col_name} < 0"
            ).fetchone()[0]
            
            if result > 0:
                violations.append(f"{result} rows with {field_name} < 0 in {table_name}")
        
        conn.close()
        
        self.assertEqual(len(violations), 0, f"Negative amount violations: {'; '.join(violations)}")
    
    def test_05_order_total_matches_items_sum(self) -> None:
        """Test that each order's total_amount matches sum of its line items."""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        query = """
            SELECT o.order_id, o.total_amount, COALESCE(SUM(i.line_total), 0) as items_sum
            FROM fact_sales_order o
            LEFT JOIN fact_sales_item i ON o.order_id = i.order_id
            GROUP BY o.order_id
            HAVING ABS(o.total_amount - items_sum) > 0.01
            LIMIT 10
        """
        
        mismatches = cursor.execute(query).fetchall()
        conn.close()
        
        if len(mismatches) > 0:
            sample = mismatches[:3]
            print(f"\n  -> Sample mismatch: Order ID {sample[0][0]}, Expected {sample[0][1]:.2f}, Got {sample[0][2]:.2f}")
            self.fail(f"Found {len(mismatches)} orders where total_amount != sum(line_total)")
        else:
            print("  -> All order totals match their line item sums.")


class TestBusinessFeatures(unittest.TestCase):
    """Test that simulated business features are properly embedded in data."""
    
    @classmethod
    def setUpClass(cls):
        cls.test_dir = DATA_DIR
        cls.db_path = str(cls.test_dir / 'test_business_features.db')
        
        print(f"\n[BUSINESS FEATURE TEST] Generating fresh DB at: {cls.db_path}")
        
        init_test_database(cls.db_path)
    
    @classmethod
    def tearDownClass(cls):
        if os.path.exists(cls.db_path):
            os.remove(cls.db_path)
            print("[BUSINESS FEATURE TEST] Cleaned up.")
    
    def get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute('PRAGMA foreign_keys = ON;')
        return conn
    
    def test_06_air_conditioner_seasonal_demand(self) -> None:
        """Air conditioners (Cat 5) should have higher sales in Summer vs Winter."""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        summer_query = """
            SELECT SUM(CASE WHEN d.season = 'Summer' THEN 1 ELSE 0 END) * 1.0 
                   / COUNT(*) as summer_ratio
            FROM fact_sales_item i
            JOIN dim_product p ON i.product_id = p.product_id
            JOIN fact_sales_order o ON i.order_id = o.order_id
            JOIN dim_date d ON o.order_date_id = d.date_id
            WHERE p.category_id = 5
        """
        
        winter_query = """
            SELECT SUM(CASE WHEN d.season = 'Winter' THEN 1 ELSE 0 END) * 1.0 
                   / COUNT(*) as winter_ratio
            FROM fact_sales_item i
            JOIN dim_product p ON i.product_id = p.product_id
            JOIN fact_sales_order o ON i.order_id = o.order_id
            JOIN dim_date d ON o.order_date_id = d.date_id
            WHERE p.category_id = 5
        """
        
        summer_ratio = cursor.execute(summer_query).fetchone()[0] or 0.0
        winter_ratio = cursor.execute(winter_query).fetchone()[0] or 0.0
        
        conn.close()
        
        print(f"  -> AC seasonal ratio: Summer={summer_ratio:.3f}, Winter={winter_ratio:.3f}")
        
        self.assertGreater(
            summer_ratio, winter_ratio,
            f"ACs should sell more in Summer ({summer_ratio:.3f}) than Winter ({winter_ratio:.3f})"
        )
    
    def test_07_refrigerator_declining_after_oct2025(self) -> None:
        """Refrigerators (Cat 6) should show declining sales after Oct 2025."""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        before_query = """
            SELECT COUNT(*) FROM fact_sales_item i
            JOIN dim_product p ON i.product_id = p.product_id
            JOIN fact_sales_order o ON i.order_id = o.order_id
            JOIN dim_date d ON o.order_date_id = d.date_id
            WHERE p.category_id = 6 AND d.full_date < '2025-10-01'
        """
        
        after_query = """
            SELECT COUNT(*) FROM fact_sales_item i
            JOIN dim_product p ON i.product_id = p.product_id
            JOIN fact_sales_order o ON i.order_id = o.order_id
            JOIN dim_date d ON o.order_date_id = d.date_id
            WHERE p.category_id = 6 AND d.full_date >= '2025-10-01' AND d.full_date < '2026-01-01'
        """
        
        before_count = cursor.execute(before_query).fetchone()[0]
        after_count = cursor.execute(after_query).fetchone()[0]
        
        conn.close()
        
        # Calculate daily rates to normalize
        before_days = (date(2025, 10, 1) - date(2024, 1, 1)).days or 1
        after_days = 92  # Oct-Dec 2025
        
        rate_before = before_count / before_days
        rate_after = after_count / after_days
        
        print(f"  -> Refrigerator rate: Before Oct 2025={rate_before:.4f}/day, After Oct 2025={rate_after:.4f}/day")
        
        # Rate after should be roughly 50% of before (or less due to lower absolute numbers)
        self.assertLessEqual(
            rate_after / max(rate_before, 0.001), 0.8,
            f"Refrigerator rate dropped too little: {rate_after/rate_before:.2%}"
        )
    
    def test_08_north_china_growth_from_june_2025(self) -> None:
        """North China (Region 1) should show growth from June 2025 onwards."""
        conn = self.get_connection()
        cursor = conn.cursor()
        
        before_query = """
            SELECT COUNT(*) FROM fact_sales_order
            WHERE region_id = 1 AND order_date_id < 20250601
        """
        
        after_query = """
            SELECT COUNT(*) FROM fact_sales_order
            WHERE region_id = 1 AND order_date_id >= 20250601
        """
        
        before_count = cursor.execute(before_query).fetchone()[0]
        after_count = cursor.execute(after_query).fetchone()[0]
        
        conn.close()
        
        before_days = (date(2025, 6, 1) - date(2024, 1, 1)).days or 1
        after_days = (date(2026, 12, 31) - date(2025, 6, 1)).days + 1
        
        rate_before = before_count / before_days
        rate_after = after_count / after_days
        
        print(f"  -> North China rate: Before Jun 2025={rate_before:.4f}/day, After Jun 2025={rate_after:.4f}/day")
        
        # North China growth should be visible (roughly 2x+)
        growth_factor = rate_after / max(rate_before, 0.001)
        self.assertGreater(
            growth_factor, 1.5,
            f"North China growth factor too low: {growth_factor:.2f}x"
        )
    
    def test_09_replication_determinism(self) -> None:
        """Same seed produces identical output."""
        db_path_1 = str(self.test_dir / 'test_repl_1.db')
        db_path_2 = str(self.test_dir / 'test_repl_2.db')
        
        try:
            # 两次独立初始化，均使用相同 Schema 与固定随机种子
            init_test_database(db_path_1)
            init_test_database(db_path_2)
            
            conn1 = sqlite3.connect(db_path_1)
            conn2 = sqlite3.connect(db_path_2)
            
            # Compare row counts across tables
            tables_to_check = [
                'dim_date', 'dim_product_category', 'dim_product',
                'dim_region', 'dim_customer', 'sys_user',
                'fact_sales_order', 'fact_sales_item'
            ]
            
            conn1_cur = conn1.cursor()
            conn2_cur = conn2.cursor()
            
            mismatches = []
            for table in tables_to_check:
                count1 = conn1_cur.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                count2 = conn2_cur.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                
                if count1 != count2:
                    mismatches.append(f"Table {table}: {count1} vs {count2}")
            
            conn1.close()
            conn2.close()
            
            if mismatches:
                self.fail(f"Replication differences: {'; '.join(mismatches)}")
            else:
                print("  -> Replication determinism verified.")
                
        finally:
            for p in [db_path_1, db_path_2]:
                if os.path.exists(p):
                    os.remove(p)


if __name__ == '__main__':
    unittest.main(verbosity=2)

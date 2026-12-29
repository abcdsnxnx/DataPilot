# ================================================================
# DataPilot Simulation Database Seeder (v4.1 - FINAL)
# Description: Generates deterministic mock sales data with distinct business features.
# All fact records are generated in a single pass for RNG consistency.
# Run: py datapilot/data/seed_data.py --db-path <path>
# ================================================================

import sqlite3
import random
import datetime
import argparse
from pathlib import Path


class MockDataGenerator:
    """Generates reproducible mock sales data with embedded business features."""
    
    def __init__(self, db_path: str):
        # Fixed seed ensures reproducibility across runs
        self.rng = random.Random(42)
        self.db_path = db_path
        self.start_date = datetime.date(2024, 1, 1)
        self.end_date = datetime.date(2026, 12, 31)
        self.total_days = (self.end_date - self.start_date).days + 1

    def connect(self, enable_fk: bool = False) -> sqlite3.Connection:
        """Create a SQLite connection with optional FK enforcement."""
        conn = sqlite3.connect(self.db_path)
        if enable_fk:
            conn.execute('PRAGMA foreign_keys = ON;')
        return conn

    def generate(self) -> dict:
        """
        Generate all mock data in one continuous transaction.
        
        Returns a summary dict of row counts per table.
        """
        conn = self.connect(enable_fk=False)
        cursor = conn.cursor()
        
        summary: dict[str, int] = {}
        
        print("Step 1/7: Generating dim_date...")
        self._seed_dates(cursor)
        summary['dim_date'] = len(range((self.end_date - self.start_date).days + 1))
        
        print("Step 2/7: Generating dim_product_category...")
        self._seed_categories(cursor)
        summary['dim_product_category'] = cursor.execute(
            "SELECT COUNT(*) FROM dim_product_category"
        ).fetchone()[0]
        
        print("Step 3/7: Generating dim_product...")
        products = self._seed_products(cursor)
        summary['dim_product'] = len(products)
        
        print("Step 4/7: Generating dim_region...")
        self._seed_regions(cursor)
        summary['dim_region'] = cursor.execute(
            "SELECT COUNT(*) FROM dim_region"
        ).fetchone()[0]
        
        print("Step 5/7: Generating dim_customer...")
        self._seed_customers(cursor)
        summary['dim_customer'] = cursor.execute(
            "SELECT COUNT(*) FROM dim_customer"
        ).fetchone()[0]
        
        print("Step 6/7: Generating sys_user...")
        self._seed_users(cursor)
        summary['sys_user'] = cursor.execute(
            "SELECT COUNT(*) FROM sys_user"
        ).fetchone()[0]
        
        # Enable FK constraints before inserting fact tables
        cursor.execute('PRAGMA foreign_keys = ON;')
        
        print("Step 7/7: Generating fact_sales_order and fact_sales_item...")
        orders, items_list = self._seed_fact_records(cursor)
        
        cursor.executemany("""
            INSERT INTO fact_sales_order 
            (order_id, order_date_id, customer_id, region_id, total_amount, discount_rate, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, orders)
        
        # FIXED: Removed item_id and default placeholder to fix SQLite syntax error.
        # SQLite will automatically assign integer primary keys.
        cursor.executemany("""
            INSERT INTO fact_sales_item 
            (order_id, product_id, quantity, unit_price, line_total)
            VALUES (?, ?, ?, ?, ?)
        """, items_list)
        
        summary['fact_sales_order'] = len(orders)
        summary['fact_sales_item'] = len(items_list)
        
        conn.commit()
        conn.close()
        
        # Print summary
        print()
        print("=" * 60)
        print("Database generation complete.")
        print("=" * 60)
        print(f"{'Table':<35} {'Row Count':>10}")
        print("-" * 60)
        for tbl, cnt in summary.items():
            print(f"{tbl:<35} {cnt:>10,}")
        print("-" * 60)
        total = sum(summary.values())
        print(f"{'TOTAL':<35} {total:>10,}")
        print("=" * 60)
        
        # Verify file size
        with open(self.db_path, 'rb') as f:
            size_kb = len(f.read()) / 1024
        print(f"\nDatabase saved at: {self.db_path} ({size_kb:.1f} KB)")
        
        return summary

    # --- Dimension Seeding Methods ---
    
    def _seed_dates(self, cursor: sqlite3.Cursor) -> None:
        current = self.start_date
        while current <= self.end_date:
            date_id = int(current.strftime('%Y%m%d'))
            iso_weekday = current.weekday() + 1  # 1=Monday, 7=Sunday
            
            season = ''
            month = current.month
            if month in [3, 4, 5]: season = 'Spring'
            elif month in [6, 7, 8]: season = 'Summer'
            elif month in [9, 10, 11]: season = 'Autumn'
            else: season = 'Winter'

            cursor.execute("""
                INSERT OR REPLACE INTO dim_date 
                (date_id, full_date, year, month, day, quarter, day_of_week, is_holiday, season)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                date_id, current.isoformat(), current.year, month, current.day,
                (current.month - 1) // 3 + 1, iso_weekday,
                int(current.month == 1 and current.day == 1),
                season
            ))
            current += datetime.timedelta(days=1)

    def _seed_categories(self, cursor: sqlite3.Cursor) -> None:
        cats = [
            ('Electronics', None, 1),
            ('Smartphones', 1, 2),
            ('Laptops', 1, 2),
            ('Home Appliances', None, 1),
            ('Air Conditioners', 4, 2),
            ('Refrigerators', 4, 2),
            ('Software', None, 1),
            ('Enterprise SaaS', 6, 2),
            ('Personal Software', 6, 2),
            ('Office Supplies', None, 1),
            ('Stationery', 9, 2),
        ]
        for cat_name, parent_id, level in cats:
            cursor.execute("""
                INSERT OR IGNORE INTO dim_product_category 
                (parent_id, category_name, level) VALUES (?, ?, ?)
            """, (parent_id, cat_name, level))

    def _seed_products(self, cursor: sqlite3.Cursor) -> list[dict]:
        brands = ['TechCorp', 'GlobalGadgets', 'FutureSoft', 'PrimeHome']
        products = []
        
        cat_map = {
            2: 'Smartphone', 3: 'Laptop', 5: 'AirConditioner', 6: 'Refrigerator',
            7: 'EnterpriseSaaS', 8: 'PersonalSoftware', 10: 'Notebook'
        }

        p_id = 1
        for cat_id in range(2, 11):
            num_products = self.rng.randint(15, 40)
            for _ in range(num_products):
                brand = self.rng.choice(brands)
                product_type = cat_map.get(cat_id, 'Product')
                name = f"{product_type}_Model_{p_id:04d}"
                cost = round(self.rng.uniform(50, 2000), 2)
                
                products.append({
                    'id': p_id,
                    'name': name,
                    'category_id': cat_id,
                    'brand': brand,
                    'cost': cost,
                    'price': round(cost * self.rng.uniform(1.2, 1.5), 2)
                })
                p_id += 1

        for p in products:
            cursor.execute("""
                INSERT OR IGNORE INTO dim_product 
                (product_id, product_name, category_id, brand, unit_cost, unit_price)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                p['id'], p['name'], p['category_id'],
                p['brand'], p['cost'], p['price']
            ))

        return products

    def _seed_regions(self, cursor: sqlite3.Cursor) -> None:
        regions_data = [
            ('North China', 'Beijing', 'Beijing', 'City'),
            ('South China', 'Guangzhou', 'Guangdong', 'Province'),
            ('East China', 'Shanghai', 'Shanghai', 'City'),
            ('West China', 'Chengdu', 'Sichuan', 'Province'),
            ('National', 'Nationwide', 'Multi', 'National'),
        ]
        for idx, (rname, prov, city, level) in enumerate(regions_data, start=1):
            cursor.execute("""
                INSERT OR IGNORE INTO dim_region 
                (region_id, region_name, province, city, level) VALUES (?, ?, ?, ?, ?)
            """, (idx, rname, prov, city, level))

    def _seed_customers(self, cursor: sqlite3.Cursor) -> None:
        segments = ['Enterprise', 'SME', 'Retail']
        statuses = ['Active', 'Inactive']
        for i in range(1, 2001):
            seg = self.rng.choice(segments)
            status = self.rng.choices(statuses, weights=[90, 10])[0]
            reg_date = self.start_date + datetime.timedelta(days=self.rng.randint(0, self.total_days - 1))
            cursor.execute("""
                INSERT OR IGNORE INTO dim_customer 
                (customer_id, customer_name, segment, registered_date, status)
                VALUES (?, ?, ?, ?, ?)
            """, (i, f'Customer_{i:04d}', seg, reg_date.isoformat(), status))

    def _seed_users(self, cursor: sqlite3.Cursor) -> None:
        users = [
            (1, 'admin', 'System Admin', 'admin', 'admin@example.com'),
            (2, 'analyst01', 'Data Analyst 01', 'analyst', 'a1@example.com'),
            (3, 'viewer01', 'Business Manager', 'viewer', 'm1@example.com'),
        ]
        for u in users:
            cursor.execute("""
                INSERT OR IGNORE INTO sys_user 
                (user_id, username, display_name, role, email) VALUES (?, ?, ?, ?, ?)
            """, u)

    # --- Business Feature Weight Functions ---

    def _get_product_weights(self, date_id: int, season: str) -> dict[int, float]:
        """
        Return category_id -> weight multiplier for product selection.
        
        Features:
        - ACs (Cat 5): 4x demand in Summer, 0.3x in Winter
        - Refrigerators (Cat 6): Drop to 30% after Oct 2025
        """
        weights: dict[int, float] = {}
        
        if season == 'Summer':
            weights[5] = 4.0
        elif season == 'Winter':
            weights[5] = 0.3
        else:
            weights[5] = 1.0

        if date_id > 20251001:
            weights[6] = 0.3
        else:
            weights[6] = 1.0

        for cat_id in range(2, 11):
            if cat_id not in weights:
                weights[cat_id] = 1.0

        return weights

    def _get_region_weights(self, date_id: int) -> dict[int, float]:
        """
        Return region_id -> weight multiplier for region selection.
        
        Feature: North China (Region 1) has 3x growth from June 2025 onwards.
        """
        weights: dict[int, float] = {}
        
        if date_id > 20250601:
            weights[1] = 3.0
        else:
            weights[1] = 1.0
            
        for rid in range(1, 6):
            if rid not in weights:
                weights[rid] = 1.0
                
        return weights

    # --- Fact Table Generation ---

    def _seed_fact_records(self, cursor: sqlite3.Cursor) -> tuple[list[tuple], list[tuple]]:
        """
        Generate both orders and line items in a SINGLE pass.
        
        This ensures the RNG state is shared between order headers and line items,
        guaranteeing consistency between them.
        """
        # Pre-fetch lookup data once
        date_lookup = cursor.execute(
            "SELECT date_id, season FROM dim_date ORDER BY date_id"
        ).fetchall()
        
        pid_info = cursor.execute(
            "SELECT product_id, category_id, unit_price FROM dim_product"
        ).fetchall()
        product_info_map = {pid: {'cat_id': cid, 'price': price} for pid, cid, price in pid_info}
        
        orders = []
        items_list = []
        order_counter = 1
        target_orders = 10000
        
        batch_size = 500
        
        for _ in range(target_orders // batch_size + 1):
            batch_orders = []
            batch_items = []
            
            for _ in range(batch_size):
                if not date_lookup or not product_info_map:
                    break
                
                # Pick random date
                dt_entry = self.rng.choice(date_lookup)
                date_id, season = dt_entry
                
                # Get context-aware weights
                cat_weights = self._get_product_weights(date_id, season)
                reg_weights = self._get_region_weights(date_id)
                
                # Select region with weighted probability
                region_ids = list(reg_weights.keys())
                region_probs = [reg_weights[r] for r in region_ids]
                total_weight = sum(region_probs)
                region_probs_norm = [w / total_weight for w in region_probs]
                region_id = self.rng.choices(region_ids, weights=region_probs_norm, k=1)[0]
                
                # Random customer
                customer_id = self.rng.randint(1, 2000)
                
                # 先暂存本单选中的商品，待确定折扣率后再计算明细金额
                item_count = self.rng.randint(1, 3)
                selected_items: list[tuple[int, int, float]] = []
                
                for _ in range(item_count):
                    eligible_pids = []
                    eligible_wts = []
                    
                    for pid, info in product_info_map.items():
                        weight = cat_weights.get(info['cat_id'], 1.0)
                        # 权重 > 0 即保留候选，低权重类别（如 0.3）按比例减少销量，
                        # 而不是被完全排除导致销量为 0。
                        if weight > 0.0:
                            eligible_pids.append(pid)
                            eligible_wts.append(weight)
                    
                    if not eligible_pids:
                        continue
                    
                    pid = self.rng.choices(eligible_pids, weights=eligible_wts, k=1)[0]
                    qty = self.rng.randint(1, 10)
                    up = float(product_info_map[pid]['price'])
                    selected_items.append((pid, qty, up))
                
                if not selected_items:
                    continue
                
                # 30% 的订单享受 5%-15% 折扣
                discount_rate = 0.0
                if self.rng.random() > 0.7:
                    discount_rate = round(self.rng.uniform(0.05, 0.15), 2)
                
                # 明细金额按折后价计算并保留两位小数，订单总额直接取明细合计，
                # 避免头表和明细出现分位差异（先对单行四舍五入，再求和）。
                total_amount = 0.0
                for pid, qty, up in selected_items:
                    line_total = round(up * qty * (1 - discount_rate), 2)
                    total_amount += line_total
                    batch_items.append((order_counter, pid, qty, up, line_total))
                total_amount = round(total_amount, 2)
                
                batch_orders.append((
                    order_counter, date_id, customer_id, region_id,
                    total_amount, discount_rate, 'Completed'
                ))
                
                order_counter += 1
            
            orders.extend(batch_orders)
            items_list.extend(batch_items)
        
        return orders, items_list


# Main entry point
if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Datapilot Sales Demo DB Generator')
    parser.add_argument('--db-path', type=str, required=True, help='Output SQLite file path')
    
    args = parser.parse_args()
    
    gen = MockDataGenerator(args.db_path)
    gen.generate()

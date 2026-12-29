# ================================================================
# DataPilot Database Initialization Script
# Description: Loads SQL schema and generates mock data for Datapilot demo database.
# Run: py datapilot/data/init_db.py [--db-path <path>]
# The schema is loaded from sales_schema.sql -- seed_data.py never maintains duplicate DDL.
# ================================================================

import sys
import os
import argparse
from pathlib import Path


def init_database(db_path: str, reset: bool = False) -> bool:
    """Initialize the simulation database with schema and mock data."""
    script_dir = Path(__file__).resolve().parent
    schema_path = script_dir.parent / 'schema' / 'sales_schema.sql'

    print(f"[*] Loading schema from: {schema_path}")
    if not schema_path.exists():
        print(f"[ERROR] Schema file not found: {schema_path}")
        return False

    target_path = Path(db_path).resolve()
    target_path.parent.mkdir(parents=True, exist_ok=True)

    # 已存在的数据库默认不覆盖，避免静默丢失数据；显式传入 --reset 才重建
    if target_path.exists():
        if not reset:
            print(f"[ERROR] Database already exists: {target_path}")
            print("[ERROR] Use --reset to rebuild it, or pass a different --db-path.")
            return False
        os.remove(target_path)
        print(f"[*] Removed existing: {target_path}")

    print(f"[*] Creating fresh database at: {target_path}")

    # Load and execute SQL schema directly from sales_schema.sql
    try:
        with open(schema_path, 'r', encoding='utf-8') as f:
            schema_sql = f.read()
    except Exception as e:
        print(f"[ERROR] Failed to read schema file: {e}")
        return False

    try:
        import sqlite3
        conn = sqlite3.connect(str(target_path))
        cursor = conn.cursor()
        cursor.executescript(schema_sql)
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[ERROR] Failed to load schema into database: {e}")
        return False

    print("[*] Schema loaded successfully.")

    # Populate with seed data
    print("[*] Running seed data generator...")
    try:
        sys.path.insert(0, str(script_dir))
        from seed_data import MockDataGenerator
        generator = MockDataGenerator(str(target_path))
        generator.generate()
    except ImportError as e:
        print(f"[ERROR] Failed to import seed_data module: {e}")
        return False
    except Exception as e:
        print(f"[ERROR] Seed generation failed: {e}")
        import traceback
        traceback.print_exc()
        return False

    print()
    print("=" * 60)
    print("Initialization complete.")
    print(f"Database path: {target_path}")
    print("=" * 60)
    
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Initialize Datapilot Simulation Database')
    parser.add_argument('--db-path', type=str, default=None, help='Path to the SQLite file')
    parser.add_argument('--reset', action='store_true', help='Force cleanup of existing files')
    
    args = parser.parse_args()

    # 默认数据库固定在 datapilot/data/sales_demo.db，不依赖当前工作目录
    target_db = args.db_path or str(Path(__file__).resolve().parent / 'sales_demo.db')
    success = init_database(target_db, reset=args.reset)
    
    if not success:
        sys.exit(1)

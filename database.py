# database.py
import sqlite3
import json
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta
import config
from typing import List, Dict, Any, Optional, Union
import random

logger = logging.getLogger("bot.db")
DB_PATH = getattr(config, "DB_PATH", None)

if DB_PATH is None:
    DB_PATH = Path(__file__).parent.parent / "database" / "orders.db"
else:
    DB_PATH = Path(DB_PATH)

def _masters_path() -> Path:
    p = DB_PATH.parent / "masters.json"
    if not p.exists():
        p.write_text(json.dumps(getattr(config, "MASTERS", []) or []), encoding="utf-8")
    return p

def load_masters() -> List[int]:
    try:
        raw = _masters_path().read_text(encoding="utf-8")
        arr = json.loads(raw)
        return [int(x) for x in arr]
    except Exception:
        return list(getattr(config, "MASTERS", []) or [])

def save_masters(masters: List[int]):
    _masters_path().write_text(json.dumps(list(dict.fromkeys(masters))), encoding="utf-8")

def ensure_orders_columns(db_path: Union[str, Path]):
    expected = {
        "phone": "TEXT",
        "photo_tech_file_ids": "TEXT",
        "photo_tech_chat_id": "INTEGER",
        "photo_tech_msg_ids": "TEXT",
        "photo_tech_file_unique_ids": "TEXT",
        "photo_tech_file_sizes": "TEXT",
        "photo_tech_ts": "INTEGER",
        "bso_file_ids": "TEXT",
        "bso_chat_id": "INTEGER",
        "bso_msg_ids": "TEXT",
        "bso_file_unique_ids": "TEXT",
        "bso_file_sizes": "TEXT",
        "bso_ts": "INTEGER",
        "receipt_file_ids": "TEXT",
        "receipt_chat_id": "INTEGER",
        "receipt_msg_ids": "TEXT",
        "receipt_file_unique_ids": "TEXT",
        "receipt_file_sizes": "TEXT",
        "receipt_ts": "INTEGER",
        "photo_tech_archived_url": "TEXT",
        "bso_archived_url": "TEXT",
        "receipt_archived_url": "TEXT",
    }
    db_path = Path(db_path)
    try:
        with sqlite3.connect(db_path) as conn:
            cur = conn.cursor()
            cur.execute("PRAGMA table_info(orders)")
            existing_cols = {row[1] for row in cur.fetchall()}
            for col, ctype in expected.items():
                if col not in existing_cols:
                    try:
                        cur.execute(f"ALTER TABLE orders ADD COLUMN {col} {ctype}")
                        logger.info(f"Добавлена колонка orders.{col} {ctype}")
                    except Exception as e:
                        logger.error(f"Не удалось добавить колонку {col}: {e}")
            conn.commit()
    except Exception as e:
        logger.exception(f"Ошибка проверки/обновления схемы orders: {e}")


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                number TEXT UNIQUE,
                city TEXT,
                datetime TEXT,
                address TEXT,
                apartment TEXT,
                client TEXT,
                phone TEXT,
                master_id INTEGER,
                master_name TEXT,
                tech TEXT,
                type TEXT,
                description TEXT,
                status TEXT,
                assigned_at INTEGER,
                total REAL,
                paid REAL,
                expense REAL,
                receipt_file_ids TEXT,
                receipt_chat_id INTEGER,
                receipt_msg_ids TEXT,
                receipt_file_unique_ids TEXT,
                receipt_file_sizes TEXT,
                receipt_ts INTEGER,
                bso_file_ids TEXT,
                bso_chat_id INTEGER,
                bso_msg_ids TEXT,
                bso_file_unique_ids TEXT,
                bso_file_sizes TEXT,
                bso_ts INTEGER,
                comment TEXT,
                prepayment REAL,
                expected_sum REAL,
                expected_close_date TEXT,
                photo_tech_file_ids TEXT,
                photo_tech_chat_id INTEGER,
                photo_tech_msg_ids TEXT,
                photo_tech_file_unique_ids TEXT,
                photo_tech_file_sizes TEXT,
                photo_tech_ts INTEGER,
                photo_tech_archived_url TEXT,
                bso_archived_url TEXT,
                receipt_archived_url TEXT,
                closed_at TEXT,
                crm_lead_id INTEGER,
                warranty TEXT
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_orders_master_id ON orders(master_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_orders_assigned_at ON orders(assigned_at)")
        conn.commit()
    ensure_orders_columns(DB_PATH)

def db_insert_order(order: Dict[str, Any]) -> int:
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO orders (number, city, datetime, address, apartment, client, phone, master_id, master_name, tech, type, description, status, assigned_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                order.get('number'),
                order.get('city', ''),
                order.get('datetime', ''),
                order.get('address', ''),
                order.get('apartment', ''),
                order.get('client', ''),
                order.get('phone', ''),
                order.get('master_id'),
                order.get('master_name', ''),
                order.get('tech', ''),
                order.get('type', ''),
                order.get('description', ''),
                order.get('status', 'assigned'),
                int(datetime.now(timezone.utc).timestamp()),
            ),
        )
        conn.commit()
        return cur.lastrowid

def db_get_order_by_id(order_id: int) -> Optional[Dict[str, Any]]:
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
        row = cur.fetchone()
        return dict(row) if row else None

def db_update_order(order_id: int, **kwargs):
    if not kwargs:
        return
    fields = ",".join([f"{k}=?" for k in kwargs.keys()])
    values = tuple(kwargs.values()) + (order_id,)
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute(f"UPDATE orders SET {fields} WHERE id = ?", values)
        conn.commit()

def db_get_active_orders_for_user(user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM orders WHERE master_id=? AND status IN ('assigned','accepted','enroute','in_work') ORDER BY assigned_at DESC",
            (user_id,)
        )
        return cur.fetchall()

def db_get_mods_for_user(user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM orders WHERE master_id=? AND status='modern' ORDER BY assigned_at DESC",
            (user_id,)
        )
        return cur.fetchall()

def db_get_debts_for_user(user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM orders WHERE master_id=? AND (total IS NOT NULL AND paid IS NOT NULL AND total>paid) ORDER BY assigned_at DESC",
            (user_id,)
        )
        return cur.fetchall()

def db_get_stats_for_user(user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) as cnt, SUM(COALESCE(total,0)-COALESCE(expense,0)) as turnover, AVG(CASE WHEN total IS NOT NULL THEN (total - COALESCE(expense,0)) END) as avg_total FROM orders WHERE master_id=?",
            (user_id,)
        )
        row_f = cur.fetchone()
        row = dict(row_f) if row_f else {}
        cur.execute("SELECT COUNT(*) as cnt_success FROM orders WHERE master_id=? AND status='closed_success'", (user_id,))
        success_f = cur.fetchone()
        success = dict(success_f) if success_f else {}
        cur.execute("SELECT COUNT(*) as cnt_partial FROM orders WHERE master_id=? AND status='closed_partial'", (user_id,))
        partial_f = cur.fetchone()
        partial = dict(partial_f) if partial_f else {}
        cur.execute("SELECT COUNT(*) as cnt_refused FROM orders WHERE master_id=? AND status='refused'", (user_id,))
        refused_f = cur.fetchone()
        refused = dict(refused_f) if refused_f else {}
        cur.execute("SELECT COUNT(*) as cnt_modern FROM orders WHERE master_id=? AND status='modern'", (user_id,))
        modern_f = cur.fetchone()
        modern = dict(modern_f) if modern_f else {}
        since = int((datetime.now(timezone.utc) - timedelta(days=30)).timestamp())
        cur.execute(
            "SELECT SUM(COALESCE(total,0)-COALESCE(expense,0)) as month_turnover FROM orders WHERE master_id=? AND assigned_at>=?",
            (user_id, since)
        )
        month_f = cur.fetchone()
        month = dict(month_f) if month_f else {}
        cur.execute(
            "SELECT AVG(CASE WHEN total IS NOT NULL THEN (total - COALESCE(expense,0)) END) as avg_success FROM orders WHERE master_id=? AND status='closed_success'",
            (user_id,)
        )
        avg_success_f = cur.fetchone()
        avg_success = dict(avg_success_f) if avg_success_f else {}
        return row, success, partial, refused, modern, month, avg_success

def db_get_last_orders(n: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            "SELECT id, number, status, master_id, master_name, datetime FROM orders ORDER BY id DESC LIMIT ?",
            (n,)
        )
        return cur.fetchall()

def db_get_unassigned_orders():
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM orders WHERE status = 'unassigned' ORDER BY assigned_at DESC"
        )
        return cur.fetchall()

def db_get_masters_stats() -> List[Dict[str, Any]]:
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT DISTINCT master_id, master_name FROM orders WHERE master_id IS NOT NULL")
        masters = cur.fetchall()
        
        full_stats = []
        for master_row in masters:
            master_id = master_row['master_id']
            if not master_id:
                continue
            
            row, success, partial, refused, modern, month, avg_success = db_get_stats_for_user(master_id)
            
            stats_dict = {
                'master_id': master_id,
                'master_name': master_row['master_name'],
                'total_orders': (row or {}).get('cnt', 0) or 0,
                'turnover': (row or {}).get('turnover', 0) or 0,
                'avg_total': (row or {}).get('avg_total', 0) or 0,
                'closed_success': (success or {}).get('cnt_success', 0) or 0,
                'closed_partial': (partial or {}).get('cnt_partial', 0) or 0,
                'refused': (refused or {}).get('cnt_refused', 0) or 0,
                'modern': (modern or {}).get('cnt_modern', 0) or 0,
                'month_turnover': (month or {}).get('month_turnover', 0) or 0,
                'avg_success': (avg_success or {}).get('avg_success', 0) or 0,
            }
            full_stats.append(stats_dict)
        return full_stats
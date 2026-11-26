import datetime as dt
import sqlite3
import time

from .config import DB_PATH, TZ

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session TEXT UNIQUE NOT NULL,
  phone TEXT,
  name TEXT,
  username TEXT,
  tg_id INTEGER,
  status TEXT NOT NULL DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def now():
    return int(time.time())


class DB:
    def __init__(self, path=DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        defaults = {
            "monitor_enabled": "0",
            "monitor_interval": "10",
            "monitor_triggers": "[]",
            "monitor_triggers_realtors": "[]",
            "monitor_stops": "[]",
        }
        for key, value in defaults.items():
            self.conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES (?,?)", (key, value))
        self.conn.commit()

    def get(self, key):
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else ""

    def set(self, key, value):
        self.conn.execute(
            "INSERT INTO settings(key,value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value))
        )
        self.conn.commit()

    def accounts(self):
        return self.conn.execute("SELECT * FROM accounts ORDER BY id").fetchall()

    def add_account(self, session, phone, name, username, tg_id):
        self.conn.execute(
            "INSERT INTO accounts(session,phone,name,username,tg_id) VALUES (?,?,?,?,?) "
            "ON CONFLICT(session) DO UPDATE SET phone=excluded.phone,name=excluded.name, "
            "username=excluded.username,tg_id=excluded.tg_id,status='active'",
            (session, phone, name, username, tg_id),
        )
        self.conn.commit()

    def account(self, account_id):
        return self.conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()

    def own_tg_ids(self):
        return {row[0] for row in self.conn.execute("SELECT tg_id FROM accounts WHERE tg_id IS NOT NULL")}

"""Research-only vertical slice. No order, approval or brokerage methods."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib, json, sqlite3
from pathlib import Path
D=Decimal
ROOT=Path(__file__).parent
VERSION='M2-0.1'
def iso(s):
    t=datetime.fromisoformat(s.replace('Z','+00:00'))
    if t.tzinfo is None: raise ValueError('timezone required')
    return t.astimezone(timezone.utc)
def canonical(x): return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(x): return hashlib.sha256(canonical(x).encode()).hexdigest()
def dec(x):
    y=D(str(x))
    if not y.is_finite(): raise ValueError('nonfinite')
    return y
def connect(path):
    db=sqlite3.connect(path); db.row_factory=sqlite3.Row; db.execute('PRAGMA foreign_keys=ON'); return db
def init(db):
    db.executescript('''CREATE TABLE IF NOT EXISTS observations (id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('FIXTURE','ARCHIVE')), kind TEXT NOT NULL, instrument TEXT NOT NULL, observed_at TEXT NOT NULL, available_at TEXT, collected_at TEXT, source TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS decisions (id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode='FIXTURE'), asof TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS decision_inputs (decision_id TEXT REFERENCES decisions(id), observation_id TEXT REFERENCES observations(id), PRIMARY KEY(decision_id,observation_id));''')

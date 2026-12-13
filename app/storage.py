"""Small SQLite + file store for things that outlive a login:
saved questions, user uploads and admin reference data."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

REFDATA_KINDS = {
    "team_ref": "TEAM_REF (sales person > team, warehouse > team, brand > product manager)",
    "targets": "Targets (PM_CH_REF_DATA format: team, PM, CH, brand, month, target, margin)",
    "stock_contacts": "Stock-share contact list (SHRSTCK format)",
}

MAX_UPLOAD_BYTES = 15 * 1024 * 1024


def _user_key(user_id: str) -> str:
    return hashlib.sha256(user_id.lower().encode()).hexdigest()[:16]


def _safe_name(name: str) -> str:
    name = Path(name).name
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip() or "upload"
    return name[:120]


class Storage:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "uploads").mkdir(exist_ok=True)
        (self.dir / "refdata").mkdir(exist_ok=True)
        self.db_path = self.dir / "app.db"
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS saved_questions(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user TEXT NOT NULL, title TEXT NOT NULL,
                question TEXT NOT NULL, created REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS uploads(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user TEXT NOT NULL, filename TEXT NOT NULL,
                path TEXT NOT NULL, size INTEGER NOT NULL, created REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS refdata(
                kind TEXT PRIMARY KEY, filename TEXT NOT NULL, uploaded_by TEXT NOT NULL, created REAL NOT NULL)""")

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # ---------------------------------------------------------- saved questions
    def list_saved(self, user: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT id, title, question, created FROM saved_questions WHERE user=? "
                              "ORDER BY created DESC", (user.lower(),)).fetchall()
        return [dict(r) for r in rows]

    def add_saved(self, user: str, title: str, question: str) -> int:
        with self._db() as db:
            cur = db.execute("INSERT INTO saved_questions(user,title,question,created) VALUES(?,?,?,?)",
                             (user.lower(), title.strip()[:120], question.strip()[:4000], time.time()))
            return int(cur.lastrowid)

    def delete_saved(self, user: str, qid: int) -> bool:
        with self._db() as db:
            cur = db.execute("DELETE FROM saved_questions WHERE id=? AND user=?", (qid, user.lower()))
            return cur.rowcount > 0

    # ---------------------------------------------------------- user uploads
    def save_upload(self, user: str, filename: str, content: bytes) -> dict:
        folder = self.dir / "uploads" / _user_key(user)
        folder.mkdir(parents=True, exist_ok=True)
        safe = _safe_name(filename)
        path = folder / f"{int(time.time()*1000)}_{safe}"
        path.write_bytes(content)
        with self._db() as db:
            cur = db.execute("INSERT INTO uploads(user,filename,path,size,created) VALUES(?,?,?,?,?)",
                             (user.lower(), safe, str(path), len(content), time.time()))
            uid = int(cur.lastrowid)
        return {"id": uid, "filename": safe, "size": len(content)}

    def list_uploads(self, user: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT id, filename, size, created FROM uploads WHERE user=? ORDER BY created DESC",
                              (user.lower(),)).fetchall()
        return [dict(r) for r in rows]

    def get_upload_path(self, user: str, uid: int) -> Path | None:
        with self._db() as db:
            row = db.execute("SELECT path FROM uploads WHERE id=? AND user=?", (uid, user.lower())).fetchone()
        return Path(row["path"]) if row else None

    def delete_upload(self, user: str, uid: int) -> bool:
        path = self.get_upload_path(user, uid)
        if not path:
            return False
        path.unlink(missing_ok=True)
        with self._db() as db:
            db.execute("DELETE FROM uploads WHERE id=? AND user=?", (uid, user.lower()))
        return True

    # ---------------------------------------------------------- reference data
    def save_refdata(self, kind: str, filename: str, content: bytes, user: str) -> None:
        if kind not in REFDATA_KINDS:
            raise ValueError("Unknown reference data type")
        (self.dir / "refdata" / f"{kind}.xlsx").write_bytes(content)
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO refdata(kind,filename,uploaded_by,created) VALUES(?,?,?,?)",
                       (kind, _safe_name(filename), user.lower(), time.time()))

    def refdata_path(self, kind: str) -> Path | None:
        p = self.dir / "refdata" / f"{kind}.xlsx"
        return p if p.exists() else None

    def list_refdata(self) -> list[dict]:
        with self._db() as db:
            rows = {r["kind"]: dict(r) for r in db.execute("SELECT * FROM refdata").fetchall()}
        return [{"kind": k, "description": d, **({k2: v for k2, v in rows[k].items() if k2 != "kind"}
                                                   if k in rows else {})}
                for k, d in REFDATA_KINDS.items()]


def to_json(obj) -> str:
    return json.dumps(obj, default=str, ensure_ascii=False)

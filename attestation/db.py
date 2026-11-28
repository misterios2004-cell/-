"""Хранение данных в SQLite: сотрудники, компетенции, опросы по работам, аттестации."""
import hashlib
import json
import os
import secrets
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

from . import integrity

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS employees (
    id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL,
    position TEXT DEFAULT '',
    level INTEGER NOT NULL DEFAULT 0,
    level_date TEXT,
    admissions TEXT DEFAULT '',
    next_attestation TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS competencies (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    code TEXT NOT NULL,
    value INTEGER NOT NULL,
    PRIMARY KEY (employee_id, code)
);
CREATE TABLE IF NOT EXISTS blocking_factors (
    id INTEGER PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    description TEXT NOT NULL,
    lifted_date TEXT
);
CREATE TABLE IF NOT EXISTS surveys (
    id INTEGER PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    equipment TEXT NOT NULL,
    is_aspirator INTEGER NOT NULL DEFAULT 0,
    on_shelf INTEGER NOT NULL DEFAULT 1,
    mode TEXT NOT NULL,
    interventions INTEGER NOT NULL DEFAULT 0,
    scores TEXT NOT NULL,
    mentor TEXT DEFAULT '',
    comment TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS criteria_marks (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    transition TEXT NOT NULL,
    num INTEGER NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    note TEXT DEFAULT '',
    PRIMARY KEY (employee_id, transition, num)
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY,
    employee_id INTEGER REFERENCES employees(id) ON DELETE CASCADE,
    transition TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    started TEXT NOT NULL,
    finished TEXT,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS training_log (
    id INTEGER PRIMARY KEY,
    employee_id INTEGER REFERENCES employees(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    mode TEXT NOT NULL,
    description TEXT NOT NULL,
    correct REAL NOT NULL,
    total REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    win_user TEXT NOT NULL,
    computer TEXT NOT NULL,
    actor TEXT NOT NULL,
    employee_id INTEGER,
    employee_name TEXT NOT NULL DEFAULT '',
    event TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    attempt_id INTEGER,
    ref_hash TEXT NOT NULL DEFAULT '',
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS question_stats (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    question_id TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    correct INTEGER NOT NULL DEFAULT 0,
    last_correct INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (employee_id, question_id)
);
"""

# Статусы попытки аттестации
ST_IN_PROGRESS = "in_progress"
ST_REVIEW = "review"          # ожидает проверки комиссией
ST_DONE = "done"              # протокол оформлен
ST_INTERRUPTED = "interrupted"

STATUS_TITLES = {
    ST_IN_PROGRESS: "идёт",
    ST_REVIEW: "ожидает проверки",
    ST_DONE: "завершена",
    ST_INTERRUPTED: "прервана",
}


# Названия событий журнала действий
EVENT_TITLES = {
    "login_commission": "вход комиссии",
    "login_commission_failed": "неверный пароль комиссии",
    "login_employee": "вход сотрудника",
    "login_employee_failed": "неверный PIN сотрудника",
    "login_guest": "вход гостя",
    "password_changed": "смена пароля комиссии",
    "employee_saved": "карточка сотрудника сохранена",
    "employee_deleted": "сотрудник удалён",
    "pin_set": "назначен PIN сотрудника",
    "competencies_saved": "матрица компетенций изменена",
    "survey_saved": "опрос по работе сохранён",
    "survey_deleted": "опрос по работе удалён",
    "blocking_added": "добавлен блокирующий фактор",
    "blocking_lifted": "блокирующий фактор снят",
    "blocking_deleted": "блокирующий фактор удалён",
    "criteria_marked": "отметка по критерию перехода",
    "exam_created": "аттестация назначена",
    "exam_identity": "аттестуемый подтвердил личность PIN",
    "exam_identity_failed": "неверный PIN при начале аттестации",
    "exam_closed_done": "закрытая часть завершена",
    "exam_finished": "аттестация завершена аттестуемым",
    "exam_interrupted": "аттестация прервана",
    "exam_resumed": "аттестация продолжена",
    "exam_deleted": "аттестация удалена",
    "review_saved": "проверка сохранена",
    "protocol_approved": "протокол утверждён",
    "training": "тренировка",
    "bank_modified": "банк вопросов изменён",
    "settings_changed": "настройки изменены",
    "integrity_check": "проверка целостности",
}


def data_dir():
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "AttestationMedRepair"


def config_path():
    return data_dir() / "config.json"


def read_config():
    try:
        return json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_config(cfg):
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")


def default_db_path():
    """Путь к базе: переменная ATTESTATION_DB, затем выбор в настройках, затем папка пользователя."""
    override = os.environ.get("ATTESTATION_DB") or read_config().get("db_path")
    if override:
        return Path(override)
    return data_dir() / "attestation.db"


def _hash_secret(secret):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", secret.encode(), bytes.fromhex(salt), 200_000).hex()
    return f"{salt}${digest}"


def _check_secret(stored, secret):
    if not stored:
        return False
    salt, digest = stored.split("$")
    calc = hashlib.pbkdf2_hmac("sha256", secret.encode(), bytes.fromhex(salt), 200_000).hex()
    return secrets.compare_digest(calc, digest)


def employee_ref(emp):
    """Отпечаток полей, от которых зависит статус сотрудника: уровень и дата его присвоения."""
    return integrity.data_hash([emp["id"], emp["level"], emp.get("level_date") or ""])


def today():
    return date.today().isoformat()


def now():
    return datetime.now().isoformat(timespec="seconds")


class Database:
    def __init__(self, path=None):
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(employees)")}
        if "pin_hash" not in cols:
            self.conn.execute("ALTER TABLE employees ADD COLUMN pin_hash TEXT")
        self.conn.commit()
        self.actor = "система"
        if not self.conn.execute("SELECT 1 FROM audit_log LIMIT 1").fetchone():
            self._baseline()
        # Попытки, оставшиеся незавершёнными (приложение закрыли во время аттестации)
        for r in self.conn.execute("SELECT id, employee_id FROM attempts WHERE status=?", (ST_IN_PROGRESS,)).fetchall():
            self.conn.execute("UPDATE attempts SET status=? WHERE id=?", (ST_INTERRUPTED, r["id"]))
            self.log("exam_interrupted", "программа была закрыта во время аттестации",
                     employee_id=r["employee_id"], attempt_id=r["id"])
        self.conn.commit()

    def _baseline(self):
        """Данные, созданные до появления журнала (версия 1.3 и раньше), принимаются как исходное состояние."""
        for e in self.employees(active_only=False):
            self.log("employee_saved", f"учтён при включении журнала, уровень У{e['level']}",
                     employee_id=e["id"], ref_hash=employee_ref(e))
        for a in self.conn.execute("SELECT id, employee_id, data FROM attempts WHERE status=?", (ST_DONE,)).fetchall():
            self.log("protocol_approved", "утверждён до включения журнала", employee_id=a["employee_id"],
                     attempt_id=a["id"], ref_hash=integrity.data_hash(json.loads(a["data"])))

    def close(self):
        self.conn.close()

    def _exec(self, sql, params=()):
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur

    # --- настройки и пароль комиссии ---
    def get_setting(self, key, default=None):
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key, value):
        self._exec("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, value))

    def has_password(self):
        return self.get_setting("password_hash") is not None

    def set_password(self, password):
        self.set_setting("password_hash", _hash_secret(password))

    def check_password(self, password):
        return _check_secret(self.get_setting("password_hash"), password)

    # --- журнал действий ---
    def log(self, event, details="", employee_id=None, attempt_id=None, ref_hash="", actor=None):
        """Добавляет подписанную запись в журнал; каждая запись подписывается вместе с предыдущей."""
        user, computer = integrity.workstation()
        name = ""
        if employee_id is not None:
            row = self.conn.execute("SELECT full_name FROM employees WHERE id=?", (employee_id,)).fetchone()
            name = row["full_name"] if row else ""
        last = self.conn.execute("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        prev = last["hash"] if last else "start"
        fields = [now(), user, computer, actor or self.actor, employee_id, name, event, details, attempt_id, ref_hash]
        sig = integrity.sign(prev, fields)
        cur = self.conn.execute(
            "INSERT INTO audit_log(ts, win_user, computer, actor, employee_id, employee_name, event, details, "
            "attempt_id, ref_hash, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", fields + [prev, sig])
        count = cur.lastrowid
        # «Голова» журнала подписана отдельно: так обнаруживается и удаление последних записей
        self.conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('audit_head', ?)",
                          (json.dumps([count, sig, integrity.sign(sig, [count])]),))
        self.conn.commit()

    def audit(self, employee_id=None, event=None, limit=2000):
        sql = "SELECT * FROM audit_log WHERE 1=1"
        params = []
        if employee_id is not None:
            sql += " AND employee_id=?"
            params.append(employee_id)
        if event:
            sql += " AND event=?"
            params.append(event)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self.conn.execute(sql, params)]

    def verify(self):
        """Проверка целостности. Возвращает список найденных нарушений (пустой — всё в порядке)."""
        problems = []
        rows = [dict(r) for r in self.conn.execute("SELECT * FROM audit_log ORDER BY id")]
        prev = "start"
        expected_id = 1
        for r in rows:
            if r["id"] != expected_id:
                problems.append(f"Журнал: отсутствуют записи № {expected_id}—{r['id'] - 1} (удалены).")
            expected_id = r["id"] + 1
            fields = [r["ts"], r["win_user"], r["computer"], r["actor"], r["employee_id"], r["employee_name"],
                      r["event"], r["details"], r["attempt_id"], r["ref_hash"]]
            if r["prev_hash"] != prev or r["hash"] != integrity.sign(prev, fields):
                problems.append(f"Журнал: запись № {r['id']} от {r['ts'][:16].replace('T', ' ')} изменена "
                                "или вставлена в обход программы.")
            prev = r["hash"]
        head = self.get_setting("audit_head")
        if rows or head:
            try:
                count, last_hash, sig = json.loads(head)
                ok = sig == integrity.sign(last_hash, [count]) and rows and count == rows[-1]["id"] \
                    and last_hash == rows[-1]["hash"]
            except (TypeError, ValueError):
                ok = False
            if not ok:
                problems.append("Журнал: последние записи удалены или журнал подменён.")

        last_approval = {}
        last_employee = {}
        for r in rows:
            if r["event"] == "protocol_approved" and r["attempt_id"] is not None:
                last_approval[r["attempt_id"]] = r["ref_hash"]
            if r["event"] == "employee_saved" and r["employee_id"] is not None:
                last_employee[r["employee_id"]] = r["ref_hash"]
        for a in self.conn.execute("SELECT a.id, a.data, a.started, e.full_name FROM attempts a "
                                   "LEFT JOIN employees e ON e.id=a.employee_id WHERE a.status=?", (ST_DONE,)):
            ref = last_approval.get(a["id"])
            who = f"{a['full_name'] or '?'}, {a['started'][:10]}"
            if ref is None:
                problems.append(f"Аттестация ({who}): утверждена без записи в журнале.")
            elif ref != integrity.data_hash(json.loads(a["data"])):
                problems.append(f"Аттестация ({who}): результаты изменены после утверждения протокола.")
        for e in self.employees(active_only=False):
            ref = last_employee.get(e["id"])
            if ref is None:
                problems.append(f"Сотрудник «{e['full_name']}»: создан в обход программы.")
            elif ref != employee_ref(e):
                problems.append(f"Сотрудник «{e['full_name']}»: уровень или дата присвоения изменены в обход программы.")
        return problems

    def backup(self, target):
        self.conn.commit()
        dst = sqlite3.connect(target)
        with dst:
            self.conn.backup(dst)
        dst.close()

    # --- сотрудники ---
    def employees(self, active_only=True):
        sql = "SELECT * FROM employees"
        if active_only:
            sql += " WHERE active=1"
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY full_name")]

    def employee(self, emp_id):
        row = self.conn.execute("SELECT * FROM employees WHERE id=?", (emp_id,)).fetchone()
        return dict(row) if row else None

    def save_employee(self, emp, reason=""):
        fields = ("full_name", "position", "level", "level_date", "admissions", "next_attestation", "notes", "active")
        values = [emp.get(f) for f in fields]
        old = self.employee(emp["id"]) if emp.get("id") else None
        if old:
            self._exec(f"UPDATE employees SET {', '.join(f + '=?' for f in fields)} WHERE id=?", values + [emp["id"]])
            emp_id = emp["id"]
        else:
            emp_id = self._exec(f"INSERT INTO employees({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                                values).lastrowid
        new = self.employee(emp_id)
        details = "создан" if not old else "изменён"
        if old and (old["level"], old["level_date"]) != (new["level"], new["level_date"]):
            details = f"уровень У{old['level']} ({old['level_date'] or '—'}) → У{new['level']} ({new['level_date'] or '—'})"
        elif not old:
            details = f"создан, уровень У{new['level']}"
        if reason:
            details += f"; {reason}"
        self.log("employee_saved", details, employee_id=emp_id, ref_hash=employee_ref(new))
        return emp_id

    def delete_employee(self, emp_id):
        emp = self.employee(emp_id)
        self.log("employee_deleted", emp["full_name"] if emp else "", employee_id=emp_id)
        self._exec("DELETE FROM employees WHERE id=?", (emp_id,))

    def set_employee_pin(self, emp_id, pin):
        self._exec("UPDATE employees SET pin_hash=? WHERE id=?", (_hash_secret(pin), emp_id))
        self.log("pin_set", employee_id=emp_id)

    def check_employee_pin(self, emp_id, pin):
        row = self.conn.execute("SELECT pin_hash FROM employees WHERE id=?", (emp_id,)).fetchone()
        return bool(row) and _check_secret(row["pin_hash"], pin)

    # --- компетенции ---
    def competencies(self, emp_id):
        rows = self.conn.execute("SELECT code, value FROM competencies WHERE employee_id=?", (emp_id,))
        return {r["code"]: r["value"] for r in rows}

    def save_competencies(self, emp_id, values):
        for code, value in values.items():
            self.conn.execute("INSERT OR REPLACE INTO competencies(employee_id, code, value) VALUES (?, ?, ?)",
                              (emp_id, code, int(value)))
        self.conn.commit()
        self.log("competencies_saved", ", ".join(f"{k}={v}" for k, v in values.items()), employee_id=emp_id)

    # --- блокирующие факторы ---
    def blocking_factors(self, emp_id):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM blocking_factors WHERE employee_id=? ORDER BY date DESC", (emp_id,))]

    def add_blocking_factor(self, emp_id, day, description):
        self._exec("INSERT INTO blocking_factors(employee_id, date, description) VALUES (?, ?, ?)",
                   (emp_id, day, description))
        self.log("blocking_added", f"{day}: {description}", employee_id=emp_id)

    def _factor(self, factor_id):
        return dict(self.conn.execute("SELECT * FROM blocking_factors WHERE id=?", (factor_id,)).fetchone())

    def lift_blocking_factor(self, factor_id, day):
        f = self._factor(factor_id)
        self._exec("UPDATE blocking_factors SET lifted_date=? WHERE id=?", (day, factor_id))
        self.log("blocking_lifted", f"{f['date']}: {f['description']}", employee_id=f["employee_id"])

    def delete_blocking_factor(self, factor_id):
        f = self._factor(factor_id)
        self._exec("DELETE FROM blocking_factors WHERE id=?", (factor_id,))
        self.log("blocking_deleted", f"{f['date']}: {f['description']}", employee_id=f["employee_id"])

    # --- опросы по выполненным работам (раздел 2.3) ---
    def surveys(self, emp_id):
        rows = self.conn.execute("SELECT * FROM surveys WHERE employee_id=? ORDER BY date, id", (emp_id,))
        result = []
        for r in rows:
            d = dict(r)
            d["scores"] = json.loads(d["scores"])
            result.append(d)
        return result

    def save_survey(self, s):
        fields = ("employee_id", "date", "equipment", "is_aspirator", "on_shelf", "mode", "interventions",
                  "scores", "mentor", "comment")
        values = [json.dumps(s[f]) if f == "scores" else s[f] for f in fields]
        if s.get("id"):
            self._exec(f"UPDATE surveys SET {', '.join(f + '=?' for f in fields)} WHERE id=?", values + [s["id"]])
        else:
            self._exec(f"INSERT INTO surveys({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})", values)
        self.log("survey_saved", f"{s['date']}, {s['equipment']}, {s['mode']}, сумма {sum(s['scores'])}/20"
                 + (" (изменён)" if s.get("id") else ""), employee_id=s["employee_id"])

    def delete_survey(self, survey_id):
        row = self.conn.execute("SELECT * FROM surveys WHERE id=?", (survey_id,)).fetchone()
        self._exec("DELETE FROM surveys WHERE id=?", (survey_id,))
        if row:
            self.log("survey_deleted", f"{row['date']}, {row['equipment']}", employee_id=row["employee_id"])

    # --- отметки комиссии по критериям перехода ---
    def criteria_marks(self, emp_id, transition):
        rows = self.conn.execute("SELECT num, done, note FROM criteria_marks WHERE employee_id=? AND transition=?",
                                 (emp_id, transition))
        return {r["num"]: {"done": bool(r["done"]), "note": r["note"]} for r in rows}

    def set_criteria_mark(self, emp_id, transition, num, done, note=""):
        self._exec("INSERT OR REPLACE INTO criteria_marks(employee_id, transition, num, done, note) VALUES (?,?,?,?,?)",
                   (emp_id, transition, num, int(done), note))
        self.log("criteria_marked", f"{transition}, пункт {num}: {'отмечен' if done else 'отметка снята'}",
                 employee_id=emp_id)

    # --- попытки аттестации ---
    def create_attempt(self, emp_id, transition, kind, data):
        data["bank_fingerprint"] = integrity.bank_fingerprint()
        cur = self._exec("INSERT INTO attempts(employee_id, transition, kind, status, started, data) VALUES (?,?,?,?,?,?)",
                         (emp_id, transition, kind, ST_IN_PROGRESS, now(), json.dumps(data, ensure_ascii=False)))
        self.log("exam_created", f"{transition}; банк вопросов {integrity.short(data['bank_fingerprint'])}",
                 employee_id=emp_id, attempt_id=cur.lastrowid)
        return cur.lastrowid

    def attempt(self, attempt_id):
        row = self.conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["data"] = json.loads(d["data"])
        return d

    def update_attempt(self, attempt_id, data=None, status=None, finished=None):
        if data is not None:
            self.conn.execute("UPDATE attempts SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), attempt_id))
        if status is not None:
            self.conn.execute("UPDATE attempts SET status=? WHERE id=?", (status, attempt_id))
        if finished is not None:
            self.conn.execute("UPDATE attempts SET finished=? WHERE id=?", (finished, attempt_id))
        self.conn.commit()

    def delete_attempt(self, attempt_id):
        a = self.attempt(attempt_id)
        if a["status"] == ST_DONE:
            raise ValueError("Аттестацию с утверждённым протоколом удалить нельзя.")
        self._exec("DELETE FROM attempts WHERE id=?", (attempt_id,))
        self.log("exam_deleted", f"{a['transition']}, начата {a['started'][:16].replace('T', ' ')}, "
                 f"статус «{STATUS_TITLES[a['status']]}»", employee_id=a["employee_id"], attempt_id=attempt_id)

    def attempts(self, emp_id=None, kind="exam"):
        sql = ("SELECT a.*, e.full_name FROM attempts a LEFT JOIN employees e ON e.id=a.employee_id "
               "WHERE a.kind=?")
        params = [kind]
        if emp_id is not None:
            sql += " AND a.employee_id=?"
            params.append(emp_id)
        result = []
        for r in self.conn.execute(sql + " ORDER BY a.started DESC", params):
            d = dict(r)
            d["data"] = json.loads(d["data"])
            result.append(d)
        return result

    # --- тренировки ---
    def log_training(self, emp_id, mode, description, correct, total):
        if emp_id is None:
            return
        self._exec("INSERT INTO training_log(employee_id, date, mode, description, correct, total) VALUES (?,?,?,?,?,?)",
                   (emp_id, now(), mode, description, correct, total))
        self.log("training", f"{mode}: {description} — {correct:g} из {total:g}", employee_id=emp_id)

    def training_log(self, emp_id, limit=20):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM training_log WHERE employee_id=? ORDER BY date DESC LIMIT ?", (emp_id, limit))]

    def record_answer(self, emp_id, question_id, correct):
        if emp_id is None:
            return
        self._exec(
            "INSERT INTO question_stats(employee_id, question_id, attempts, correct, last_correct) VALUES (?,?,1,?,?) "
            "ON CONFLICT(employee_id, question_id) DO UPDATE SET attempts=attempts+1, "
            "correct=correct+excluded.correct, last_correct=excluded.last_correct",
            (emp_id, question_id, int(correct), int(correct)))

    def wrong_questions(self, emp_id):
        rows = self.conn.execute(
            "SELECT question_id FROM question_stats WHERE employee_id=? AND last_correct=0", (emp_id,))
        return [r["question_id"] for r in rows]

    def question_stats(self, emp_id):
        rows = self.conn.execute("SELECT * FROM question_stats WHERE employee_id=?", (emp_id,))
        return {r["question_id"]: dict(r) for r in rows}

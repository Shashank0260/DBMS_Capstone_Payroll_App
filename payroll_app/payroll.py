"""
Payroll & Attendance: core logic and command-line interface.

The CLI (this file) and the web app (web.py) both call only the functions
below, so each business rule and access check lives in exactly one place.
"""
import argparse
import calendar
import datetime as dt
import getpass
import hashlib
import hmac
import os
import random
import sqlite3
import sys
from contextlib import contextmanager

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.environ.get("PAYROLL_DB", os.path.join(HERE, "payroll.db"))

LATE_AFTER = "09:30"      # check-in strictly after this time is LATE
LATE_PER_HALF_DAY = 3     # every 3 late marks = 0.5 day unpaid
# Simplified annual tax slabs: (upper limit, rate). Illustrative only.
TAX_SLABS = [(300_000, 0.00), (600_000, 0.05), (900_000, 0.10), (float("inf"), 0.15)]

EMP_LIST_SQL = """
SELECT e.emp_id, e.name, e.designation, d.dept_name
FROM employee e JOIN department d ON d.dept_id = e.dept_id
WHERE e.is_active = 1
ORDER BY e.emp_id"""

SUMMARY_SQL = """
SELECT e.emp_id, e.name,
       COUNT(CASE WHEN a.status = 'PRESENT' THEN 1 END) AS present,
       COUNT(CASE WHEN a.status = 'LATE'    THEN 1 END) AS late,
       COUNT(CASE WHEN a.status = 'ABSENT'  THEN 1 END) AS absent
FROM employee e
LEFT JOIN attendance a ON a.emp_id = e.emp_id AND a.att_date BETWEEN ? AND ?
WHERE e.is_active = 1
GROUP BY e.emp_id, e.name
ORDER BY e.name"""

LATE_SQL = """
SELECT e.emp_id, e.name, COUNT(*) AS late_count, GROUP_CONCAT(a.att_date, ', ') AS dates
FROM attendance a
JOIN employee e ON e.emp_id = a.emp_id
WHERE a.status = 'LATE' AND a.att_date BETWEEN ? AND ?
GROUP BY e.emp_id, e.name
HAVING COUNT(*) >= ?
ORDER BY late_count DESC, e.name"""

# Phase 3 optimisation. Applied by `payroll.py index`, not in schema.sql,
# so the before/after query plans can be shown.
REPORT_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_att_date_emp_status
    ON attendance (att_date, emp_id, status);
"""


class PayrollError(Exception):
    """A rule the user can fix: bad input, duplicate run, quota exceeded, etc."""


# ---------- connection, transactions, errors ----------

def connect(path=DEFAULT_DB):
    con = sqlite3.connect(path, isolation_level=None)  # autocommit; transactions are explicit
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


@contextmanager
def tx(con):
    """All-or-nothing block: COMMIT if the body succeeds, ROLLBACK otherwise."""
    con.execute("BEGIN")
    try:
        yield con
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def friendly(err):
    """Turn a raw database error into a message a person can read."""
    msg = str(err)
    if "UNIQUE constraint" in msg:
        return "Duplicate: this record already exists."
    if "FOREIGN KEY" in msg:
        return "Unknown employee, department or leave type."
    return msg


def init_db(con):
    with open(os.path.join(HERE, "schema.sql")) as f:
        con.executescript(f.read())
    pw = os.environ.get("ADMIN_PASSWORD", "admin123")
    con.execute("INSERT OR IGNORE INTO app_user (username, password_hash, role) VALUES ('admin', ?, 'HR')",
                (make_password(pw),))


# ---------- authentication and access control (RBAC) ----------

def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()


def make_password(password):
    salt = os.urandom(16).hex()
    return f"{salt}${_hash(password, salt)}"


def login(con, username, password):
    row = con.execute("SELECT * FROM app_user WHERE username = ?", (username,)).fetchone()
    if row is None:
        return None
    salt, digest = row["password_hash"].split("$")
    return dict(row) if hmac.compare_digest(_hash(password, salt), digest) else None


def require_hr(user):
    if user["role"] != "HR":
        raise PermissionError("Only HR/Admin can do this.")


def require_self_or_hr(user, emp_id):
    if user["role"] != "HR" and user["emp_id"] != emp_id:
        raise PermissionError("Employees can only view their own records.")


# ---------- helpers ----------

def parse_date(text):
    try:
        return dt.date.fromisoformat(text)
    except (TypeError, ValueError):
        raise PayrollError(f"Invalid date '{text}', use YYYY-MM-DD.")


def parse_month(text):
    """Return (first_day, last_day) of a YYYY-MM month."""
    try:
        first = dt.datetime.strptime(text, "%Y-%m").date()
    except (TypeError, ValueError):
        raise PayrollError(f"Invalid month '{text}', use YYYY-MM.")
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    return first, last


def days_between(a, b):
    return [a + dt.timedelta(i) for i in range((b - a).days + 1)]


def working_days(first, last):
    """Monday to Saturday. Sunday is the weekly off."""
    return [d for d in days_between(first, last) if d.weekday() != 6]


def monthly_tax(gross_monthly):
    """Progressive tax on annual income, shown per month."""
    annual = gross_monthly * 12
    tax, lower = 0.0, 0.0
    for upper, rate in TAX_SLABS:
        if annual > lower:
            tax += (min(annual, upper) - lower) * rate
        lower = upper
    return round(tax / 12, 2)


def latest_salary(con, emp_id, on_or_before):
    return con.execute(
        "SELECT * FROM salary WHERE emp_id = ? AND effective_from <= ? "
        "ORDER BY effective_from DESC LIMIT 1", (emp_id, on_or_before)).fetchone()


# ---------- employees ----------

def add_employee(con, user, name, dept_id, designation, joining_date,
                 basic, hra=0.0, allowances=0.0, password=None):
    require_hr(user)
    parse_date(joining_date)
    if not name or not name.strip():
        raise PayrollError("Name is required.")
    if basic <= 0:
        raise PayrollError("Basic salary must be greater than zero.")
    if hra < 0 or allowances < 0:
        raise PayrollError("HRA and allowances cannot be negative.")
    try:
        with tx(con):
            emp_id = con.execute(
                "INSERT INTO employee (name, dept_id, designation, joining_date) VALUES (?, ?, ?, ?)",
                (name.strip(), dept_id, designation, joining_date)).lastrowid
            con.execute(
                "INSERT INTO salary (emp_id, basic, hra, allowances, effective_from) VALUES (?, ?, ?, ?, ?)",
                (emp_id, basic, hra, allowances, joining_date))
            if password:
                con.execute(
                    "INSERT INTO app_user (username, password_hash, role, emp_id) VALUES (?, ?, 'EMPLOYEE', ?)",
                    (f"emp{emp_id}", make_password(password), emp_id))
    except sqlite3.DatabaseError as e:
        raise PayrollError(friendly(e)) from e
    return emp_id


def list_employees(con, user):
    require_hr(user)
    return [dict(r) for r in con.execute(EMP_LIST_SQL)]


# ---------- attendance and leave ----------

def mark_attendance(con, user, emp_id, att_date, check_in=None):
    """Record one day. check_in=None means ABSENT. Returns the status stored."""
    require_hr(user)
    parse_date(att_date)
    if check_in is None:
        status, stored_time = "ABSENT", None
    else:
        try:
            stored_time = dt.datetime.strptime(check_in, "%H:%M").strftime("%H:%M")  # normalise 9:05 -> 09:05
        except ValueError:
            raise PayrollError("Check-in must be a time like 09:15.")
        status = "LATE" if stored_time > LATE_AFTER else "PRESENT"
    try:
        con.execute("INSERT INTO attendance (emp_id, att_date, check_in, status) VALUES (?, ?, ?, ?)",
                    (emp_id, att_date, stored_time, status))
    except sqlite3.DatabaseError as e:
        raise PayrollError(friendly(e)) from e
    return status


def apply_leave(con, user, emp_id, leave_type_id, from_date, to_date):
    require_hr(user)
    a, b = parse_date(from_date), parse_date(to_date)
    if b < a:
        raise PayrollError("To-date cannot be before from-date.")
    days = (b - a).days + 1
    with tx(con):
        lt = con.execute("SELECT max_days_per_year FROM leave_type WHERE leave_type_id = ?",
                         (leave_type_id,)).fetchone()
        if lt is None:
            raise PayrollError("Unknown leave type.")
        used = con.execute(
            """SELECT COALESCE(SUM(julianday(to_date) - julianday(from_date) + 1), 0)
               FROM leave_request
               WHERE emp_id = ? AND leave_type_id = ? AND status = 'APPROVED'
                 AND substr(from_date, 1, 4) = ?""",
            (emp_id, leave_type_id, str(a.year))).fetchone()[0]
        if used + days > lt["max_days_per_year"]:
            raise PayrollError(f"Leave quota exceeded: {int(used)} of "
                               f"{lt['max_days_per_year']} days already used this year.")
        try:
            cur = con.execute(
                "INSERT INTO leave_request (emp_id, leave_type_id, from_date, to_date, status) "
                "VALUES (?, ?, ?, ?, 'APPROVED')", (emp_id, leave_type_id, from_date, to_date))
        except sqlite3.DatabaseError as e:
            raise PayrollError(friendly(e)) from e
        return cur.lastrowid


def attendance_for(con, user, emp_id, month):
    require_self_or_hr(user, emp_id)
    first, last = parse_month(month)
    return [dict(r) for r in con.execute(
        "SELECT att_date, check_in, status FROM attendance "
        "WHERE emp_id = ? AND att_date BETWEEN ? AND ? ORDER BY att_date",
        (emp_id, first.isoformat(), last.isoformat()))]


# ---------- payroll ----------

def run_payroll(con, user, emp_id, pay_month):
    """Calculate and store one month's pay. All or nothing."""
    require_hr(user)
    first, last = parse_month(pay_month)
    month_key = first.strftime("%Y-%m")
    emp = con.execute("SELECT joining_date FROM employee WHERE emp_id = ? AND is_active = 1",
                      (emp_id,)).fetchone()
    if emp is None:
        raise PayrollError("Unknown or inactive employee.")
    # A mid-month joiner is only charged for working days from the joining date.
    days = [d for d in working_days(first, last) if d.isoformat() >= emp["joining_date"]]
    if not days:
        raise PayrollError(f"No working days for this employee in {month_key}.")
    day_keys = {d.isoformat() for d in days}
    lo, hi = first.isoformat(), last.isoformat()

    with tx(con):
        if con.execute("SELECT 1 FROM payroll WHERE emp_id = ? AND pay_month = ?",
                       (emp_id, month_key)).fetchone():
            raise PayrollError(f"Payroll for {month_key} is already processed.")
        sal = latest_salary(con, emp_id, hi)
        if sal is None:
            raise PayrollError("No salary record in effect for this month.")

        status_of = {r["att_date"]: r["status"] for r in con.execute(
            "SELECT att_date, status FROM attendance WHERE emp_id = ? AND att_date BETWEEN ? AND ?",
            (emp_id, lo, hi))}
        on_leave = set()
        for lr in con.execute(
                "SELECT from_date, to_date FROM leave_request "
                "WHERE emp_id = ? AND status = 'APPROVED' AND from_date <= ? AND to_date >= ?",
                (emp_id, hi, lo)):
            on_leave |= {d.isoformat() for d in days_between(parse_date(lr["from_date"]),
                                                             parse_date(lr["to_date"]))}
        on_leave &= day_keys

        present = sum(1 for k in day_keys if status_of.get(k) == "PRESENT")
        late = sum(1 for k in day_keys if status_of.get(k) == "LATE")
        leave_n = len(on_leave)
        absent = len(day_keys) - present - late - leave_n   # no record or ABSENT

        gross = sal["basic"] + sal["hra"] + sal["allowances"]
        lop_days = absent + (late // LATE_PER_HALF_DAY) * 0.5
        lop = round(gross / len(day_keys) * lop_days, 2)
        tax = monthly_tax(gross)
        net = round(gross - lop - tax, 2)
        if net < 0:
            raise PayrollError("Net pay would be negative. Check the salary and attendance.")

        con.execute(
            "INSERT INTO payroll (emp_id, pay_month, gross, lop_deduction, tax, net_pay, "
            "days_present, days_late, days_on_leave, days_absent) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (emp_id, month_key, gross, lop, tax, net, present, late, leave_n, absent))
    return {"emp_id": emp_id, "pay_month": month_key, "gross": gross, "lop_deduction": lop,
            "tax": tax, "net_pay": net, "days_present": present, "days_late": late,
            "days_on_leave": leave_n, "days_absent": absent}


def get_slip(con, user, emp_id, pay_month):
    require_self_or_hr(user, emp_id)
    parse_month(pay_month)
    row = con.execute(
        """SELECT p.*, e.name, e.designation, d.dept_name
           FROM payroll p
           JOIN employee e ON e.emp_id = p.emp_id
           JOIN department d ON d.dept_id = e.dept_id
           WHERE p.emp_id = ? AND p.pay_month = ?""", (emp_id, pay_month)).fetchone()
    if row is None:
        raise PayrollError(f"No payroll run for {pay_month}.")
    return dict(row)


def payslip_months(con, user, emp_id):
    require_self_or_hr(user, emp_id)
    return [r["pay_month"] for r in con.execute(
        "SELECT pay_month FROM payroll WHERE emp_id = ? ORDER BY pay_month", (emp_id,))]


# ---------- reports ----------

def attendance_summary(con, user, month):
    require_hr(user)
    first, last = parse_month(month)
    return [dict(r) for r in con.execute(SUMMARY_SQL, (first.isoformat(), last.isoformat()))]


def late_report(con, user, month, min_late=1):
    require_hr(user)
    first, last = parse_month(month)
    return [dict(r) for r in con.execute(LATE_SQL, (first.isoformat(), last.isoformat(), min_late))]


def create_report_indexes(con):
    con.executescript(REPORT_INDEXES)


def query_plan(con, sql, params):
    return [r["detail"] for r in con.execute("EXPLAIN QUERY PLAN " + sql, params)]


# ---------- demo data ----------

SEED_NAMES = ["Aarav Sharma", "Diya Patel", "Rohan Mehta", "Isha Verma", "Kabir Singh", "Meera Iyer",
              "Arjun Rao", "Sneha Nair", "Vikram Joshi", "Ananya Gupta", "Rahul Das", "Priya Kulkarni"]
SEED_MONTHS = ["2026-08", "2026-09", "2026-10"]
SEED_LEAVES = [  # (emp_id, leave type, from, to)
    (2, "Casual Leave", "2026-08-14", "2026-08-15"),
    (5, "Sick Leave", "2026-09-07", "2026-09-08"),
    (9, "Earned Leave", "2026-10-05", "2026-10-09"),
    (1, "Casual Leave", "2026-10-20", "2026-10-20"),
]


def seed(con, rng_seed=42):
    """Fill an empty database: 12 employees (one mid-cycle joiner) over 3 months."""
    if con.execute("SELECT COUNT(*) FROM employee").fetchone()[0]:
        raise PayrollError("Database already has employees. Seed an empty database.")
    hr = dict(con.execute("SELECT * FROM app_user WHERE role = 'HR' ORDER BY user_id LIMIT 1").fetchone())
    rnd = random.Random(rng_seed)
    dept_ids = [r[0] for r in con.execute("SELECT dept_id FROM department ORDER BY dept_id")]
    for i, name in enumerate(SEED_NAMES):
        basic = rnd.choice([40000, 55000, 70000, 90000, 120000])
        joining = "2026-09-14" if i == 11 else "2026-01-05"
        add_employee(con, hr, name, rnd.choice(dept_ids), rnd.choice(["Engineer", "Analyst", "Tester"]),
                     joining, basic, round(basic * 0.4), rnd.choice([3000, 5000, 8000]), password="emp123")

    lt_ids = {r["name"]: r["leave_type_id"] for r in con.execute("SELECT * FROM leave_type")}
    on_leave = set()
    for emp_id, ltype, a, b in SEED_LEAVES:
        apply_leave(con, hr, emp_id, lt_ids[ltype], a, b)
        on_leave |= {(emp_id, d.isoformat()) for d in days_between(parse_date(a), parse_date(b))}

    emps = con.execute("SELECT emp_id, joining_date FROM employee ORDER BY emp_id").fetchall()
    for month in SEED_MONTHS:
        first, last = parse_month(month)
        for d in working_days(first, last):
            for e in emps:
                key = d.isoformat()
                if key < e["joining_date"] or (e["emp_id"], key) in on_leave:
                    continue
                if rnd.random() < 0.06:
                    mark_attendance(con, hr, e["emp_id"], key)               # absent
                else:
                    t = rnd.randint(8 * 60 + 40, 10 * 60 + 15)               # 08:40 to 10:15
                    mark_attendance(con, hr, e["emp_id"], key, f"{t // 60:02d}:{t % 60:02d}")

    runs = 0
    for month in SEED_MONTHS:
        last = parse_month(month)[1].isoformat()
        for e in emps:
            if e["joining_date"] <= last:
                run_payroll(con, hr, e["emp_id"], month)
                runs += 1
    return {"employees": len(emps), "payroll_runs": runs}


# ---------- command-line interface ----------

def _print_rows(rows, cols=None):
    if not rows:
        print("(no rows)")
        return
    cols = cols or list(rows[0].keys())
    widths = [max(len(str(c)), *(len(str(r[c])) for r in rows)) for c in cols]
    print("  ".join(str(c).ljust(w) for c, w in zip(cols, widths)))
    for r in rows:
        print("  ".join(str(r[c]).ljust(w) for c, w in zip(cols, widths)))


def main(argv=None):
    p = argparse.ArgumentParser(prog="payroll", description="Payroll & Attendance CLI")
    p.add_argument("--db", default=DEFAULT_DB, help="database file")
    p.add_argument("--as", dest="as_user", metavar="USERNAME", help="log in as this user (asks for password)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create the database and the admin login")
    sub.add_parser("seed", help="fill an empty database with demo data")
    sub.add_parser("index", help="create report indexes (Phase 3)")
    sub.add_parser("plan", help="show query plans for the late-marks report")
    sub.add_parser("employees", help="list employees (HR)")
    a = sub.add_parser("attend", help="mark attendance; omit check-in for ABSENT")
    a.add_argument("emp_id", type=int)
    a.add_argument("date")
    a.add_argument("check_in", nargs="?")
    lv = sub.add_parser("leave", help="record approved leave")
    lv.add_argument("emp_id", type=int)
    lv.add_argument("leave_type_id", type=int)
    lv.add_argument("from_date")
    lv.add_argument("to_date")
    pr = sub.add_parser("payroll", help="process payroll for one employee and month")
    pr.add_argument("emp_id", type=int)
    pr.add_argument("month")
    sl = sub.add_parser("slip", help="show a salary slip")
    sl.add_argument("emp_id", type=int)
    sl.add_argument("month")
    rp = sub.add_parser("report", help="attendance summary or late-marks report (HR)")
    rp.add_argument("kind", choices=["summary", "late"])
    rp.add_argument("month")
    args = p.parse_args(argv)

    con = connect(args.db)
    try:
        if args.cmd == "init":
            init_db(con)
            print(f"Database ready at {args.db}. Admin login: admin")
            return 0
        if args.cmd == "seed":
            print(seed(con))
            return 0
        if args.cmd == "index":
            create_report_indexes(con)
            print("Indexes created.")
            return 0
        if args.cmd == "plan":
            first, last = parse_month("2026-10")
            params = (first.isoformat(), last.isoformat(), 1)
            print("Late-marks report plan:")
            for line in query_plan(con, LATE_SQL, params):
                print("  " + line)
            return 0

        if not args.as_user:
            print("Error: pass --as USERNAME to log in.")
            return 2
        user = login(con, args.as_user, getpass.getpass("Password: "))
        if user is None:
            print("Login failed.")
            return 1

        if args.cmd == "employees":
            _print_rows(list_employees(con, user))
        elif args.cmd == "attend":
            status = mark_attendance(con, user, args.emp_id, args.date, args.check_in)
            print(f"Marked {status}.")
        elif args.cmd == "leave":
            leave_id = apply_leave(con, user, args.emp_id, args.leave_type_id, args.from_date, args.to_date)
            print(f"Leave recorded (id {leave_id}).")
        elif args.cmd == "payroll":
            res = run_payroll(con, user, args.emp_id, args.month)
            for k, v in res.items():
                print(f"{k:14} {v}")
        elif args.cmd == "slip":
            s = get_slip(con, user, args.emp_id, args.month)
            for k in ("name", "designation", "dept_name", "pay_month", "gross", "lop_deduction",
                      "tax", "net_pay", "days_present", "days_late", "days_on_leave", "days_absent"):
                print(f"{k:14} {s[k]}")
        elif args.cmd == "report":
            rows = (attendance_summary if args.kind == "summary" else late_report)(con, user, args.month)
            _print_rows(rows)
        return 0
    except (PayrollError, PermissionError, sqlite3.DatabaseError) as e:
        print(f"Error: {friendly(e) if isinstance(e, sqlite3.DatabaseError) else e}")
        return 1
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())

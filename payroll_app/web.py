"""
Web front-end for Payroll & Attendance (Flask).
Every page calls the same payroll.py functions as the CLI, so the access rules
are identical in both interfaces.
Run:  python web.py   then open http://127.0.0.1:5000
"""
import os
import secrets
import sqlite3
from functools import wraps

from flask import Flask, abort, flash, g, redirect, render_template_string, request, session, url_for

import payroll as P

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
DEFAULT_MONTH = "2026-10"


def db():
    if "con" not in g:
        g.con = P.connect(os.environ.get("PAYROLL_DB", P.DEFAULT_DB))
    return g.con


@app.teardown_appcontext
def _close_db(_exc):
    con = g.pop("con", None)
    if con is not None:
        con.close()


def current_user():
    uid = session.get("uid")
    if uid is None:
        return None
    row = db().execute("SELECT * FROM app_user WHERE user_id = ?", (uid,)).fetchone()
    return dict(row) if row else None


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapper


@app.errorhandler(PermissionError)
def _forbidden(e):
    return render_template_string(PAGE, user=current_user(), view="error", message=str(e)), 403


@app.errorhandler(P.PayrollError)
@app.errorhandler(sqlite3.DatabaseError)
@app.errorhandler(ValueError)
def _rule_violation(e):
    flash(P.friendly(e))
    return redirect(request.referrer or url_for("home"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = P.login(db(), request.form.get("username", ""), request.form.get("password", ""))
        if user is None:
            flash("Wrong username or password.")
        else:
            session["uid"] = user["user_id"]
            return redirect(url_for("home"))
    return render_template_string(PAGE, user=None, view="login")


@app.get("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/")
@login_required
def home():
    user = current_user()
    month = request.args.get("month", DEFAULT_MONTH)
    ctx = {"user": user, "view": "home", "month": month}
    if user["role"] == "HR":
        ctx["employees"] = P.list_employees(db(), user)
        ctx["depts"] = db().execute("SELECT dept_id, dept_name FROM department ORDER BY dept_name").fetchall()
        ctx["leave_types"] = db().execute("SELECT leave_type_id, name FROM leave_type ORDER BY name").fetchall()
    else:
        ctx["attendance"] = P.attendance_for(db(), user, user["emp_id"], month)
        ctx["slips"] = P.payslip_months(db(), user, user["emp_id"])
    return render_template_string(PAGE, **ctx)


@app.post("/employees")
@login_required
def add_emp():
    f = request.form
    P.add_employee(db(), current_user(), f["name"], int(f["dept_id"]), f["designation"],
                   f["joining_date"], float(f["basic"]), float(f.get("hra") or 0),
                   float(f.get("allowances") or 0), password=f["password"])
    flash("Employee added with a login.")
    return redirect(url_for("home"))


@app.post("/attendance")
@login_required
def add_att():
    f = request.form
    status = P.mark_attendance(db(), current_user(), int(f["emp_id"]), f["att_date"], f.get("check_in") or None)
    flash(f"Marked {status}.")
    return redirect(url_for("home"))


@app.post("/leave")
@login_required
def add_leave():
    f = request.form
    P.apply_leave(db(), current_user(), int(f["emp_id"]), int(f["leave_type_id"]), f["from_date"], f["to_date"])
    flash("Leave recorded.")
    return redirect(url_for("home"))


@app.post("/payroll")
@login_required
def do_payroll():
    f = request.form
    res = P.run_payroll(db(), current_user(), int(f["emp_id"]), f["month"])
    flash(f"Payroll processed. Net pay {res['net_pay']:.2f}.")
    return redirect(url_for("home"))


@app.get("/slip/<int:emp_id>/<month>")
@login_required
def slip(emp_id, month):
    s = P.get_slip(db(), current_user(), emp_id, month)
    return render_template_string(PAGE, user=current_user(), view="slip", s=s)


@app.get("/report/<kind>")
@login_required
def report(kind):
    user = current_user()
    month = request.args.get("month", DEFAULT_MONTH)
    if kind == "summary":
        rows = P.attendance_summary(db(), user, month)
    elif kind == "late":
        rows = P.late_report(db(), user, month)
    else:
        abort(404)
    return render_template_string(PAGE, user=user, view="report", kind=kind, rows=rows, month=month)


PAGE = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Payroll & Attendance</title>
<style>
  :root {
    --bg: #f0f4f8;
    --surface: #ffffff;
    --primary: #2563eb;
    --primary-hover: #1d4ed8;
    --primary-light: #dbeafe;
    --accent: #0f766e;
    --text: #1e293b;
    --muted: #64748b;
    --border: #e2e8f0;
    --success: #059669;
    --danger: #dc2626;
    --shadow: 0 1px 3px rgba(0,0,0,.08), 0 4px 12px rgba(0,0,0,.04);
    --radius: 12px;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
    min-height: 100vh;
  }

  /* Navbar */
  .navbar {
    background: linear-gradient(135deg, #1e3a5f 0%, #2563eb 100%);
    color: #fff;
    padding: 0.9rem 1.5rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 0.75rem;
    box-shadow: 0 2px 8px rgba(0,0,0,.15);
  }
  .navbar .brand {
    font-size: 1.2rem;
    font-weight: 700;
    letter-spacing: -0.02em;
  }
  .navbar nav {
    display: flex;
    gap: 0.5rem;
    flex-wrap: wrap;
    align-items: center;
  }
  .navbar a {
    color: rgba(255,255,255,.9);
    text-decoration: none;
    padding: 0.4rem 0.85rem;
    border-radius: 8px;
    font-size: 0.9rem;
    transition: background .15s;
  }
  .navbar a:hover { background: rgba(255,255,255,.15); color: #fff; }
  .navbar .user-badge {
    background: rgba(255,255,255,.18);
    padding: 0.35rem 0.75rem;
    border-radius: 20px;
    font-size: 0.85rem;
  }

  /* Layout */
  .container {
    max-width: 1040px;
    margin: 0 auto;
    padding: 1.5rem 1rem 3rem;
  }

  /* Flash messages */
  .flash {
    background: var(--primary-light);
    border-left: 4px solid var(--primary);
    color: #1e40af;
    padding: 0.75rem 1rem;
    border-radius: 0 var(--radius) var(--radius) 0;
    margin-bottom: 1.25rem;
    font-size: 0.95rem;
  }

  /* Cards / boxes */
  .card {
    background: var(--surface);
    border-radius: var(--radius);
    box-shadow: var(--shadow);
    border: 1px solid var(--border);
    padding: 1.25rem 1.4rem;
    margin-bottom: 1.25rem;
  }
  .card h2 {
    font-size: 1.35rem;
    margin-bottom: 0.75rem;
    color: #0f172a;
  }
  .card h3 {
    font-size: 1.05rem;
    margin-bottom: 0.85rem;
    color: #1e3a5f;
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }
  .card h3::before {
    content: '';
    display: inline-block;
    width: 4px;
    height: 1.1em;
    background: var(--primary);
    border-radius: 2px;
  }

  /* Grid for action forms */
  .grid-2 {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
    gap: 1.25rem;
  }

  /* Tables */
  .table-wrap { overflow-x: auto; }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.92rem;
  }
  th {
    background: #f1f5f9;
    color: var(--muted);
    font-weight: 600;
    text-align: left;
    padding: 0.6rem 0.75rem;
    border-bottom: 2px solid var(--border);
    white-space: nowrap;
  }
  td {
    padding: 0.55rem 0.75rem;
    border-bottom: 1px solid var(--border);
  }
  tr:last-child td { border-bottom: none; }
  tr:hover td { background: #f8fafc; }
  .badge {
    display: inline-block;
    padding: 0.15rem 0.5rem;
    border-radius: 6px;
    font-size: 0.8rem;
    font-weight: 600;
  }
  .badge-present { background: #d1fae5; color: #065f46; }
  .badge-late { background: #fef3c7; color: #92400e; }
  .badge-absent { background: #fee2e2; color: #991b1b; }

  /* Forms */
  .form-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    align-items: center;
  }
  input, select, button {
    font: inherit;
    font-size: 0.9rem;
  }
  input, select {
    padding: 0.45rem 0.65rem;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: #fff;
    color: var(--text);
    min-width: 0;
  }
  input:focus, select:focus {
    outline: none;
    border-color: var(--primary);
    box-shadow: 0 0 0 3px rgba(37,99,235,.15);
  }
  button, .btn {
    background: var(--primary);
    color: #fff;
    border: none;
    padding: 0.5rem 1.1rem;
    border-radius: 8px;
    cursor: pointer;
    font-weight: 600;
    font-size: 0.9rem;
    transition: background .15s, transform .1s;
  }
  button:hover, .btn:hover { background: var(--primary-hover); }
  button:active { transform: scale(0.98); }
  .btn-outline {
    background: transparent;
    color: var(--primary);
    border: 1.5px solid var(--primary);
  }
  .btn-outline:hover { background: var(--primary-light); }

  /* Login page */
  .login-wrap {
    min-height: 80vh;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .login-card {
    background: var(--surface);
    border-radius: 16px;
    box-shadow: 0 8px 30px rgba(0,0,0,.1);
    padding: 2rem 2.25rem;
    width: 100%;
    max-width: 380px;
    border: 1px solid var(--border);
  }
  .login-card h2 {
    text-align: center;
    margin-bottom: 0.25rem;
    font-size: 1.5rem;
  }
  .login-card .subtitle {
    text-align: center;
    color: var(--muted);
    font-size: 0.9rem;
    margin-bottom: 1.5rem;
  }
  .login-card .form-group {
    margin-bottom: 1rem;
  }
  .login-card label {
    display: block;
    font-size: 0.85rem;
    font-weight: 600;
    color: var(--muted);
    margin-bottom: 0.3rem;
  }
  .login-card input {
    width: 100%;
    padding: 0.6rem 0.75rem;
  }
  .login-card button {
    width: 100%;
    padding: 0.7rem;
    margin-top: 0.5rem;
    font-size: 1rem;
  }
  .demo-hint {
    margin-top: 1.25rem;
    padding: 0.75rem;
    background: #f8fafc;
    border-radius: 8px;
    font-size: 0.8rem;
    color: var(--muted);
    line-height: 1.6;
  }

  /* Payslip */
  .slip-header {
    display: flex;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 0.5rem;
    margin-bottom: 1rem;
  }
  .slip-meta { color: var(--muted); font-size: 0.95rem; }
  .net-pay {
    font-size: 1.6rem;
    font-weight: 700;
    color: var(--success);
  }
  .stat-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.75rem;
    margin-top: 1rem;
  }
  .stat {
    background: #f1f5f9;
    padding: 0.5rem 0.9rem;
    border-radius: 8px;
    font-size: 0.88rem;
  }
  .stat strong { color: var(--text); }

  /* Empty state */
  .empty { color: var(--muted); font-style: italic; padding: 0.75rem 0; }

  /* Links as buttons in tables */
  a.slip-link {
    color: var(--primary);
    font-weight: 600;
    text-decoration: none;
  }
  a.slip-link:hover { text-decoration: underline; }

  /* Month filter */
  .month-filter {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    margin-bottom: 1rem;
  }
  .month-filter input { width: 130px; }

  /* Footer note */
  .footer-note {
    text-align: center;
    color: var(--muted);
    font-size: 0.8rem;
    margin-top: 2rem;
  }
</style>
</head>
<body>

{% if user %}
<header class="navbar">
  <div class="brand">Payroll &amp; Attendance</div>
  <nav>
    <a href="{{ url_for('home') }}">Home</a>
    {% if user.role == 'HR' %}
    <a href="{{ url_for('report', kind='summary', month=month or '2026-10') }}">Attendance Summary</a>
    <a href="{{ url_for('report', kind='late', month=month or '2026-10') }}">Late Marks</a>
    {% endif %}
    <span class="user-badge">{{ user.username }} · {{ user.role }}</span>
    <a href="{{ url_for('logout') }}">Logout</a>
  </nav>
</header>
{% endif %}

<div class="container">
{% for m in get_flashed_messages() %}
  <div class="flash">{{ m }}</div>
{% endfor %}

{% if view == 'login' %}
<div class="login-wrap">
  <div class="login-card">
    <h2>Welcome</h2>
    <p class="subtitle">Payroll &amp; Attendance System</p>
    <form method="post" action="{{ url_for('login') }}">
      <div class="form-group">
        <label for="username">Username</label>
        <input id="username" name="username" placeholder="admin or emp1" required autofocus>
      </div>
      <div class="form-group">
        <label for="password">Password</label>
        <input id="password" name="password" type="password" placeholder="••••••••" required>
      </div>
      <button type="submit">Sign in</button>
    </form>
    <div class="demo-hint">
      <strong>Demo accounts</strong><br>
      HR: <code>admin</code> / <code>admin123</code><br>
      Employee: <code>emp1</code> … <code>emp12</code> / <code>emp123</code>
    </div>
  </div>
</div>

{% elif view == 'home' and user.role == 'HR' %}

<div class="card">
  <h2>HR / Admin Dashboard</h2>
  <p style="color:var(--muted);font-size:0.9rem;">Manage employees, attendance, leave and payroll from one place.</p>
</div>

<div class="card">
  <h3>Employees</h3>
  <div class="table-wrap">
  <table>
    <thead>
      <tr><th>ID</th><th>Name</th><th>Department</th><th>Designation</th><th>Slip</th></tr>
    </thead>
    <tbody>
    {% for e in employees %}
      <tr>
        <td>{{ e.emp_id }}</td>
        <td><strong>{{ e.name }}</strong></td>
        <td>{{ e.dept_name }}</td>
        <td>{{ e.designation }}</td>
        <td><a class="slip-link" href="{{ url_for('slip', emp_id=e.emp_id, month=month) }}">{{ month }}</a></td>
      </tr>
    {% else %}
      <tr><td colspan="5" class="empty">No employees yet.</td></tr>
    {% endfor %}
    </tbody>
  </table>
  </div>
</div>

<div class="grid-2">
  <div class="card">
    <h3>Add employee</h3>
    <form method="post" action="{{ url_for('add_emp') }}">
      <div class="form-row" style="margin-bottom:0.5rem">
        <input name="name" placeholder="Full name" required style="flex:1">
        <select name="dept_id">{% for d in depts %}<option value="{{ d.dept_id }}">{{ d.dept_name }}</option>{% endfor %}</select>
      </div>
      <div class="form-row" style="margin-bottom:0.5rem">
        <input name="designation" placeholder="Designation" required style="flex:1">
        <input name="joining_date" type="date" required>
      </div>
      <div class="form-row" style="margin-bottom:0.5rem">
        <input name="basic" type="number" step="0.01" placeholder="Basic salary" required style="width:110px">
        <input name="hra" type="number" step="0.01" placeholder="HRA" style="width:90px">
        <input name="allowances" type="number" step="0.01" placeholder="Allowances" style="width:100px">
      </div>
      <div class="form-row">
        <input name="password" placeholder="Login password" required style="flex:1">
        <button type="submit">Add employee</button>
      </div>
    </form>
  </div>

  <div class="card">
    <h3>Mark attendance</h3>
    <form method="post" action="{{ url_for('add_att') }}">
      <div class="form-row" style="margin-bottom:0.5rem">
        <input name="emp_id" type="number" placeholder="Emp ID" required style="width:90px">
        <input name="att_date" type="date" required>
        <input name="check_in" type="time" title="Leave blank for absent">
      </div>
      <p style="font-size:0.8rem;color:var(--muted);margin-bottom:0.6rem">Leave check-in blank to mark Absent. After 09:30 = Late.</p>
      <button type="submit">Save attendance</button>
    </form>
  </div>

  <div class="card">
    <h3>Record approved leave</h3>
    <form method="post" action="{{ url_for('add_leave') }}">
      <div class="form-row" style="margin-bottom:0.5rem">
        <input name="emp_id" type="number" placeholder="Emp ID" required style="width:90px">
        <select name="leave_type_id">{% for lt in leave_types %}<option value="{{ lt.leave_type_id }}">{{ lt.name }}</option>{% endfor %}</select>
      </div>
      <div class="form-row" style="margin-bottom:0.5rem">
        <input name="from_date" type="date" required>
        <input name="to_date" type="date" required>
      </div>
      <button type="submit">Record leave</button>
    </form>
  </div>

  <div class="card">
    <h3>Run payroll</h3>
    <form method="post" action="{{ url_for('do_payroll') }}">
      <div class="form-row" style="margin-bottom:0.5rem">
        <input name="emp_id" type="number" placeholder="Emp ID" required style="width:90px">
        <input name="month" placeholder="YYYY-MM" required style="width:120px">
      </div>
      <p style="font-size:0.8rem;color:var(--muted);margin-bottom:0.6rem">Processes one employee for the given month. Cannot be re-run.</p>
      <button type="submit">Process payroll</button>
    </form>
  </div>
</div>

{% elif view == 'home' %}

<div class="card">
  <h2>My Attendance</h2>
  <form method="get" class="month-filter">
    <input name="month" value="{{ month }}" placeholder="YYYY-MM">
    <button type="submit">Show</button>
  </form>
  <div class="table-wrap">
  <table>
    <thead>
      <tr><th>Date</th><th>Check-in</th><th>Status</th></tr>
    </thead>
    <tbody>
    {% for a in attendance %}
      <tr>
        <td>{{ a.att_date }}</td>
        <td>{{ a.check_in or '—' }}</td>
        <td>
          {% if a.status == 'PRESENT' %}<span class="badge badge-present">Present</span>
          {% elif a.status == 'LATE' %}<span class="badge badge-late">Late</span>
          {% else %}<span class="badge badge-absent">{{ a.status }}</span>{% endif %}
        </td>
      </tr>
    {% else %}
      <tr><td colspan="3" class="empty">No records for this month.</td></tr>
    {% endfor %}
    </tbody>
  </table>
  </div>
</div>

<div class="card">
  <h3>My Payslips</h3>
  {% if slips %}
    <div style="display:flex;flex-wrap:wrap;gap:0.5rem">
    {% for m in slips %}
      <a class="btn btn-outline" href="{{ url_for('slip', emp_id=user.emp_id, month=m) }}">{{ m }}</a>
    {% endfor %}
    </div>
  {% else %}
    <p class="empty">No payslips yet.</p>
  {% endif %}
</div>

{% elif view == 'slip' %}

<div class="card">
  <div class="slip-header">
    <div>
      <h2>Salary Slip — {{ s.pay_month }}</h2>
      <p class="slip-meta">{{ s.name }} · {{ s.designation }} · {{ s.dept_name }}</p>
    </div>
    <div class="net-pay">₹ {{ '%.2f'|format(s.net_pay) }}</div>
  </div>
  <div class="table-wrap">
  <table>
    <tr><th>Gross pay</th><td>₹ {{ '%.2f'|format(s.gross) }}</td></tr>
    <tr><th>Loss of pay</th><td>₹ {{ '%.2f'|format(s.lop_deduction) }}</td></tr>
    <tr><th>Tax</th><td>₹ {{ '%.2f'|format(s.tax) }}</td></tr>
    <tr><th>Net pay</th><td><strong>₹ {{ '%.2f'|format(s.net_pay) }}</strong></td></tr>
  </table>
  </div>
  <div class="stat-row">
    <span class="stat">Present: <strong>{{ s.days_present }}</strong></span>
    <span class="stat">Late: <strong>{{ s.days_late }}</strong></span>
    <span class="stat">On leave: <strong>{{ s.days_on_leave }}</strong></span>
    <span class="stat">Absent: <strong>{{ s.days_absent }}</strong></span>
  </div>
</div>

{% elif view == 'report' %}

<div class="card">
  <h2>{{ 'Attendance Summary' if kind == 'summary' else 'Late-marks Report' }}</h2>
  <form method="get" action="{{ url_for('report', kind=kind) }}" class="month-filter">
    <input name="month" value="{{ month }}" placeholder="YYYY-MM">
    <button type="submit">Show</button>
  </form>
  <div class="table-wrap">
  <table>
  {% if rows %}
    <thead>
      <tr>{% for k in rows[0].keys() %}<th>{{ k }}</th>{% endfor %}</tr>
    </thead>
    <tbody>
    {% for r in rows %}
      <tr>{% for v in r.values() %}<td>{{ v }}</td>{% endfor %}</tr>
    {% endfor %}
    </tbody>
  {% else %}
    <tr><td class="empty">No rows for this period.</td></tr>
  {% endif %}
  </table>
  </div>
</div>

{% elif view == 'error' %}
<div class="card">
  <h2 style="color:var(--danger)">Not allowed</h2>
  <p>{{ message }}</p>
  <p style="margin-top:1rem"><a class="btn" href="{{ url_for('home') }}">Back to home</a></p>
</div>
{% endif %}

{% if user %}
<p class="footer-note">Payroll &amp; Attendance · DBMS Project</p>
{% endif %}
</div>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(debug=True)

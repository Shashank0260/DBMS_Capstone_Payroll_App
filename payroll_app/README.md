# Payroll & Attendance System

A small DBMS project: one database, one set of business rules, two interfaces
(command line and web). Both interfaces call the same functions in `payroll.py`.

## Files

| File | Purpose |
|---|---|
| `schema.sql` | Tables, primary/foreign keys, CHECK rules, and triggers (Phase 1 and 2) |
| `payroll.py` | Business logic, access control, transactions, reports, CLI (Phases 2 to 4) |
| `web.py` | Flask web app with role-based pages (Phase 5) |
| `test_payroll.py` | 31 unit tests: valid, invalid, boundary, security, transaction cases |
| (separate) `Payroll_Report/REPORT.md` | Project report, delivered outside this code folder |

## Setup

Python 3.9+ is needed. Flask is only needed for the web app.

```bash
pip install flask          # web app only
```

## Command line

```bash
python payroll.py init                     # create payroll.db and the admin login
python payroll.py seed                     # 12 employees, 3 months of data, payroll run
python payroll.py --as admin employees     # list employees (asks for password)
python payroll.py --as admin attend 3 2026-11-02 10:20   # LATE (after 09:30)
python payroll.py --as admin attend 3 2026-11-03          # ABSENT (no check-in)
python payroll.py --as admin leave 9 1 2026-11-10 2026-11-12   # leave type 1 = Casual
python payroll.py --as admin payroll 3 2026-11            # needs a row for every working day that month
python payroll.py --as emp3 slip 3 2026-11                # employee sees own slip
python payroll.py --as admin report summary 2026-10       # attendance summary
python payroll.py --as admin report late 2026-10          # late-marks report
python payroll.py plan                     # query plan BEFORE the index
python payroll.py index                    # create the report index
python payroll.py plan                     # query plan AFTER the index
python test_payroll.py                     # run the test suite
```

## Web app

```bash
python web.py
```

Open http://127.0.0.1:5000

- HR/Admin (`admin` / `admin123`): employees, add employee, attendance, leave, payroll, reports.
- Employee (`emp1` to `emp12` / `emp123`): own attendance and own salary slips only.

## Demo logins and settings

| Setting | Default | Change with |
|---|---|---|
| Admin password | `admin123` | `ADMIN_PASSWORD` before `init` |
| Employee passwords | `emp123` | seed data only |
| Database file | `payroll.db` | `--db` (CLI) or `PAYROLL_DB` (web) |
| Web session key | random each start | `SECRET_KEY` |

## Business rules at a glance

- Check-in after 09:30 is LATE. Every 3 late marks equal 0.5 unpaid day.
- Absent or unrecorded working days are unpaid. Sunday is the weekly off.
- Approved leave is paid. Leave ranges cannot overlap. Attendance cannot be marked on leave days.
- Leave quota per leave type per calendar year (Casual 12, Sick 8, Earned 15).
- Tax uses simplified annual slabs (0% up to 3 lakh, 5%, 10%, 15%), shown per month.
- Each employee is paid once per month. Processed payroll cannot be edited or deleted.

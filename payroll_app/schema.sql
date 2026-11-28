-- Payroll & Attendance schema (SQLite).
-- This is the Phase 1 design. Every later phase uses it unchanged.

CREATE TABLE IF NOT EXISTS department (
    dept_id   INTEGER PRIMARY KEY,
    dept_name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS employee (
    emp_id       INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    dept_id      INTEGER NOT NULL REFERENCES department (dept_id),
    designation  TEXT NOT NULL,
    joining_date TEXT NOT NULL CHECK (joining_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'),
    is_active    INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

-- Login accounts. HR users have no employee link; EMPLOYEE users must have one.
CREATE TABLE IF NOT EXISTS app_user (
    user_id       INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('HR', 'EMPLOYEE')),
    emp_id        INTEGER UNIQUE REFERENCES employee (emp_id),
    CHECK ((role = 'EMPLOYEE' AND emp_id IS NOT NULL) OR (role = 'HR' AND emp_id IS NULL))
);

-- Salary history: one row per revision, valid from effective_from onward.
CREATE TABLE IF NOT EXISTS salary (
    salary_id      INTEGER PRIMARY KEY,
    emp_id         INTEGER NOT NULL REFERENCES employee (emp_id),
    basic          REAL NOT NULL CHECK (basic > 0),
    hra            REAL NOT NULL CHECK (hra >= 0),
    allowances     REAL NOT NULL CHECK (allowances >= 0),
    effective_from TEXT NOT NULL,
    UNIQUE (emp_id, effective_from)
);

-- One row per employee per day. UNIQUE blocks duplicate entries.
CREATE TABLE IF NOT EXISTS attendance (
    att_id   INTEGER PRIMARY KEY,
    emp_id   INTEGER NOT NULL REFERENCES employee (emp_id),
    att_date TEXT NOT NULL,
    check_in TEXT,
    status   TEXT NOT NULL CHECK (status IN ('PRESENT', 'LATE', 'ABSENT')),
    UNIQUE (emp_id, att_date),
    CHECK ((status = 'ABSENT' AND check_in IS NULL) OR (status <> 'ABSENT' AND check_in IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS leave_type (
    leave_type_id     INTEGER PRIMARY KEY,
    name              TEXT NOT NULL UNIQUE,
    max_days_per_year INTEGER NOT NULL CHECK (max_days_per_year > 0)
);

CREATE TABLE IF NOT EXISTS leave_request (
    leave_id      INTEGER PRIMARY KEY,
    emp_id        INTEGER NOT NULL REFERENCES employee (emp_id),
    leave_type_id INTEGER NOT NULL REFERENCES leave_type (leave_type_id),
    from_date     TEXT NOT NULL,
    to_date       TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'APPROVED' CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
    CHECK (to_date >= from_date)
);

-- Processed payroll. Stored values, so old slips never change when rules change.
CREATE TABLE IF NOT EXISTS payroll (
    payroll_id    INTEGER PRIMARY KEY,
    emp_id        INTEGER NOT NULL REFERENCES employee (emp_id),
    pay_month     TEXT NOT NULL CHECK (pay_month GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]'),
    gross         REAL NOT NULL CHECK (gross >= 0),
    lop_deduction REAL NOT NULL CHECK (lop_deduction >= 0),
    tax           REAL NOT NULL CHECK (tax >= 0),
    net_pay       REAL NOT NULL CHECK (net_pay >= 0),
    days_present  INTEGER NOT NULL,
    days_late     INTEGER NOT NULL,
    days_on_leave INTEGER NOT NULL,
    days_absent   INTEGER NOT NULL,
    UNIQUE (emp_id, pay_month)
);

-- Reference data
INSERT OR IGNORE INTO department (dept_name) VALUES ('Engineering'), ('HR'), ('Finance'), ('QA');
INSERT OR IGNORE INTO leave_type (name, max_days_per_year)
    VALUES ('Casual Leave', 12), ('Sick Leave', 8), ('Earned Leave', 15);

-- Triggers: business rules the database itself enforces.

-- Approved leave ranges may not overlap for the same employee (insert).
CREATE TRIGGER IF NOT EXISTS trg_leave_no_overlap_ins
BEFORE INSERT ON leave_request
WHEN NEW.status = 'APPROVED' AND EXISTS (
    SELECT 1 FROM leave_request o
    WHERE o.emp_id = NEW.emp_id AND o.status = 'APPROVED'
      AND NEW.from_date <= o.to_date AND NEW.to_date >= o.from_date)
BEGIN
    SELECT RAISE(ABORT, 'Overlapping approved leave for this employee');
END;

-- Same rule on update (the row itself is excluded from the check).
CREATE TRIGGER IF NOT EXISTS trg_leave_no_overlap_upd
BEFORE UPDATE ON leave_request
WHEN NEW.status = 'APPROVED' AND EXISTS (
    SELECT 1 FROM leave_request o
    WHERE o.emp_id = NEW.emp_id AND o.status = 'APPROVED' AND o.leave_id <> NEW.leave_id
      AND NEW.from_date <= o.to_date AND NEW.to_date >= o.from_date)
BEGIN
    SELECT RAISE(ABORT, 'Overlapping approved leave for this employee');
END;

-- Nobody can be marked present on a day that is already approved leave.
CREATE TRIGGER IF NOT EXISTS trg_att_not_on_leave
BEFORE INSERT ON attendance
WHEN EXISTS (
    SELECT 1 FROM leave_request l
    WHERE l.emp_id = NEW.emp_id AND l.status = 'APPROVED'
      AND NEW.att_date BETWEEN l.from_date AND l.to_date)
BEGIN
    SELECT RAISE(ABORT, 'Attendance cannot be marked on an approved leave day');
END;

-- A processed payroll record is permanent (audit trail).
CREATE TRIGGER IF NOT EXISTS trg_payroll_no_update
BEFORE UPDATE ON payroll
BEGIN
    SELECT RAISE(ABORT, 'Processed payroll is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_payroll_no_delete
BEFORE DELETE ON payroll
BEGIN
    SELECT RAISE(ABORT, 'Processed payroll cannot be deleted');
END;

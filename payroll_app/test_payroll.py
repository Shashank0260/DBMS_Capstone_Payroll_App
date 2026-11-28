"""
Test suite for the Payroll & Attendance core. Run:  python test_payroll.py
Each test runs on a fresh in-memory database.
"""
import sqlite3
import unittest

import payroll as P


class Base(unittest.TestCase):
    def setUp(self):
        self.con = P.connect(":memory:")
        P.init_db(self.con)
        self.hr = P.login(self.con, "admin", "admin123")
        self.dept = self.con.execute("SELECT MIN(dept_id) FROM department").fetchone()[0]
        self.lt = {r["name"]: r["leave_type_id"] for r in self.con.execute("SELECT * FROM leave_type")}
        self.emp = self.hire(50000, 20000, 10000)           # gross 80,000

    def hire(self, basic, hra=0, allow=0, joining="2026-01-05"):
        return P.add_employee(self.con, self.hr, "Test User", self.dept, "Engineer",
                              joining, basic, hra, allow, password="pw123")

    def mark_month(self, emp_id, month="2026-10", check_in="09:00"):
        first, last = P.parse_month(month)
        for d in P.working_days(first, last):
            P.mark_attendance(self.con, self.hr, emp_id, d.isoformat(), check_in)


class SalaryTests(Base):
    def test_full_attendance_net_pay_and_tax(self):
        self.mark_month(self.emp)
        res = P.run_payroll(self.con, self.hr, self.emp, "2026-10")
        self.assertEqual(res["gross"], 80000)
        self.assertEqual(res["lop_deduction"], 0)
        self.assertEqual(res["tax"], 4500)           # annual 9.6L -> 54,000 tax -> 4,500 a month
        self.assertEqual(res["net_pay"], 75500)

    def test_absence_and_late_penalty(self):
        first, last = P.parse_month("2026-10")
        days = P.working_days(first, last)
        P.mark_attendance(self.con, self.hr, self.emp, days[0].isoformat())            # 1 absent
        for d in days[1:4]:
            P.mark_attendance(self.con, self.hr, self.emp, d.isoformat(), "10:00")     # 3 late
        for d in days[4:]:
            P.mark_attendance(self.con, self.hr, self.emp, d.isoformat(), "09:00")
        res = P.run_payroll(self.con, self.hr, self.emp, "2026-10")
        # 1 absent + 3 lates (= 0.5 day) = 1.5 unpaid days
        expected_lop = round(80000 / len(days) * 1.5, 2)
        self.assertAlmostEqual(res["lop_deduction"], expected_lop, places=2)
        self.assertEqual((res["days_absent"], res["days_late"]), (1, 3))

    def test_duplicate_payroll_run_rejected(self):
        self.mark_month(self.emp)
        P.run_payroll(self.con, self.hr, self.emp, "2026-10")
        with self.assertRaises(P.PayrollError):
            P.run_payroll(self.con, self.hr, self.emp, "2026-10")

    def test_processed_payroll_is_immutable(self):
        self.mark_month(self.emp)
        P.run_payroll(self.con, self.hr, self.emp, "2026-10")
        with self.assertRaises(sqlite3.DatabaseError):
            self.con.execute("UPDATE payroll SET net_pay = 0")
        with self.assertRaises(sqlite3.DatabaseError):
            self.con.execute("DELETE FROM payroll")


class BoundaryTests(Base):
    def test_zero_basic_rejected(self):
        with self.assertRaises(P.PayrollError):
            self.hire(0)

    def test_negative_basic_rejected(self):
        with self.assertRaises(P.PayrollError):
            self.hire(-1)

    def test_negative_allowance_rejected(self):
        with self.assertRaises(P.PayrollError):
            self.hire(50000, 0, -1)

    def test_zero_hra_and_allowances_allowed(self):
        self.assertIsNotNone(self.hire(30000, 0, 0))

    def test_database_rejects_negative_salary_directly(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute("INSERT INTO salary (emp_id, basic, hra, allowances, effective_from) "
                             "VALUES (?, -5, 0, 0, '2026-01-01')", (self.emp,))

    def test_tax_threshold(self):
        self.assertEqual(P.monthly_tax(25000), 0)         # annual 3L: exactly the first limit
        self.assertGreater(P.monthly_tax(26000), 0)       # just above it

    def test_check_in_at_cutoff_is_present_and_one_minute_later_is_late(self):
        self.assertEqual(P.mark_attendance(self.con, self.hr, self.emp, "2026-10-05", "09:30"), "PRESENT")
        self.assertEqual(P.mark_attendance(self.con, self.hr, self.emp, "2026-10-06", "09:31"), "LATE")

    def test_leave_quota_exact_limit(self):
        # Casual leave allows 12 days: 12 is fine, the 13th is not.
        P.apply_leave(self.con, self.hr, self.emp, self.lt["Casual Leave"], "2026-01-01", "2026-01-12")
        with self.assertRaises(P.PayrollError):
            P.apply_leave(self.con, self.hr, self.emp, self.lt["Casual Leave"], "2026-01-20", "2026-01-20")

    def test_mid_month_joiner_not_charged_before_joining(self):
        eid = self.hire(60000, joining="2026-10-15")
        first, last = P.parse_month("2026-10")
        for d in P.working_days(first, last):
            if d.isoformat() >= "2026-10-15":
                P.mark_attendance(self.con, self.hr, eid, d.isoformat(), "09:00")
        res = P.run_payroll(self.con, self.hr, eid, "2026-10")
        self.assertEqual(res["lop_deduction"], 0)
        self.assertEqual(res["days_absent"], 0)

    def test_month_before_joining_has_no_payroll(self):
        eid = self.hire(60000, joining="2026-10-15")
        with self.assertRaises(P.PayrollError):
            P.run_payroll(self.con, self.hr, eid, "2026-09")


class ValidationTests(Base):
    def test_duplicate_attendance_rejected(self):
        P.mark_attendance(self.con, self.hr, self.emp, "2026-10-05", "09:00")
        with self.assertRaises(P.PayrollError):
            P.mark_attendance(self.con, self.hr, self.emp, "2026-10-05", "09:10")

    def test_attendance_on_leave_day_rejected(self):
        P.apply_leave(self.con, self.hr, self.emp, self.lt["Casual Leave"], "2026-10-05", "2026-10-06")
        with self.assertRaises(P.PayrollError):
            P.mark_attendance(self.con, self.hr, self.emp, "2026-10-05", "09:00")

    def test_overlapping_approved_leave_rejected(self):
        P.apply_leave(self.con, self.hr, self.emp, self.lt["Casual Leave"], "2026-10-05", "2026-10-06")
        with self.assertRaises(P.PayrollError):
            P.apply_leave(self.con, self.hr, self.emp, self.lt["Casual Leave"], "2026-10-06", "2026-10-07")

    def test_reversed_leave_dates_rejected(self):
        with self.assertRaises(P.PayrollError):
            P.apply_leave(self.con, self.hr, self.emp, self.lt["Casual Leave"], "2026-10-10", "2026-10-05")

    def test_bad_check_in_rejected(self):
        for bad in ["25:99", "9am", ""]:
            with self.subTest(value=bad), self.assertRaises(P.PayrollError):
                P.mark_attendance(self.con, self.hr, self.emp, "2026-10-05", bad)

    def test_bad_month_rejected(self):
        with self.assertRaises(P.PayrollError):
            P.parse_month("2026-13")

    def test_unknown_employee_rejected(self):
        with self.assertRaises(P.PayrollError):
            P.mark_attendance(self.con, self.hr, 999, "2026-10-05", "09:00")


class SecurityTests(Base):
    def setUp(self):
        super().setUp()
        self.emp2 = self.hire(60000)
        self.emp_user = P.login(self.con, f"emp{self.emp}", "pw123")
        self.mark_month(self.emp)
        self.mark_month(self.emp2)
        P.run_payroll(self.con, self.hr, self.emp, "2026-10")
        P.run_payroll(self.con, self.hr, self.emp2, "2026-10")

    def test_employee_cannot_mark_attendance(self):
        with self.assertRaises(PermissionError):
            P.mark_attendance(self.con, self.emp_user, self.emp, "2026-11-02", "09:00")

    def test_employee_cannot_run_payroll(self):
        with self.assertRaises(PermissionError):
            P.run_payroll(self.con, self.emp_user, self.emp, "2026-09")

    def test_employee_cannot_add_employee_or_leave(self):
        with self.assertRaises(PermissionError):
            P.add_employee(self.con, self.emp_user, "X", self.dept, "Y", "2026-01-01", 1000)
        with self.assertRaises(PermissionError):
            P.apply_leave(self.con, self.emp_user, self.emp, self.lt["Sick Leave"], "2026-11-02", "2026-11-02")

    def test_employee_cannot_see_colleague_records(self):
        with self.assertRaises(PermissionError):
            P.get_slip(self.con, self.emp_user, self.emp2, "2026-10")
        with self.assertRaises(PermissionError):
            P.attendance_for(self.con, self.emp_user, self.emp2, "2026-10")

    def test_employee_can_see_own_records(self):
        self.assertEqual(P.get_slip(self.con, self.emp_user, self.emp, "2026-10")["net_pay"], 75500)
        first, last = P.parse_month("2026-10")
        self.assertEqual(len(P.attendance_for(self.con, self.emp_user, self.emp, "2026-10")),
                         len(P.working_days(first, last)))

    def test_employee_cannot_run_reports(self):
        with self.assertRaises(PermissionError):
            P.attendance_summary(self.con, self.emp_user, "2026-10")
        with self.assertRaises(PermissionError):
            P.late_report(self.con, self.emp_user, "2026-10")

    def test_wrong_password_rejected(self):
        self.assertIsNone(P.login(self.con, f"emp{self.emp}", "wrong"))
        self.assertIsNone(P.login(self.con, "nobody", "x"))


class TransactionTests(Base):
    def test_failed_payroll_rolls_back_cleanly(self):
        # Employee with no salary: payroll must fail, store nothing, and leave the connection usable.
        eid = self.con.execute(
            "INSERT INTO employee (name, dept_id, designation, joining_date) "
            "VALUES ('No Salary', ?, 'Engineer', '2026-01-05')", (self.dept,)).lastrowid
        with self.assertRaises(P.PayrollError):
            P.run_payroll(self.con, self.hr, eid, "2026-10")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM payroll WHERE emp_id = ?", (eid,)).fetchone()[0], 0)
        self.assertFalse(self.con.in_transaction)
        P.mark_attendance(self.con, self.hr, eid, "2026-10-01", "09:00")   # connection still works

    def test_failed_leave_insert_leaves_no_partial_row(self):
        P.apply_leave(self.con, self.hr, self.emp, self.lt["Casual Leave"], "2026-10-05", "2026-10-06")
        before = self.con.execute("SELECT COUNT(*) FROM leave_request").fetchone()[0]
        with self.assertRaises(P.PayrollError):
            P.apply_leave(self.con, self.hr, self.emp, self.lt["Casual Leave"], "2026-10-06", "2026-10-07")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM leave_request").fetchone()[0], before)
        self.assertFalse(self.con.in_transaction)


class ReportTests(Base):
    def test_late_report_and_summary(self):
        for d in ["2026-10-05", "2026-10-06", "2026-10-07"]:
            P.mark_attendance(self.con, self.hr, self.emp, d, "10:15")
        P.mark_attendance(self.con, self.hr, self.emp, "2026-10-08", "09:05")
        rows = P.late_report(self.con, self.hr, "2026-10")
        self.assertEqual(rows[0]["late_count"], 3)
        me = [r for r in P.attendance_summary(self.con, self.hr, "2026-10") if r["emp_id"] == self.emp][0]
        self.assertEqual((me["present"], me["late"], me["absent"]), (1, 3, 0))


if __name__ == "__main__":
    unittest.main(verbosity=2)

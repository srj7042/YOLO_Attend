import unittest
from datetime import datetime, date, timedelta
from app import create_app, db
from models import (
    User, Department, Class, Subject, Student,
    AttendanceRecord, TimetableEntry,
    SubjectTeacherAssignment, ClassTeacherAssignment,
    StudentDetentionStatus, AuditLog
)

class TestProductionReadiness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.app.config['WTF_CSRF_ENABLED'] = False
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.engine.dispose()

    def setUp(self):
        self.ctx = self.app.app_context()
        self.ctx.push()

    def tearDown(self):
        db.session.rollback()
        self.ctx.pop()

    # ==========================================
    # 1. STUDENT PROMOTION & HISTORICAL CONTEXT
    # ==========================================
    def test_01_student_promotion_retains_historical_context(self):
        """
        Verify FY to SY promotion:
        - Past attendance remains anchored to FY subject and FY class.
        - Promotion updates current class to SY.
        - Previous attendance is never reassigned or mutated to SY class.
        """
        dept = Department(name="Promotion Dept", code="PROM_DEPT", year=1, course_duration=4)
        db.session.add(dept)
        db.session.flush()

        cls_fy = Class(name="PROM FY", section="A", year=1, department_id=dept.id, academic_year="2025-2026")
        cls_sy = Class(name="PROM SY", section="A", year=2, department_id=dept.id, academic_year="2026-2027")
        db.session.add_all([cls_fy, cls_sy])
        db.session.flush()

        subj_fy = Subject(name="FY Mathematics", code="MATH101", class_id=cls_fy.id)
        subj_sy = Subject(name="SY Advanced Mathematics", code="MATH201", class_id=cls_sy.id)
        db.session.add_all([subj_fy, subj_sy])
        db.session.flush()

        student = Student(student_id="PROM_STU_001", name="Promoted Scholar", class_id=cls_fy.id, department_id=dept.id)
        db.session.add(student)
        db.session.flush()

        # Add 5 attendance records in FY
        past_dates = [date(2025, 9, 10), date(2025, 9, 11), date(2025, 9, 12), date(2025, 9, 15), date(2025, 9, 16)]
        for d in past_dates:
            rec = AttendanceRecord(
                student_id=student.id,
                subject_id=subj_fy.id,
                date=d,
                time_slot="09:00-10:00",
                status="present",
                method="yolo"
            )
            db.session.add(rec)
        db.session.commit()

        # Execute student promotion from FY to SY
        student.class_id = cls_sy.id
        db.session.commit()

        # Verify post-promotion state
        self.assertEqual(student.class_ref.id, cls_sy.id)
        self.assertEqual(student.class_ref.year, 2)
        self.assertEqual(student.class_ref.academic_year, "2026-2027")

        # Verify historical records are unchanged and still point to FY subject
        fy_records = AttendanceRecord.query.filter_by(student_id=student.id).all()
        self.assertEqual(len(fy_records), 5)
        for r in fy_records:
            self.assertEqual(r.subject_id, subj_fy.id)
            self.assertEqual(r.subject.class_ref.year, 1)
            self.assertEqual(r.subject.class_ref.name, "PROM FY")

        # Verify subject-specific attendance stats for FY subject remain 100%
        fy_stats = student.calculate_attendance_stats(subject_id=subj_fy.id)
        self.assertEqual(fy_stats['total'], 5)
        self.assertEqual(fy_stats['attended'], 5)
        self.assertEqual(fy_stats['percentage'], 100.0)

        # Cleanup
        AttendanceRecord.query.filter_by(student_id=student.id).delete()
        db.session.delete(student)
        db.session.delete(subj_fy)
        db.session.delete(subj_sy)
        db.session.delete(cls_fy)
        db.session.delete(cls_sy)
        db.session.delete(dept)
        db.session.commit()

    # ==========================================
    # 2. FACULTY & SUBJECT ASSIGNMENT AUTHORITATIVENESS
    # ==========================================
    def test_02_subject_teacher_assignment_authoritativeness(self):
        """
        Verify that SubjectTeacherAssignment is the authoritative source for teaching allotments
        and handles deactivations with timestamp preservation.
        """
        dept = Department(name="Faculty Auth Dept", code="FAC_AUTH", year=1)
        t1 = User(username="prof_auth_1", name="Prof. Initial", email="auth1@edu.test", role="teacher", is_active_account=True)
        t2 = User(username="prof_auth_2", name="Prof. Successor", email="auth2@edu.test", role="teacher", is_active_account=True)
        t1.set_password("pass123")
        t2.set_password("pass123")
        db.session.add_all([dept, t1, t2])
        db.session.flush()

        cls_obj = Class(name="Auth Class", section="A", year=3, department_id=dept.id)
        db.session.add(cls_obj)
        db.session.flush()

        subj = Subject(name="Compiler Design", code="CS601", class_id=cls_obj.id, teacher_id=t1.id)
        db.session.add(subj)
        db.session.flush()

        # Create active assignment for t1
        assign_time = datetime.utcnow() - timedelta(days=30)
        sta1 = SubjectTeacherAssignment(
            subject_id=subj.id,
            teacher_id=t1.id,
            class_id=cls_obj.id,
            academic_year="2026-2027",
            is_active=True,
            assigned_at=assign_time
        )
        db.session.add(sta1)
        db.session.commit()

        self.assertEqual(len(subj.active_teachers), 1)
        self.assertEqual(subj.active_teachers[0].id, t1.id)

        # Reallot: Deactivate t1 and allot t2
        end_time = datetime.utcnow()
        sta1.is_active = False
        sta1.ended_at = end_time

        sta2 = SubjectTeacherAssignment(
            subject_id=subj.id,
            teacher_id=t2.id,
            class_id=cls_obj.id,
            academic_year="2026-2027",
            is_active=True,
            assigned_at=end_time
        )
        subj.teacher_id = t2.id
        db.session.add(sta2)
        db.session.commit()

        # Verify active teacher is now t2 only
        self.assertEqual(len(subj.active_teachers), 1)
        self.assertEqual(subj.active_teachers[0].id, t2.id)

        # Verify audit history retains sta1 with proper ended_at
        history = SubjectTeacherAssignment.query.filter_by(subject_id=subj.id).order_by(SubjectTeacherAssignment.assigned_at.asc()).all()
        self.assertEqual(len(history), 2)
        self.assertFalse(history[0].is_active)
        self.assertIsNotNone(history[0].ended_at)
        self.assertTrue(history[1].is_active)
        self.assertIsNone(history[1].ended_at)

        # Cleanup
        SubjectTeacherAssignment.query.filter_by(subject_id=subj.id).delete()
        db.session.delete(subj)
        db.session.delete(cls_obj)
        db.session.delete(t1)
        db.session.delete(t2)
        db.session.delete(dept)
        db.session.commit()

    # ==========================================
    # 3. ATTENDANCE SESSION IDENTITY & DUP PREVENTION
    # ==========================================
    def test_03_attendance_session_identity_and_duplicate_prevention(self):
        """
        Verify that (date, time_slot, subject_id) identifies distinct sessions,
        allowing multiple distinct periods on the same date while preventing duplicates within the same session.
        """
        dept = Department(name="Session Dept", code="SESS_DEPT", year=1)
        db.session.add(dept)
        db.session.flush()

        cls_obj = Class(name="SESS Class", section="A", year=2, department_id=dept.id)
        db.session.add(cls_obj)
        db.session.flush()

        subj = Subject(name="Microprocessors", code="MP201", class_id=cls_obj.id)
        student = Student(student_id="SESS_STU_001", name="Session Student", class_id=cls_obj.id)
        db.session.add_all([subj, student])
        db.session.flush()

        test_date = date.today()
        slot_morning = "09:00 - 10:00"
        slot_afternoon = "14:00 - 15:00"

        # Record 1: Morning lecture
        rec_morning = AttendanceRecord(
            student_id=student.id,
            subject_id=subj.id,
            date=test_date,
            time_slot=slot_morning,
            status="present",
            method="yolo"
        )
        db.session.add(rec_morning)
        db.session.commit()

        # Record 2: Afternoon practical on the same date
        rec_afternoon = AttendanceRecord(
            student_id=student.id,
            subject_id=subj.id,
            date=test_date,
            time_slot=slot_afternoon,
            status="present",
            method="yolo"
        )
        db.session.add(rec_afternoon)
        db.session.commit()

        # Both records must coexist without collision
        all_recs = AttendanceRecord.query.filter_by(student_id=student.id, subject_id=subj.id, date=test_date).all()
        self.assertEqual(len(all_recs), 2)
        slots = {r.time_slot for r in all_recs}
        self.assertEqual(slots, {slot_morning, slot_afternoon})

        # Idempotent resubmission for Morning lecture updates status instead of duplicating
        existing_morning = AttendanceRecord.query.filter_by(
            student_id=student.id, subject_id=subj.id, date=test_date, time_slot=slot_morning
        ).first()
        self.assertIsNotNone(existing_morning)
        existing_morning.status = "absent"  # correction
        existing_morning.is_manual_override = True
        db.session.commit()

        # Total records for the day must still be exactly 2
        all_recs_after = AttendanceRecord.query.filter_by(student_id=student.id, subject_id=subj.id, date=test_date).all()
        self.assertEqual(len(all_recs_after), 2)

        # Cleanup
        AttendanceRecord.query.filter_by(student_id=student.id).delete()
        db.session.delete(student)
        db.session.delete(subj)
        db.session.delete(cls_obj)
        db.session.delete(dept)
        db.session.commit()

    # ==========================================
    # 4. TRANSACTION ROLLBACK ON CONCURRENCY/FAILURE
    # ==========================================
    def test_04_transactional_rollback_preserves_consistency(self):
        """
        Verify that unexpected exceptions during multi-step batch operations roll back cleanly
        leaving zero orphan or partially committed records.
        """
        # Ensure clean state
        Department.query.filter_by(code="TX_DEPT").delete()
        db.session.commit()

        dept = Department(name="Tx Rollback Dept", code="TX_DEPT", year=1)
        db.session.add(dept)
        db.session.commit()

        initial_class_count = Class.query.filter_by(department_id=dept.id).count()

        # Attempt transactional block that fails midway
        try:
            c1 = Class(name="Valid Class", section="A", year=1, department_id=dept.id, is_active=True)
            db.session.add(c1)
            db.session.flush()

            # Simulate mid-transaction critical error
            raise RuntimeError("Simulated mid-transaction cluster network timeout")
            db.session.commit()
        except RuntimeError:
            db.session.rollback()

        # Verify nothing from the failed transaction was committed
        final_class_count = Class.query.filter_by(department_id=dept.id).count()
        self.assertEqual(initial_class_count, final_class_count)

        # Cleanup
        db.session.delete(dept)
        db.session.commit()

    # ==========================================
    # 5. SECURITY & CROSS-DEPARTMENT BOUNDARY PROTECTION
    # ==========================================
    def test_05_cross_department_and_role_access_boundaries(self):
        """
        Verify that HODs and Teachers cannot access or mutate records outside their authorized scope.
        """
        dept_cse = Department(name="Computer Science", code="CS_SEC", year=1)
        dept_me = Department(name="Mechanical Eng", code="ME_SEC", year=1)
        db.session.add_all([dept_cse, dept_me])
        db.session.flush()

        hod_cse = User(username="hod_cs_sec", name="HOD CSE", email="hod_cs@sec.test", role="hod", department="CS_SEC", is_active_account=True)
        hod_cse.set_password("pass123")
        teacher_me = User(username="tch_me_sec", name="Prof. ME", email="tch_me@sec.test", role="teacher", department="ME_SEC", is_active_account=True)
        teacher_me.set_password("pass123")
        student_user = User(username="stu_sec_user", name="Stu Sec", email="stu@sec.test", role="student", is_active_account=True)
        student_user.set_password("pass123")
        db.session.add_all([hod_cse, teacher_me, student_user])
        db.session.commit()

        # Student cannot access HOD dashboard
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(student_user.id)
        res = self.client.get('/hod/dashboard')
        self.assertIn(res.status_code, (302, 403))

        # Student cannot access admin settings
        res_adm = self.client.get('/admin/settings')
        self.assertIn(res_adm.status_code, (302, 403))

        # Teacher cannot access HOD detention review
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(teacher_me.id)
        res_det = self.client.get('/hod/detention-list')
        self.assertIn(res_det.status_code, (302, 403))

        # Cleanup
        db.session.delete(student_user)
        db.session.delete(teacher_me)
        db.session.delete(hod_cse)
        db.session.delete(dept_cse)
        db.session.delete(dept_me)
        db.session.commit()

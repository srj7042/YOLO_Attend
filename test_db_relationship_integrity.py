import unittest
from datetime import datetime, date
from app import create_app, db
from models import (
    User, Department, Class, Subject, Student,
    AttendanceRecord, TimetableEntry,
    SubjectTeacherAssignment, ClassTeacherAssignment,
    StudentTrainingImage, PhotoVerificationRequest
)

class TestDatabaseRelationshipIntegrity(unittest.TestCase):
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

    def test_01_all_foreign_keys_point_to_valid_parents(self):
        """Verify that every child record in the database references an existing parent."""
        for c in Class.query.all():
            self.assertIsNotNone(c.department, f"Class {c.id} missing department {c.department_id}")

        for s in Student.query.all():
            self.assertIsNotNone(s.class_ref, f"Student {s.id} missing class {s.class_id}")
            if s.department_id:
                self.assertIsNotNone(s.department, f"Student {s.id} missing department {s.department_id}")

        for sub in Subject.query.all():
            self.assertIsNotNone(sub.class_ref, f"Subject {sub.id} missing class {sub.class_id}")
            if sub.teacher_id:
                self.assertIsNotNone(sub.teacher, f"Subject {sub.id} missing teacher {sub.teacher_id}")

        for cta in ClassTeacherAssignment.query.all():
            self.assertIsNotNone(cta.class_ref, f"CTA {cta.id} missing class {cta.class_id}")
            self.assertIsNotNone(cta.teacher, f"CTA {cta.id} missing teacher {cta.teacher_id}")

        for sta in SubjectTeacherAssignment.query.all():
            self.assertIsNotNone(sta.subject, f"STA {sta.id} missing subject {sta.subject_id}")
            self.assertIsNotNone(sta.teacher, f"STA {sta.id} missing teacher {sta.teacher_id}")
            self.assertIsNotNone(sta.class_ref, f"STA {sta.id} missing class {sta.class_id}")

        for tte in TimetableEntry.query.all():
            self.assertIsNotNone(tte.department, f"TTE {tte.id} missing department {tte.department_id}")
            self.assertIsNotNone(tte.class_ref, f"TTE {tte.id} missing class {tte.class_id}")
            self.assertIsNotNone(tte.subject, f"TTE {tte.id} missing subject {tte.subject_id}")
            self.assertIsNotNone(tte.teacher, f"TTE {tte.id} missing teacher {tte.teacher_id}")

        for ar in AttendanceRecord.query.all():
            self.assertIsNotNone(ar.student, f"Attendance {ar.id} missing student {ar.student_id}")
            self.assertIsNotNone(ar.subject, f"Attendance {ar.id} missing subject {ar.subject_id}")
            if ar.marked_by:
                self.assertIsNotNone(User.query.get(ar.marked_by), f"Attendance {ar.id} marked_by {ar.marked_by} not found")

    def test_02_multiple_divisions_in_same_year_and_department(self):
        """Verify that a department supports multiple divisions/sections for the same academic year."""
        dept = Department(name="Division Test Dept", code="DIVTEST", year=1, course_duration=4)
        db.session.add(dept)
        db.session.flush()

        div_a = Class(name="DIVTEST001 Division A", section="A", year=1, department_id=dept.id, is_active=True)
        div_b = Class(name="DIVTEST001 Division B", section="B", year=1, department_id=dept.id, is_active=True)
        db.session.add_all([div_a, div_b])
        db.session.commit()

        classes = Class.query.filter_by(department_id=dept.id, year=1).all()
        self.assertEqual(len(classes), 2)
        sections = {c.section for c in classes}
        self.assertEqual(sections, {"A", "B"})

        # Clean up
        Class.query.filter_by(department_id=dept.id).delete()
        db.session.delete(dept)
        db.session.commit()

    def test_03_faculty_multi_subject_and_multi_department_assignments(self):
        """Verify that a faculty can be assigned to multiple subjects across distinct departments."""
        dept1 = Department(name="Dept Alpha", code="D_ALPHA", year=1)
        dept2 = Department(name="Dept Beta", code="D_BETA", year=1)
        faculty = User(username="fac_poly", name="Dr. Polymath", email="poly@test.edu", role="teacher", is_active_account=True)
        faculty.set_password("pass123")
        db.session.add_all([dept1, dept2, faculty])
        db.session.flush()

        c1 = Class(name="Alpha Class", section="A", year=2, department_id=dept1.id)
        c2 = Class(name="Beta Class", section="B", year=3, department_id=dept2.id)
        db.session.add_all([c1, c2])
        db.session.flush()

        s1 = Subject(name="Alpha Theory", code="AT201", class_id=c1.id)
        s2 = Subject(name="Beta Lab", code="BL301", class_id=c2.id)
        db.session.add_all([s1, s2])
        db.session.flush()

        sta1 = SubjectTeacherAssignment(subject_id=s1.id, teacher_id=faculty.id, class_id=c1.id, is_active=True)
        sta2 = SubjectTeacherAssignment(subject_id=s2.id, teacher_id=faculty.id, class_id=c2.id, is_active=True)
        db.session.add_all([sta1, sta2])
        db.session.commit()

        workload = faculty.workload_summary
        self.assertEqual(workload['active_subjects_count'], 2)
        self.assertIn("Alpha Theory", workload['active_subject_names'])
        self.assertIn("Beta Lab", workload['active_subject_names'])

        # Clean up
        SubjectTeacherAssignment.query.filter_by(teacher_id=faculty.id).delete()
        db.session.delete(s1)
        db.session.delete(s2)
        db.session.delete(c1)
        db.session.delete(c2)
        db.session.delete(faculty)
        db.session.delete(dept1)
        db.session.delete(dept2)
        db.session.commit()

    def test_04_timetable_conflict_prevention_engine(self):
        """Verify that timetable conflict detection prevents teacher, class, and room double-bookings."""
        dept = Department(name="TT Dept", code="TTDEPT", year=1)
        teacher = User(username="tt_prof", name="Prof. Clock", email="clock@tt.edu", role="teacher", is_active_account=True)
        teacher.set_password("pass123")
        db.session.add_all([dept, teacher])
        db.session.flush()

        c1 = Class(name="TT Class 1", section="A", year=1, department_id=dept.id)
        c2 = Class(name="TT Class 2", section="B", year=1, department_id=dept.id)
        db.session.add_all([c1, c2])
        db.session.flush()

        s1 = Subject(name="Math", code="M101", class_id=c1.id)
        s2 = Subject(name="Physics", code="P101", class_id=c2.id)
        db.session.add_all([s1, s2])
        db.session.flush()

        slot1 = TimetableEntry(
            department_id=dept.id, class_id=c1.id, subject_id=s1.id, teacher_id=teacher.id,
            day_of_week="Monday", period_number=1, start_time="09:00", end_time="10:00",
            room_number="Room 101", academic_year="2026-2027", is_active=True
        )
        db.session.add(slot1)
        db.session.commit()

        # Try scheduling same teacher in a different class at the same time
        conflicts = TimetableEntry.check_conflicts(
            teacher_id=teacher.id, class_id=c2.id, day_of_week="Monday", period_number=1, room_number="Room 102"
        )
        self.assertTrue(any("Faculty Conflict" in c for c in conflicts))

        # Try scheduling same room for another class at the same time
        conflicts_room = TimetableEntry.check_conflicts(
            teacher_id=None, class_id=c2.id, day_of_week="Monday", period_number=1, room_number="Room 101"
        )
        self.assertTrue(any("Room Conflict" in c for c in conflicts_room))

        # Clean up
        TimetableEntry.query.filter_by(department_id=dept.id).delete()
        db.session.delete(s1)
        db.session.delete(s2)
        db.session.delete(c1)
        db.session.delete(c2)
        db.session.delete(teacher)
        db.session.delete(dept)
        db.session.commit()

    def test_05_student_biometric_encoding_storage_and_integrity(self):
        """Verify that multi-vector face embeddings serialize and deserialize cleanly without loss."""
        dept = Department(name="Bio Dept", code="BIODEPT", year=1)
        cls_obj = Class(name="Bio Class", section="A", year=1, department=dept)
        student = Student(student_id="STU_BIO_01", name="Bio Student", class_ref=cls_obj, department=dept)
        db.session.add_all([dept, cls_obj, student])
        db.session.flush()

        # Simulate 2 face encodings (each 128-dimensional vector)
        mock_embedding_1 = [0.123456] * 128
        mock_embedding_2 = [-0.654321] * 128
        student.set_encoding([mock_embedding_1, mock_embedding_2])
        student.training_status = "Trained"
        db.session.commit()

        retrieved = Student.query.get(student.id)
        self.assertTrue(retrieved.has_embeddings)
        self.assertEqual(retrieved.status_label, "Trained")
        encs = retrieved.get_encoding()
        self.assertEqual(len(encs), 2)
        self.assertEqual(len(encs[0]), 128)
        self.assertAlmostEqual(encs[0][0], 0.123456, places=5)
        self.assertAlmostEqual(encs[1][0], -0.654321, places=5)

        # Clean up
        db.session.delete(student)
        db.session.delete(cls_obj)
        db.session.delete(dept)
        db.session.commit()

    def test_06_student_promotion_preserves_historical_attendance(self):
        """Verify that promoting a student to a new class retains past attendance linked to earlier subjects."""
        dept = Department(name="Progression Dept", code="PROGDEPT", year=1)
        cls_yr1 = Class(name="PROG001 FY", section="A", year=1, department=dept)
        cls_yr2 = Class(name="PROG002 SY", section="A", year=2, department=dept)
        student = Student(student_id="STU_PROG_01", name="Progressive Student", class_ref=cls_yr1, department=dept)
        subj_yr1 = Subject(name="Programming in C", code="CS101", class_ref=cls_yr1)
        subj_yr2 = Subject(name="Data Structures", code="CS201", class_ref=cls_yr2)
        db.session.add_all([dept, cls_yr1, cls_yr2, student, subj_yr1, subj_yr2])
        db.session.flush()

        # Record attendance in Year 1
        att_y1 = AttendanceRecord(
            student_id=student.id, subject_id=subj_yr1.id, date=date(2025, 9, 15),
            status="present", method="yolo", ai_confidence=0.95
        )
        db.session.add(att_y1)
        db.session.commit()

        # Promote student to Year 2
        student.class_id = cls_yr2.id
        db.session.commit()

        # Verify Year 1 attendance is still linked to student and points to CS101
        records = AttendanceRecord.query.filter_by(student_id=student.id).all()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].subject_id, subj_yr1.id)
        self.assertEqual(records[0].subject.name, "Programming in C")
        self.assertEqual(records[0].subject.class_ref.year, 1)
        self.assertEqual(student.class_ref.year, 2)

        # Clean up
        AttendanceRecord.query.filter_by(student_id=student.id).delete()
        db.session.delete(student)
        db.session.delete(subj_yr1)
        db.session.delete(subj_yr2)
        db.session.delete(cls_yr1)
        db.session.delete(cls_yr2)
        db.session.delete(dept)
        db.session.commit()

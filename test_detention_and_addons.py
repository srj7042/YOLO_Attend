import unittest
import io
import json
from datetime import datetime, date
from app import create_app
from extensions import db
from models import (
    User, Department, Class, Subject, Student, AttendanceRecord,
    SubjectTeacherAssignment, TimetableEntry, StudentDetentionStatus
)

class TestDetentionAndAddons(unittest.TestCase):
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
        self._cleanup()

        # Seed Department (get or create)
        self.dept = Department.query.filter_by(code="CSE").first()
        if not self.dept:
            self.dept = Department(name="Computer Science & Engineering", code="CSE")
            db.session.add(self.dept)
            db.session.commit()

        # Seed Class (get or create)
        self.cls = Class.query.filter_by(name="Third Year Addon", section="A").first()
        if not self.cls:
            self.cls = Class(name="Third Year Addon", section="A", department_id=self.dept.id)
            db.session.add(self.cls)
            db.session.commit()

        # Seed Users (HOD and Teacher)
        self.hod = User(
            username="hod_cse_addon",
            role="hod",
            name="Dr. Alan Turing",
            email="hod_addon@test.edu",
            department="CSE"
        )
        self.hod.set_password("password123")

        self.teacher = User(
            username="teacher_cse_addon",
            role="teacher",
            name="Prof. Ada Lovelace",
            email="teacher_addon@test.edu",
            department="CSE"
        )
        self.teacher.set_password("password123")

        db.session.add_all([self.hod, self.teacher])
        db.session.commit()

        # Seed Subject & Assignment
        self.subject = Subject(
            name="Advanced AI & Vision",
            code="CS701",
            class_id=self.cls.id,
            credits=4
        )
        db.session.add(self.subject)
        db.session.commit()

        assign = SubjectTeacherAssignment(
            subject_id=self.subject.id,
            teacher_id=self.teacher.id,
            class_id=self.cls.id,
            is_active=True
        )
        db.session.add(assign)
        db.session.commit()

        # Seed Students: Student 1 (Good attendance > 80%), Student 2 (Defaulter < 75%)
        self.student1 = Student(
            name="John Regular",
            student_id="CSE2026001",
            roll_number="01",
            class_id=self.cls.id,
            department_id=self.dept.id
        )
        self.student2 = Student(
            name="Mark Defaulter",
            student_id="CSE2026002",
            roll_number="02",
            class_id=self.cls.id,
            department_id=self.dept.id
        )
        db.session.add_all([self.student1, self.student2])
        db.session.commit()

    def _cleanup(self):
        try:
            StudentDetentionStatus.query.filter(StudentDetentionStatus.teacher_remark.like('%faculty%') | StudentDetentionStatus.teacher_remark.like('%Chronic%')).delete(synchronize_session=False)
            AttendanceRecord.query.filter(AttendanceRecord.student_id.in_([s.id for s in Student.query.filter(Student.student_id.in_(['CSE2026001', 'CSE2026002'])).all()])).delete(synchronize_session=False)
            TimetableEntry.query.filter(TimetableEntry.day_of_week == 'Monday').delete(synchronize_session=False)
            Student.query.filter(Student.student_id.in_(['CSE2026001', 'CSE2026002'])).delete(synchronize_session=False)
            SubjectTeacherAssignment.query.filter(SubjectTeacherAssignment.subject_id.in_([s.id for s in Subject.query.filter_by(code='CS701').all()])).delete(synchronize_session=False)
            Subject.query.filter_by(code='CS701').delete(synchronize_session=False)
            User.query.filter(User.username.in_(['hod_cse_addon', 'teacher_cse_addon'])).delete(synchronize_session=False)
            Class.query.filter_by(name='Third Year', section='A').delete(synchronize_session=False)
            Department.query.filter_by(code='CSE').delete(synchronize_session=False)
            db.session.commit()
        except Exception:
            db.session.rollback()

    def tearDown(self):
        self._cleanup()
        self.ctx.pop()

    def login(self, username, password="password123"):
        self.client.get('/auth/logout', follow_redirects=True)
        return self.client.post('/auth/login', data={
            'username': username,
            'password': password
        }, follow_redirects=True)

    def test_attendance_stats_and_defaulter_calculation(self):
        """Test calculation of attendance stats and automatic < 75% defaulter detection."""
        # 4 sessions conducted:
        # student1 present in 4/4 (100%)
        # student2 present in 1/4 (25%) -> defaulter
        for day in range(1, 5):
            d = date(2026, 10, day)
            r1 = AttendanceRecord(
                student_id=self.student1.id,
                subject_id=self.subject.id,
                date=d,
                status='present',
                is_finalized=True
            )
            r2 = AttendanceRecord(
                student_id=self.student2.id,
                subject_id=self.subject.id,
                date=d,
                status='present' if day == 1 else 'absent',
                is_finalized=True
            )
            db.session.add_all([r1, r2])
        db.session.commit()

        stats1 = self.student1.calculate_attendance_stats(self.subject.id)
        stats2 = self.student2.calculate_attendance_stats(self.subject.id)

        self.assertEqual(stats1['total'], 4)
        self.assertEqual(stats1['attended'], 4)
        self.assertEqual(stats1['percentage'], 100.0)
        self.assertFalse(stats1['is_defaulter'])

        self.assertEqual(stats2['total'], 4)
        self.assertEqual(stats2['attended'], 1)
        self.assertEqual(stats2['percentage'], 25.0)
        self.assertTrue(stats2['is_defaulter'])

    def test_teacher_defaulter_draft_submission(self):
        """Test Teacher review console for defaulters and submitting draft to HOD."""
        # Seed attendance making student2 a defaulter
        for day in range(1, 5):
            d = date(2026, 10, day)
            db.session.add(AttendanceRecord(
                student_id=self.student2.id,
                subject_id=self.subject.id,
                date=d,
                status='absent',
                is_finalized=True
            ))
        db.session.commit()

        self.login("teacher_cse_addon")

        # GET defaulters draft page
        resp = self.client.get(f'/teacher/defaulters/{self.subject.id}')
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Mark Defaulter', resp.data)
        self.assertIn(b'Defaulter Draft', resp.data)

        # POST teacher recommendation remarks to HOD
        resp_post = self.client.post(f'/teacher/defaulters/{self.subject.id}', data={
            f'flag_{self.student2.id}': 'on',
            f'remark_{self.student2.id}': 'Chronic unexcused absenteeism. Recommended for detention.'
        }, follow_redirects=True)
        self.assertEqual(resp_post.status_code, 200)

        # Verify StudentDetentionStatus record created with PENDING_HOD
        det_rec = StudentDetentionStatus.query.filter_by(
            student_id=self.student2.id,
            subject_id=self.subject.id
        ).first()
        self.assertIsNotNone(det_rec)
        self.assertTrue(det_rec.teacher_recommended)
        self.assertIn("Chronic unexcused", det_rec.teacher_remark)
        self.assertEqual(det_rec.hod_status, 'PENDING_HOD')
        self.assertFalse(det_rec.is_locked)

    def test_hod_detention_authority_actions(self):
        """Test HOD review console, detain/exempt decisions, locking, and Exam Cell CSV export."""
        # Create a pending detention status
        det_rec = StudentDetentionStatus(
            student_id=self.student2.id,
            department_id=self.dept.id,
            class_id=self.cls.id,
            subject_id=self.subject.id,
            attendance_percentage=25.0,
            total_lectures=4,
            attended_lectures=1,
            teacher_recommended=True,
            teacher_remark='Recommended by faculty',
            hod_status='PENDING_HOD'
        )
        db.session.add(det_rec)
        db.session.commit()

        self.login("hod_cse_addon")

        # 1. GET HOD Detention Console
        resp = self.client.get('/hod/detention-list')
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Mark Defaulter', resp.data)
        self.assertIn(b'PENDING HOD', resp.data)

        # 2. HOD officially detains student
        resp_detain = self.client.post('/hod/detention-list', data={
            'student_id': str(self.student2.id),
            'action': 'detain',
            'hod_remark': 'Statutory detention approved for university exams'
        }, follow_redirects=True)
        self.assertEqual(resp_detain.status_code, 200)

        db.session.refresh(det_rec)
        self.assertEqual(det_rec.hod_status, 'DETAINED')
        self.assertEqual(det_rec.reviewed_by_hod_id, self.hod.id)

        # 3. HOD grants grace exemption
        resp_exempt = self.client.post('/hod/detention-list', data={
            'student_id': str(self.student2.id),
            'action': 'exempt',
            'hod_remark': 'Approved medical certificate from civil hospital'
        }, follow_redirects=True)
        self.assertEqual(resp_exempt.status_code, 200)

        db.session.refresh(det_rec)
        self.assertEqual(det_rec.hod_status, 'EXEMPTED')

        # 4. HOD locks official list
        resp_lock = self.client.post('/hod/detention-list', data={
            'action': 'lock_all'
        }, follow_redirects=True)
        self.assertEqual(resp_lock.status_code, 200)

        db.session.refresh(det_rec)
        self.assertTrue(det_rec.is_locked)

        # 5. Export CSV for Exam Cell
        resp_csv = self.client.get('/hod/detention-list?export=csv')
        self.assertEqual(resp_csv.status_code, 200)
        self.assertIn('text/csv', resp_csv.headers['Content-Type'])
        csv_text = resp_csv.data.decode('utf-8')
        self.assertIn('OFFICIAL DEPARTMENT DETENTION LIST', csv_text)
        self.assertIn('Mark Defaulter', csv_text)
        self.assertIn('EXEMPTED', csv_text)

    def test_cybervidya_monthly_register_and_csv_export(self):
        """Test CyberVidya style monthly matrix, syllabus topics ledger, and CSV export."""
        # Record attendance with topic covered
        d1 = date(2026, 10, 5)
        d2 = date(2026, 10, 6)
        r1 = AttendanceRecord(
            student_id=self.student1.id,
            subject_id=self.subject.id,
            date=d1,
            status='present',
            time_slot='09:00 - 10:00',
            topic_covered='Introduction to FaceNet & Deep Embeddings',
            is_finalized=True
        )
        r2 = AttendanceRecord(
            student_id=self.student1.id,
            subject_id=self.subject.id,
            date=d2,
            status='present',
            time_slot='10:00 - 11:00',
            topic_covered='YOLOv8 Class Attendance Pipeline Integration',
            is_finalized=True
        )
        db.session.add_all([r1, r2])
        db.session.commit()

        self.login("teacher_cse_addon")

        # 1. HTML A4 Print-Ready View
        resp = self.client.get(f'/teacher/monthly-register/{self.subject.id}?year=2026&month=10')
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'CyberVidya Monthly Attendance', resp.data)
        self.assertIn(b'Introduction to FaceNet &amp; Deep Embeddings', resp.data)
        self.assertIn(b'John Regular', resp.data)

        # 2. CSV Export
        resp_csv = self.client.get(f'/teacher/monthly-register/{self.subject.id}?year=2026&month=10&format=csv')
        self.assertEqual(resp_csv.status_code, 200)
        self.assertIn('text/csv', resp_csv.headers['Content-Type'])
        csv_content = resp_csv.data.decode('utf-8')
        self.assertIn('Monthly Attendance Register', csv_content)
        self.assertIn('LECTURE SYLLABUS COVERAGE LEDGER', csv_content)
        self.assertIn('Introduction to FaceNet', csv_content)

    def test_timetable_clash_detection_engine(self):
        """Test detection of teacher, room, and class overlaps."""
        # Create an existing timetable slot: Monday Period 1 in Room 301
        entry = TimetableEntry(
            department_id=self.dept.id,
            class_id=self.cls.id,
            subject_id=self.subject.id,
            teacher_id=self.teacher.id,
            day_of_week='Monday',
            period_number=1,
            start_time='09:00',
            end_time='10:00',
            room_number='Room 301',
            is_active=True
        )
        db.session.add(entry)
        db.session.commit()

        # 1. Clash: Same teacher, same day, same period
        clashes = TimetableEntry.check_conflicts(
            teacher_id=self.teacher.id,
            class_id=None,
            day_of_week='Monday',
            period_number=1,
            room_number='Room 999'
        )
        self.assertTrue(any('Faculty Conflict' in c for c in clashes))

        # 2. Clash: Same room, same day, same period
        clashes_room = TimetableEntry.check_conflicts(
            teacher_id=None,
            class_id=None,
            day_of_week='Monday',
            period_number=1,
            room_number='Room 301'
        )
        self.assertTrue(any('Room Conflict' in c for c in clashes_room))

        # 3. Clash: Same class, same day, same period
        clashes_class = TimetableEntry.check_conflicts(
            teacher_id=None,
            class_id=self.cls.id,
            day_of_week='Monday',
            period_number=1,
            room_number='Room 999'
        )
        self.assertTrue(any('Class Conflict' in c for c in clashes_class))

        # 4. No Clash: Different period
        no_clashes = TimetableEntry.check_conflicts(
            teacher_id=self.teacher.id,
            class_id=self.cls.id,
            day_of_week='Monday',
            period_number=2,
            room_number='Room 301'
        )
        self.assertEqual(len(no_clashes), 0)

        # 5. Exclude self on update
        self_clashes = TimetableEntry.check_conflicts(
            teacher_id=self.teacher.id,
            class_id=self.cls.id,
            day_of_week='Monday',
            period_number=1,
            room_number='Room 301',
            exclude_id=entry.id
        )
        self.assertEqual(len(self_clashes), 0)

    def test_bulk_timetable_csv_upload_with_clashes(self):
        """Test HOD bulk timetable CSV onboarding with automated conflict rejection."""
        # Seed an existing timetable entry
        entry = TimetableEntry(
            department_id=self.dept.id,
            class_id=self.cls.id,
            subject_id=self.subject.id,
            teacher_id=self.teacher.id,
            day_of_week='Monday',
            period_number=1,
            start_time='09:00',
            end_time='10:00',
            room_number='Room 301',
            is_active=True
        )
        db.session.add(entry)
        db.session.commit()

        self.login("hod_cse_addon")

        # CSV with 1 conflicting row (Monday Period 1) and 1 valid row (Monday Period 2)
        csv_data = (
            "day,period,start_time,end_time,class,subject_code,teacher,room\n"
            f"Monday,1,09:00,10:00,Third Year Addon,CS701,{self.teacher.username},Room 301\n"
            f"Monday,2,10:00,11:00,Third Year Addon,CS701,{self.teacher.username},Room 302\n"
        )
        file_obj = (io.BytesIO(csv_data.encode('utf-8')), 'timetable.csv')

        resp = self.client.post('/hod/upload-timetable-csv', data={
            'timetable_csv': file_obj
        }, content_type='multipart/form-data', follow_redirects=True)

        self.assertEqual(resp.status_code, 200)

        # Verified that Period 2 was successfully inserted
        slot2 = TimetableEntry.query.filter_by(
            day_of_week='Monday',
            period_number=2,
            room_number='Room 302'
        ).first()
        self.assertIsNotNone(slot2)
        self.assertEqual(slot2.teacher_id, self.teacher.id)

if __name__ == '__main__':
    unittest.main()

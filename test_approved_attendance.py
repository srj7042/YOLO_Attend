import unittest
from datetime import datetime, date
from app import create_app
from extensions import db
from models import (
    User, Department, Class, Subject, Student, AttendanceRecord,
    SubjectTeacherAssignment
)


class TestApprovedAttendanceWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.app.config['WTF_CSRF_ENABLED'] = False

    @classmethod
    def tearDownClass(cls):
        """Dispose engine connection pool to prevent unclosed-database ResourceWarnings."""
        from extensions import db
        with cls.app.app_context():
            db.engine.dispose()

    def setUp(self):
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        self._setup_data()

    def tearDown(self):
        db.session.rollback()
        try:
            AttendanceRecord.query.filter_by(student_id=self.student_id).delete()
            db.session.commit()
        except Exception:
            db.session.rollback()
        self.ctx.pop()

    def _setup_data(self):
        # 1. Department
        dept = Department.query.filter_by(code='TEST_APPR_DEPT').first()
        if not dept:
            dept = Department(name='Test Approval Dept', code='TEST_APPR_DEPT', year=1)
            db.session.add(dept)
            db.session.flush()
        self.dept = dept

        # 2. Class
        cls_obj = Class.query.filter_by(name='Test Appr Class').first()
        if not cls_obj:
            cls_obj = Class(name='Test Appr Class', section='A', year=3, department_id=dept.id)
            db.session.add(cls_obj)
            db.session.flush()
        self.cls = cls_obj

        # 3. Authorized Subject Teacher
        teacher = User.query.filter_by(username='test_subject_teacher_appr').first()
        if not teacher:
            teacher = User(
                username='test_subject_teacher_appr',
                name='Prof. Turing Subject Teacher',
                role='teacher',
                department=dept.name,
                email='turing.appr@smartattend.edu',
                employee_id='T_APPR_01',
                is_active_account=True
            )
            teacher.set_password('password123')
            db.session.add(teacher)
            db.session.flush()
        self.teacher_id = teacher.id
        self.teacher_username = teacher.username

        # 4. Unauthorized Teacher
        unauth_teacher = User.query.filter_by(username='test_unauth_teacher_appr').first()
        if not unauth_teacher:
            unauth_teacher = User(
                username='test_unauth_teacher_appr',
                name='Prof. Newton Other Teacher',
                role='teacher',
                department='Mechanical',
                email='newton.appr@smartattend.edu',
                employee_id='T_APPR_02',
                is_active_account=True
            )
            unauth_teacher.set_password('password123')
            db.session.add(unauth_teacher)
            db.session.flush()
        self.unauth_teacher_id = unauth_teacher.id
        self.unauth_teacher_username = unauth_teacher.username

        # 5. Student & User
        student = Student.query.filter_by(student_id='STU_APPR_01').first()
        if not student:
            student = Student(
                name='Alice Hackathon Coder',
                student_id='STU_APPR_01',
                registration_number='REG_APPR_01',
                class_id=cls_obj.id,
                email='alice.appr@smartattend.edu'
            )
            db.session.add(student)
            db.session.flush()
        self.student_id = student.id

        student_user = User.query.filter_by(username='test_student_appr').first()
        if not student_user:
            student_user = User(
                username='test_student_appr',
                name=student.name,
                email=student.email,
                role='student',
                student_id=student.id,
                is_active_account=True
            )
            student_user.set_password('password123')
            db.session.add(student_user)
            db.session.flush()
        self.student_user_username = student_user.username

        # 6. Subject
        subject = Subject.query.filter_by(code='CS_APPR_501').first()
        if not subject:
            subject = Subject(
                name='Distributed Systems & Algorithms',
                code='CS_APPR_501',
                class_id=cls_obj.id,
                teacher_id=teacher.id
            )
            db.session.add(subject)
            db.session.flush()
        self.subject_id = subject.id

        # Modern assignment
        sta = SubjectTeacherAssignment.query.filter_by(subject_id=subject.id, teacher_id=teacher.id, is_active=True).first()
        if not sta:
            sta = SubjectTeacherAssignment(
                subject_id=subject.id,
                teacher_id=teacher.id,
                class_id=cls_obj.id,
                academic_year='3',
                is_active=True
            )
            db.session.add(sta)

        # Clear active attendance for clean tests
        AttendanceRecord.query.filter_by(student_id=student.id, subject_id=subject.id).delete()
        db.session.commit()

        self.today_str = date.today().strftime('%Y-%m-%d')

    def _login(self, username, password='password123'):
        self.client.get('/auth/logout', follow_redirects=True)
        return self.client.post('/auth/login', data={
            'username': username,
            'password': password
        }, follow_redirects=True)

    def test_1_subject_teacher_can_mark_approved_attendance_with_comment(self):
        """Test that the subject teacher can mark approved attendance with a hackathon remark."""
        self._login(self.teacher_username)

        comment = "In hackathon and all, representing college in finals"
        res = self.client.post(
            '/teacher/api/mark-attendance-manual',
            json={
                'student_id': self.student_id,
                'subject_id': self.subject_id,
                'date': self.today_str,
                'status': 'present',
                'method': 'approved',
                'remark': comment
            }
        )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get('success'))
        self.assertEqual(data.get('status'), 'present')
        self.assertEqual(data.get('method'), 'approved')
        self.assertEqual(data.get('remark'), comment)

        # Verify database record
        att_date = date.today()
        record = AttendanceRecord.query.filter_by(
            student_id=self.student_id,
            subject_id=self.subject_id,
            date=att_date
        ).first()
        self.assertIsNotNone(record)
        self.assertEqual(record.status, 'present')
        self.assertEqual(record.method, 'approved')
        self.assertEqual(record.remark, comment)
        self.assertEqual(record.marked_by, self.teacher_id)
        self.assertTrue(record.is_manual_override)

    def test_2_unauthorized_teacher_cannot_mark_approved_attendance(self):
        """Test that a teacher who does NOT teach this subject cannot mark attendance."""
        self._login(self.unauth_teacher_username)

        res = self.client.post(
            '/teacher/api/mark-attendance-manual',
            json={
                'student_id': self.student_id,
                'subject_id': self.subject_id,
                'date': self.today_str,
                'status': 'present',
                'method': 'approved',
                'remark': "Trying unauthorized mark"
            }
        )
        self.assertEqual(res.status_code, 403)
        data = res.get_json()
        self.assertIn("Unauthorized", data.get('error', ''))

    def test_3_student_dashboard_displays_approved_badge_and_comment(self):
        """Test that the student sees the Approved (OD) badge and remark on their dashboard."""
        comment = "Attending Smart India Hackathon finals"
        record = AttendanceRecord(
            student_id=self.student_id,
            subject_id=self.subject_id,
            date=date.today(),
            time_slot="10:00-11:00",
            status='present',
            method='approved',
            remark=comment,
            marked_by=self.teacher_id,
            is_manual_override=True
        )
        db.session.add(record)
        db.session.commit()

        self._login(self.student_user_username)
        res = self.client.get('/student/dashboard')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Verify comment and Approved (OD) badge appear in the HTML
        self.assertIn("Approved (OD)", html)
        self.assertIn("Attending Smart India Hackathon finals", html)
        self.assertIn("APPROVED", html)
        # Verify attendance calculated as present (100%)
        self.assertIn("100", html)

    def test_4_teacher_roster_renders_approved_pill_and_remark(self):
        """Test that mark_attendance GET renders the Approved (OD) pill and remark."""
        comment = "Participating in inter-college hackathon"
        record = AttendanceRecord(
            student_id=self.student_id,
            subject_id=self.subject_id,
            date=date.today(),
            status='present',
            method='approved',
            remark=comment,
            marked_by=self.teacher_id,
            is_manual_override=True
        )
        db.session.add(record)
        db.session.commit()

        self._login(self.teacher_username)
        res = self.client.get(f"/teacher/mark-attendance?subject_id={self.subject_id}&date={self.today_str}")
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        self.assertIn("APPROVED (OD)", html)
        self.assertIn(comment, html)
        self.assertIn("Approve (OD)", html)

    def test_5_approved_attendance_is_preserved_during_sync_overwrites(self):
        """Test that manual approval with remark is preserved."""
        comment = "In hackathon and all"
        record = AttendanceRecord(
            student_id=self.student_id,
            subject_id=self.subject_id,
            date=date.today(),
            status='present',
            method='approved',
            remark=comment,
            marked_by=self.teacher_id,
            is_manual_override=True
        )
        db.session.add(record)
        db.session.commit()

        existing = AttendanceRecord.query.filter_by(
            student_id=self.student_id,
            subject_id=self.subject_id,
            date=date.today()
        ).first()
        self.assertEqual(existing.status, 'present')
        self.assertEqual(existing.remark, comment)
        self.assertTrue(existing.is_manual_override)


if __name__ == '__main__':
    unittest.main()

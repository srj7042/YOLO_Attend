"""
Automated Test Suite for:
1. Personal Timetable for Teacher and Faculty (/teacher/timetable, /teacher/api/my-timetable).
2. CyberVidya Style Attendance Marking (/teacher/api/mark-attendance-bulk, topic_covered, slot, 1-click marking).
3. Student Department-Wise Segregation (Student.department_id, effective_department_name, department filtering).
4. Department-Wise Allotment of Classes (/admin/allot-class-department, student & timetable cascade).
"""

import unittest
from datetime import datetime, date, timedelta
from app import create_app
from extensions import db
from models import (
    User, Department, Class, Subject, Student, AttendanceRecord,
    SubjectTeacherAssignment, ClassTeacherAssignment, TimetableEntry,
    AuditLog
)


class TestCyberVidyaAndTimetable(unittest.TestCase):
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
        self._setup_test_data()

    def tearDown(self):
        db.session.rollback()
        try:
            # Clean up test entities
            test_teachers = User.query.filter(User.username.in_(['test_faculty_cv', 'test_faculty_other'])).all()
            for t in test_teachers:
                TimetableEntry.query.filter_by(teacher_id=t.id).delete()
                AttendanceRecord.query.filter_by(marked_by=t.id).delete()
            if hasattr(self, 'cls') and self.cls:
                Student.query.filter_by(class_id=self.cls.id).delete()
                SubjectTeacherAssignment.query.filter_by(class_id=self.cls.id).delete()
                ClassTeacherAssignment.query.filter_by(class_id=self.cls.id).delete()
                Subject.query.filter_by(class_id=self.cls.id).delete()
                Class.query.filter_by(id=self.cls.id).delete()
            db.session.commit()
        except Exception:
            db.session.rollback()
        self.ctx.pop()

    def _setup_test_data(self):
        # 1. Departments (for segregation testing)
        dept_cse = Department.query.filter_by(code='TEST_CSE').first()
        if not dept_cse:
            dept_cse = Department(name='Test Computer Science & Engineering', code='TEST_CSE', year=1)
            db.session.add(dept_cse)
            db.session.flush()
        self.dept_cse = dept_cse

        dept_aiml = Department.query.filter_by(code='TEST_AIML').first()
        if not dept_aiml:
            dept_aiml = Department(name='Test Artificial Intelligence & Machine Learning', code='TEST_AIML', year=1)
            db.session.add(dept_aiml)
            db.session.flush()
        self.dept_aiml = dept_aiml

        # 2. Teachers
        teacher = User.query.filter_by(username='test_faculty_cv').first()
        if not teacher:
            teacher = User(
                username='test_faculty_cv',
                name='Prof. Charles Babbage',
                email='babbage@test.smartattend.edu',
                role='teacher',
                department=dept_cse.name,
                designation='Assistant Professor',
                is_active_account=True
            )
            teacher.set_password('pass123')
            db.session.add(teacher)
            db.session.flush()
        self.teacher = teacher
        self.teacher_id = teacher.id

        other_teacher = User.query.filter_by(username='test_faculty_other').first()
        if not other_teacher:
            other_teacher = User(
                username='test_faculty_other',
                name='Prof. Ada Lovelace',
                email='lovelace@test.smartattend.edu',
                role='teacher',
                department=dept_aiml.name,
                designation='Associate Professor',
                is_active_account=True
            )
            other_teacher.set_password('pass123')
            db.session.add(other_teacher)
            db.session.flush()
        self.other_teacher = other_teacher

        # Ensure isolated timetable state for test faculty
        TimetableEntry.query.filter(TimetableEntry.teacher_id.in_([teacher.id, other_teacher.id])).delete(synchronize_session=False)
        AttendanceRecord.query.filter(AttendanceRecord.marked_by.in_([teacher.id, other_teacher.id])).delete(synchronize_session=False)
        db.session.flush()

        # 3. Class allotted under CSE department
        cls_obj = Class(name='First Year CSE Test', section='A', year=1, department_id=dept_cse.id)
        db.session.add(cls_obj)
        db.session.flush()
        self.cls = cls_obj

        # 4. Subject under class
        subj = Subject(name='Test Advanced Algorithms', code='CS_TEST_101', class_id=cls_obj.id, credits=4, teacher_id=teacher.id)
        db.session.add(subj)
        db.session.flush()
        self.subject = subj

        # Subject Teacher Assignment
        sta = SubjectTeacherAssignment(
            subject_id=subj.id,
            teacher_id=teacher.id,
            class_id=cls_obj.id,
            academic_year='2026-2027',
            is_active=True
        )
        db.session.add(sta)

        # 5. Students with department segregation
        st1 = Student(
            student_id='TEST_ST_001',
            registration_number='TEST_ST_001',
            roll_number='101',
            name='Aarav Sharma',
            branch='Computer',
            class_id=cls_obj.id,
            department_id=dept_cse.id,
            email='aarav.sharma@test.edu'
        )
        st2 = Student(
            student_id='TEST_ST_002',
            registration_number='TEST_ST_002',
            roll_number='102',
            name='Diya Patel',
            branch='Computer',
            class_id=cls_obj.id,
            department_id=dept_cse.id,
            email='diya.patel@test.edu'
        )
        db.session.add_all([st1, st2])
        db.session.flush()
        self.st1 = st1
        self.st2 = st2

        # 6. Seed Timetable entries for teacher
        tte1 = TimetableEntry(
            department_id=dept_cse.id,
            class_id=cls_obj.id,
            subject_id=subj.id,
            teacher_id=teacher.id,
            day_of_week='Monday',
            period_number=1,
            start_time='09:00',
            end_time='10:00',
            room_number='Room 401',
            academic_year='2026-2027',
            is_active=True
        )
        tte2 = TimetableEntry(
            department_id=dept_cse.id,
            class_id=cls_obj.id,
            subject_id=subj.id,
            teacher_id=teacher.id,
            day_of_week='Wednesday',
            period_number=2,
            start_time='10:00',
            end_time='11:00',
            room_number='AI Lab 2',
            academic_year='2026-2027',
            is_active=True
        )
        # Entry for other teacher to verify isolation
        tte_other = TimetableEntry(
            department_id=dept_aiml.id,
            class_id=cls_obj.id,
            subject_id=subj.id,
            teacher_id=other_teacher.id,
            day_of_week='Monday',
            period_number=3,
            start_time='11:15',
            end_time='12:15',
            room_number='Room 202',
            academic_year='2026-2027',
            is_active=True
        )
        db.session.add_all([tte1, tte2, tte_other])
        db.session.commit()
        self.tte1 = tte1
        self.tte2 = tte2

    def test_01_personal_timetable_query_and_isolation(self):
        """Test teacher.get_personal_timetable() returns strictly the teacher's active entries."""
        babbage_entries = self.teacher.get_personal_timetable()
        self.assertEqual(len(babbage_entries), 2)
        days = [e.day_of_week for e in babbage_entries]
        self.assertIn('Monday', days)
        self.assertIn('Wednesday', days)

        # Ensure other teacher's timetable is completely isolated
        lovelace_entries = self.other_teacher.get_personal_timetable()
        self.assertEqual(len(lovelace_entries), 1)
        self.assertEqual(lovelace_entries[0].period_number, 3)

        # Day specific filter
        mon_entries = self.teacher.get_personal_timetable(day='Monday')
        self.assertEqual(len(mon_entries), 1)
        self.assertEqual(mon_entries[0].room_number, 'Room 401')

    def test_02_personal_timetable_web_view(self):
        """Test /teacher/timetable renders with personal timetable data and days."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher.id)

        res = self.client.get('/teacher/timetable')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn('Personal Timetable', html)
        self.assertIn('Prof. Charles Babbage', html)
        self.assertIn('Test Advanced Algorithms', html)
        self.assertIn('Room 401', html)
        self.assertIn('AI Lab 2', html)

    def test_03_my_timetable_api(self):
        """Test /teacher/api/my-timetable returns clean JSON data."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher.id)

        res = self.client.get('/teacher/api/my-timetable')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(len(data['entries']), 2)
        first = data['entries'][0]
        self.assertEqual(first['teacher_name'], 'Prof. Charles Babbage')
        self.assertIn('09:00', first['time_range'])

    def test_04_cybervidya_bulk_attendance_marking_success(self):
        """Test CyberVidya bulk attendance endpoint /teacher/api/mark-attendance-bulk."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher.id)

        today_str = date.today().strftime('%Y-%m-%d')
        payload = {
            'subject_id': self.subject.id,
            'date': today_str,
            'slot': 'Period 1 (09:00 - 10:00)',
            'topic_covered': 'Unit 1: Asymptotic Analysis and Big-O Notation',
            'records': [
                {'student_id': self.st1.id, 'status': 'present', 'remark': None},
                {'student_id': self.st2.id, 'status': 'present', 'remark': 'Attending Smart India Hackathon'}
            ]
        }

        res = self.client.post('/teacher/api/mark-attendance-bulk', json=payload)
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['total_updated'], 2)
        self.assertEqual(data['present_count'], 2)
        self.assertEqual(data['absent_count'], 0)
        self.assertEqual(data['od_count'], 1)
        self.assertEqual(data['topic_covered'], 'Unit 1: Asymptotic Analysis and Big-O Notation')

        # Verify database persistence
        r1 = AttendanceRecord.query.filter_by(student_id=self.st1.id, subject_id=self.subject.id).first()
        self.assertIsNotNone(r1)
        self.assertEqual(r1.status, 'present')
        self.assertEqual(r1.method, 'cybervidya_manual')
        self.assertEqual(r1.topic_covered, 'Unit 1: Asymptotic Analysis and Big-O Notation')
        self.assertEqual(r1.time_slot, 'Period 1 (09:00 - 10:00)')

        r2 = AttendanceRecord.query.filter_by(student_id=self.st2.id, subject_id=self.subject.id).first()
        self.assertIsNotNone(r2)
        self.assertEqual(r2.status, 'present')
        self.assertEqual(r2.method, 'approved')
        self.assertEqual(r2.remark, 'Attending Smart India Hackathon')

    def test_05_cybervidya_mark_all_absent_batch(self):
        """Test CyberVidya batch marking all absent."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher.id)

        today_str = date.today().strftime('%Y-%m-%d')
        payload = {
            'subject_id': self.subject.id,
            'date': today_str,
            'slot': 'Period 2 (10:00 - 11:00)',
            'topic_covered': 'Lab Practice Session',
            'records': [
                {'student_id': self.st1.id, 'status': 'absent', 'remark': None},
                {'student_id': self.st2.id, 'status': 'absent', 'remark': None}
            ]
        }

        res = self.client.post('/teacher/api/mark-attendance-bulk', json=payload)
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['present_count'], 0)
        self.assertEqual(data['absent_count'], 2)

        r1 = AttendanceRecord.query.filter_by(student_id=self.st1.id, subject_id=self.subject.id).first()
        self.assertEqual(r1.status, 'absent')

    def test_06_cybervidya_window_closed_validation(self):
        """Test that CyberVidya bulk marking enforces the 3-day window."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher.id)

        old_date_str = (date.today() - timedelta(days=10)).strftime('%Y-%m-%d')
        payload = {
            'subject_id': self.subject.id,
            'date': old_date_str,
            'records': [{'student_id': self.st1.id, 'status': 'present'}]
        }

        res = self.client.post('/teacher/api/mark-attendance-bulk', json=payload)
        self.assertEqual(res.status_code, 403)
        data = res.get_json()
        self.assertIn('Attendance window closed', data['error'])

    def test_07_student_department_wise_segregation(self):
        """Test Student model department_id and effective_department properties."""
        self.assertEqual(self.st1.department_id, self.dept_cse.id)
        self.assertEqual(self.st1.effective_department_name, self.dept_cse.name)
        self.assertEqual(self.st1.department_code, 'TEST_CSE')

        # Filter students by department
        cse_students = Student.query.filter_by(department_id=self.dept_cse.id).all()
        cse_ids = [s.id for s in cse_students]
        self.assertIn(self.st1.id, cse_ids)
        self.assertIn(self.st2.id, cse_ids)

        # Scoped to test class
        cls_cse_students = Student.query.filter_by(class_id=self.cls.id, department_id=self.dept_cse.id).all()
        self.assertEqual(len(cls_cse_students), 2)

        aiml_students = Student.query.filter_by(department_id=self.dept_aiml.id).all()
        aiml_ids = [s.id for s in aiml_students]
        self.assertNotIn(self.st1.id, aiml_ids)
        self.assertNotIn(self.st2.id, aiml_ids)

    def test_08_department_wise_class_allotment(self):
        """Test allotting / transferring a class to a department with student and timetable sync."""
        admin = User.query.filter_by(role='admin').first()
        self.assertIsNotNone(admin)

        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(admin.id)

        # Allot / move class from CSE to AIML department
        res = self.client.post('/admin/allot-class-department', data={
            'class_id': self.cls.id,
            'department_id': self.dept_aiml.id
        }, follow_redirects=False)

        self.assertEqual(res.status_code, 302)

        # Check that class department updated
        updated_cls = Class.query.get(self.cls.id)
        self.assertEqual(updated_cls.department_id, self.dept_aiml.id)

        # Check that students under this class also synced to AIML department
        updated_st1 = Student.query.get(self.st1.id)
        self.assertEqual(updated_st1.department_id, self.dept_aiml.id)
        self.assertEqual(updated_st1.effective_department_name, 'Test Artificial Intelligence & Machine Learning')

        # Check that timetable entries also synced to AIML department
        tte_check = TimetableEntry.query.filter_by(class_id=self.cls.id).all()
        for tte in tte_check:
            self.assertEqual(tte.department_id, self.dept_aiml.id)


if __name__ == '__main__':
    unittest.main()

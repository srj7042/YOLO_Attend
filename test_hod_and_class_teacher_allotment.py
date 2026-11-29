"""
Automated Test Suite for HOD Class Teacher Allotment & Class Teacher Subject Faculty Allotment Workflow.
Tests:
1. HOD successfully allots an eligible teacher as Class Teacher for a class.
2. Appointed Class Teacher receives in-app appointment notification.
3. Class Teacher has the power to allot subject-wise faculty to their designated class.
4. Non-Class-Teachers are rejected with unauthorized error when attempting to allot subject faculty.
5. Allotted subject faculty receives in-app notification and subject appears in available subjects.
6. Reassigning or deactivating subject faculty updates assignments and legacy fields properly.
"""

import unittest
from app import create_app
from extensions import db
from models import (
    User, Class, Subject, Department, ClassTeacherAssignment,
    SubjectTeacherAssignment, Notification, AuditLog
)

class TestHodAndClassTeacherAllotment(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.app.config['WTF_CSRF_ENABLED'] = False

    @classmethod
    def tearDownClass(cls):
        """Dispose engine connection pool to prevent unclosed-database ResourceWarnings."""
        from extensions import db
        from models import Department, Class, User, Subject, SubjectTeacherAssignment, ClassTeacherAssignment
        with cls.app.app_context():
            dept = Department.query.filter_by(code='TEST_DEPT_ALLOT').first()
            if dept:
                classes = Class.query.filter_by(department_id=dept.id).all()
                class_ids = [c.id for c in classes]
                if class_ids:
                    SubjectTeacherAssignment.query.filter(SubjectTeacherAssignment.class_id.in_(class_ids)).delete(synchronize_session=False)
                    ClassTeacherAssignment.query.filter(ClassTeacherAssignment.class_id.in_(class_ids)).delete(synchronize_session=False)
                    Subject.query.filter(Subject.class_id.in_(class_ids)).delete(synchronize_session=False)
                Class.query.filter_by(department_id=dept.id).delete()
                User.query.filter(User.username.in_(['test_teacher_allot_a', 'test_teacher_allot_b', 'test_teacher_allot_c', 'test_hod_allot'])).delete()
                db.session.delete(dept)
                db.session.commit()
            db.engine.dispose()

    def setUp(self):
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()
        self._setup_test_data()

    def tearDown(self):
        db.session.rollback()
        # Clean up test entities created
        if hasattr(self, 'class_x') and self.class_x:
            SubjectTeacherAssignment.query.filter_by(class_id=self.class_x.id).delete()
            ClassTeacherAssignment.query.filter_by(class_id=self.class_x.id).delete()
        if hasattr(self, 'class_y') and self.class_y:
            SubjectTeacherAssignment.query.filter_by(class_id=self.class_y.id).delete()
            ClassTeacherAssignment.query.filter_by(class_id=self.class_y.id).delete()
        db.session.commit()
        self.app_context.pop()

    def _setup_test_data(self):
        # 1. Department
        dept = Department.query.filter_by(code='TEST_DEPT_ALLOT').first()
        if not dept:
            dept = Department(name='Test Allotment Dept', code='TEST_DEPT_ALLOT', year=1)
            db.session.add(dept)
            db.session.flush()
        self.dept = dept

        # 2. Classes
        cls_x = Class.query.filter_by(name='Test Class Allot X').first()
        if not cls_x:
            cls_x = Class(name='Test Class Allot X', section='A', year=3, department_id=dept.id)
            db.session.add(cls_x)
            db.session.flush()
        self.class_x = cls_x

        cls_y = Class.query.filter_by(name='Test Class Allot Y').first()
        if not cls_y:
            cls_y = Class(name='Test Class Allot Y', section='B', year=3, department_id=dept.id)
            db.session.add(cls_y)
            db.session.flush()
        self.class_y = cls_y

        # 3. Subjects
        sub_algo = Subject.query.filter_by(name='Test Algorithms', class_id=cls_x.id).first()
        if not sub_algo:
            sub_algo = Subject(name='Test Algorithms', code='CS301', class_id=cls_x.id, credits=4)
            db.session.add(sub_algo)
            db.session.flush()
        self.sub_algo = sub_algo

        sub_db = Subject.query.filter_by(name='Test Databases', class_id=cls_x.id).first()
        if not sub_db:
            sub_db = Subject(name='Test Databases', code='CS302', class_id=cls_x.id, credits=3)
            db.session.add(sub_db)
            db.session.flush()
        self.sub_db = sub_db

        # 4. HOD User
        hod = User.query.filter_by(username='test_hod_allot').first()
        if not hod:
            hod = User(
                username='test_hod_allot',
                name='Dr. Test HOD',
                role='hod',
                department=dept.name,
                email='hod.allot@smartattend.edu',
                employee_id='HOD_ALLOT_01',
                is_active_account=True
            )
            hod.set_password('password123')
            db.session.add(hod)
            db.session.flush()
        else:
            hod.role = 'hod'
            hod.is_active_account = True
            hod.set_password('password123')
            db.session.commit()
        self.hod = hod

        # 5. Teacher A (to become Class Teacher of Class X)
        teacher_a = User.query.filter_by(username='test_teacher_allot_a').first()
        if not teacher_a:
            teacher_a = User(
                username='test_teacher_allot_a',
                name='Prof. Alpha Teacher',
                role='teacher',
                department=dept.name,
                email='alpha.allot@smartattend.edu',
                employee_id='T_ALLOT_A',
                is_active_account=True
            )
            teacher_a.set_password('password123')
            db.session.add(teacher_a)
            db.session.flush()
        else:
            teacher_a.role = 'teacher'
            teacher_a.is_active_account = True
            teacher_a.set_password('password123')
            db.session.commit()
        self.teacher_a = teacher_a

        # 6. Teacher B (colleague to be allotted as subject teacher for Algorithms)
        teacher_b = User.query.filter_by(username='test_teacher_allot_b').first()
        if not teacher_b:
            teacher_b = User(
                username='test_teacher_allot_b',
                name='Prof. Beta Faculty',
                role='teacher',
                department=dept.name,
                email='beta.allot@smartattend.edu',
                employee_id='T_ALLOT_B',
                is_active_account=True
            )
            teacher_b.set_password('password123')
            db.session.add(teacher_b)
            db.session.flush()
        else:
            teacher_b.role = 'teacher'
            teacher_b.is_active_account = True
            teacher_b.set_password('password123')
            db.session.commit()
        self.teacher_b = teacher_b

        # 7. Teacher C (unauthorized outsider teacher from different class)
        teacher_c = User.query.filter_by(username='test_teacher_allot_c').first()
        if not teacher_c:
            teacher_c = User(
                username='test_teacher_allot_c',
                name='Prof. Charlie NonCT',
                role='teacher',
                department=dept.name,
                email='charlie.allot@smartattend.edu',
                employee_id='T_ALLOT_C',
                is_active_account=True
            )
            teacher_c.set_password('password123')
            db.session.add(teacher_c)
            db.session.flush()
        else:
            teacher_c.role = 'teacher'
            teacher_c.is_active_account = True
            teacher_c.set_password('password123')
            db.session.commit()
        self.teacher_c = teacher_c

        # Clear any prior assignments for clean testing
        SubjectTeacherAssignment.query.filter_by(class_id=cls_x.id).delete()
        ClassTeacherAssignment.query.filter_by(class_id=cls_x.id).delete()
        SubjectTeacherAssignment.query.filter_by(class_id=cls_y.id).delete()
        ClassTeacherAssignment.query.filter_by(class_id=cls_y.id).delete()
        db.session.commit()

    def _login(self, username, password='password123'):
        self.client.get('/auth/logout', follow_redirects=True)
        return self.client.post('/auth/login', data={
            'username': username,
            'password': password
        }, follow_redirects=True)

    def test_01_hod_allots_class_teacher(self):
        """HOD allots a teacher as Class Teacher; verify assignment and notification."""
        self._login(self.hod.username)

        resp = self.client.post('/hod/assign-class-teacher', data={
            'class_id': self.class_x.id,
            'teacher_id': self.teacher_a.id,
            'academic_year': '2026-2027'
        }, follow_redirects=True)

        self.assertEqual(resp.status_code, 200)

        # Check DB assignment
        active_ct = ClassTeacherAssignment.query.filter_by(
            class_id=self.class_x.id,
            teacher_id=self.teacher_a.id,
            is_active=True
        ).first()
        self.assertIsNotNone(active_ct)
        self.assertEqual(self.class_x.current_class_teacher.id, self.teacher_a.id)

        # Verify teacher_a has is_class_teacher property true
        self.assertTrue(self.teacher_a.is_class_teacher)

        # Verify appointment notification sent
        notif = Notification.query.filter_by(
            user_id=self.teacher_a.id,
            title='Class Teacher Appointment'
        ).first()
        self.assertIsNotNone(notif)
        self.assertIn(self.class_x.full_name, notif.message)

    def test_02_class_teacher_allots_subject_faculty(self):
        """Class Teacher allots subject-wise faculty; verify assignment, notification, and subject availability."""
        # 1. First assign teacher_a as Class Teacher of Class X
        cta = ClassTeacherAssignment(
            class_id=self.class_x.id,
            teacher_id=self.teacher_a.id,
            is_active=True,
            assigned_by_id=self.hod.id
        )
        db.session.add(cta)
        db.session.commit()

        # 2. Login as Teacher A (Class Teacher)
        self._login(self.teacher_a.username)

        # 3. View class allotments page
        view_resp = self.client.get(f'/teacher/class-allotments/{self.class_x.id}')
        self.assertEqual(view_resp.status_code, 200)
        self.assertIn(b'Test Algorithms', view_resp.data)

        # 4. Class Teacher allots Teacher B to teach Algorithms
        allot_resp = self.client.post('/teacher/assign-subject-faculty', data={
            'class_id': self.class_x.id,
            'subject_id': self.sub_algo.id,
            'teacher_id': self.teacher_b.id,
            'academic_year': '2026-2027'
        }, follow_redirects=True)

        self.assertEqual(allot_resp.status_code, 200)

        # 5. Check SubjectTeacherAssignment record
        sta = SubjectTeacherAssignment.query.filter_by(
            subject_id=self.sub_algo.id,
            teacher_id=self.teacher_b.id,
            class_id=self.class_x.id,
            is_active=True
        ).first()
        self.assertIsNotNone(sta)
        self.assertEqual(sta.assigned_by_id, self.teacher_a.id)

        # 6. Check that Teacher B received in-app notification
        notif = Notification.query.filter_by(
            user_id=self.teacher_b.id,
            title='Subject Teaching Allotment'
        ).first()
        self.assertIsNotNone(notif)
        self.assertIn('Algorithms', notif.message)

        # 7. Check that subject appears in Teacher B's available subjects
        self._login(self.teacher_b.username)
        tb_resp = self.client.get('/teacher/classes', follow_redirects=True)
        self.assertEqual(tb_resp.status_code, 200)
        self.assertIn(b'Test Algorithms', tb_resp.data)

    def test_03_non_class_teacher_cannot_allot_faculty(self):
        """Unauthorized teacher who is NOT the Class Teacher cannot allot subject faculty."""
        # Teacher A is CT of Class X
        cta = ClassTeacherAssignment(
            class_id=self.class_x.id,
            teacher_id=self.teacher_a.id,
            is_active=True
        )
        db.session.add(cta)
        db.session.commit()

        # Login as Teacher C (NOT the Class Teacher)
        self._login(self.teacher_c.username)

        # Attempt to allot faculty to Class X's subject
        resp = self.client.post('/teacher/assign-subject-faculty', data={
            'class_id': self.class_x.id,
            'subject_id': self.sub_algo.id,
            'teacher_id': self.teacher_b.id,
            'academic_year': '2026-2027'
        }, follow_redirects=True)

        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Unauthorized', resp.data)

        # Verify no assignment was made by Teacher C
        sta = SubjectTeacherAssignment.query.filter_by(
            subject_id=self.sub_algo.id,
            teacher_id=self.teacher_b.id,
            assigned_by_id=self.teacher_c.id
        ).first()
        self.assertIsNone(sta)

    def test_04_class_teacher_reallot_and_deactivate(self):
        """Class Teacher reallots a subject to another teacher, deactivating the prior assignment."""
        cta = ClassTeacherAssignment(
            class_id=self.class_x.id,
            teacher_id=self.teacher_a.id,
            is_active=True
        )
        db.session.add(cta)
        db.session.commit()

        self._login(self.teacher_a.username)

        # Allot Teacher B to Databases
        self.client.post('/teacher/assign-subject-faculty', data={
            'class_id': self.class_x.id,
            'subject_id': self.sub_db.id,
            'teacher_id': self.teacher_b.id,
            'academic_year': '2026-2027'
        }, follow_redirects=True)

        sta_b = SubjectTeacherAssignment.query.filter_by(
            subject_id=self.sub_db.id,
            teacher_id=self.teacher_b.id,
            is_active=True
        ).first()
        self.assertIsNotNone(sta_b)

        # Now reallot Databases to Teacher C
        reallot_resp = self.client.post('/teacher/assign-subject-faculty', data={
            'class_id': self.class_x.id,
            'subject_id': self.sub_db.id,
            'teacher_id': self.teacher_c.id,
            'academic_year': '2026-2027'
        }, follow_redirects=True)
        self.assertEqual(reallot_resp.status_code, 200)

        # Verify Teacher B's assignment is now inactive
        sta_b_updated = SubjectTeacherAssignment.query.get(sta_b.id)
        self.assertFalse(sta_b_updated.is_active)
        self.assertIsNotNone(sta_b_updated.ended_at)

        # Verify Teacher C's assignment is active
        sta_c = SubjectTeacherAssignment.query.filter_by(
            subject_id=self.sub_db.id,
            teacher_id=self.teacher_c.id,
            is_active=True
        ).first()
        self.assertIsNotNone(sta_c)

        # Deactivate Teacher C's assignment
        deact_resp = self.client.post(f'/teacher/deactivate-subject-faculty/{sta_c.id}', data={
            'class_id': self.class_x.id
        }, follow_redirects=True)
        self.assertEqual(deact_resp.status_code, 200)

        sta_c_updated = SubjectTeacherAssignment.query.get(sta_c.id)
        self.assertFalse(sta_c_updated.is_active)

if __name__ == '__main__':
    unittest.main()

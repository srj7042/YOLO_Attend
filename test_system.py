"""
SmartAttend Automated End-to-End System & Route Audit Test Suite
Tests database operations, multi-role authorization (Admin, Teacher, HOD, Director, Student),
global search across all entities, and photo verification & request access workflows.
"""

import unittest
import os
from app import create_app
from extensions import db
from models import User, Department, Class, Subject, Student, PendingStudent, ApprovalRequest, AttendanceRecord
from datetime import date, datetime

class SmartAttendSystemTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()

    def test_01_database_and_demo_seed(self):
        """Verify DB initialization and default role accounts"""
        admin = User.query.filter_by(role='admin').first()
        self.assertIsNotNone(admin)
        self.assertTrue(admin.check_password('admin'))
        self.assertTrue(admin.is_active)

        teacher = User.query.filter_by(role='teacher', is_active_account=True).first()
        self.assertIsNotNone(teacher)
        self.assertTrue(teacher.is_active)

        hod = User.query.filter_by(role='hod').first()
        self.assertIsNotNone(hod)
        self.assertTrue(hod.check_password('hod123'))

        director = User.query.filter_by(role='director').first()
        self.assertIsNotNone(director)
        self.assertTrue(director.check_password('dir123'))

    def test_02_auth_pages_render(self):
        """Verify auth templates render successfully"""
        r1 = self.client.get('/auth/login')
        self.assertEqual(r1.status_code, 200)

        r2 = self.client.get('/auth/register')
        self.assertEqual(r2.status_code, 200)

        r3 = self.client.get('/auth/forgot-password')
        self.assertEqual(r3.status_code, 200)

    def test_03_teacher_registration_and_activation_guard(self):
        """Verify unapproved teachers cannot login until approved by admin"""
        import time
        uniq_id = int(time.time())
        uname = f"reg_tch_{uniq_id}"
        uemail = f"tch_{uniq_id}@smartattend.edu"

        resp = self.client.post('/auth/register', data={
            'name': 'Prof Registered',
            'username': uname,
            'email': uemail,
            'password': 'Password123!'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        teacher = User.query.filter_by(username=uname).first()
        self.assertIsNotNone(teacher)
        self.assertFalse(teacher.is_active_account)
        self.assertFalse(teacher.is_active)

        # Attempt login before approval -> must be blocked
        login_resp = self.client.post('/auth/login', data={
            'identifier': uname,
            'password': 'Password123!'
        }, follow_redirects=True)
        self.assertIn(b'inactive', login_resp.data.lower())

        # Admin approves teacher
        teacher.is_active_account = True
        db.session.commit()
        self.assertTrue(teacher.is_active)

    def test_04_admin_dashboard_and_views(self):
        """Verify Admin routes, templates and DB aggregations"""
        # Login as admin
        self.client.post('/auth/login', data={
            'identifier': 'admin',
            'password': 'admin'
        }, follow_redirects=True)

        routes = [
            '/admin/dashboard',
            '/admin/staff_log',
            '/admin/model-evaluation',
            '/admin/audit-logs'
        ]
        for route in routes:
            resp = self.client.get(route, follow_redirects=True)
            self.assertEqual(resp.status_code, 200, f"Route {route} failed with {resp.status_code}")

    def test_05_teacher_views_and_request_access(self):
        """Verify Teacher views, request_access template, and request submission"""
        teacher = User.query.filter_by(username='TCH001').first()
        if not teacher:
            teacher = User.query.filter_by(role='teacher', is_active_account=True).first()

        login_res = self.client.post('/auth/login', data={
            'identifier': teacher.username,
            'password': 'tch123' if teacher.username == 'TCH001' else 'password123'
        }, follow_redirects=True)
        self.assertEqual(login_res.status_code, 200)

        # Test request_access GET
        resp = self.client.get('/teacher/request-access')
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Request Subject Access', resp.data)

        # Test request_access POST with note keyword
        cls = Class.query.first()
        test_subj = Subject.query.filter_by(code='TEST_SUBJ').first()
        if not test_subj:
            test_subj = Subject(name='Computer Networks Test', code='TEST_SUBJ', class_id=cls.id)
            db.session.add(test_subj)
            db.session.commit()

        post_resp = self.client.post('/teacher/request-access', data={
            'class_id': cls.id,
            'subject_id': test_subj.id,
            'message': 'Testing access request logic'
        }, follow_redirects=True)
        self.assertEqual(post_resp.status_code, 200)
        req = ApprovalRequest.query.filter_by(teacher_id=teacher.id, subject_id=test_subj.id).order_by(ApprovalRequest.id.desc()).first()
        self.assertIsNotNone(req)
        self.assertEqual(req.note, 'Testing access request logic')

        # Test dynamic class_subjects API
        api_resp = self.client.get(f'/teacher/api/class_subjects/{cls.id}')
        self.assertEqual(api_resp.status_code, 200)

        # Test other teacher routes
        other_routes = [
            '/teacher/dashboard',
            '/teacher/classes',
            '/teacher/mark-attendance',
            '/teacher/lectures',
            '/teacher/records',
            '/teacher/monthly-report',
            '/teacher/photo-verifications'
        ]
        for route in other_routes:
            r = self.client.get(route, follow_redirects=True)
            self.assertEqual(r.status_code, 200, f"Route {route} failed with {r.status_code}")

    def test_06_hod_and_director_views(self):
        """Verify HOD and Director role views and dashboard access"""
        # HOD login
        self.client.post('/auth/login', data={'identifier': 'HOD001', 'password': 'hod123'}, follow_redirects=True)
        hod_resp = self.client.get('/hod/dashboard', follow_redirects=True)
        self.assertEqual(hod_resp.status_code, 200)

        # Director login
        self.client.post('/auth/login', data={'identifier': 'DIR001', 'password': 'dir123'}, follow_redirects=True)
        dir_resp = self.client.get('/director/dashboard', follow_redirects=True)
        self.assertEqual(dir_resp.status_code, 200)

    def test_07_global_search_api(self):
        """Verify live global search across students, faculty, classes, and subjects"""
        # Login first
        self.client.post('/auth/login', data={'identifier': 'admin', 'password': 'admin'}, follow_redirects=True)

        # 1. Search for students (e.g. 'Alice')
        r1 = self.client.get('/api/search?q=Alice')
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        self.assertTrue(any('Alice' in item['title'] for item in d1['results']))

        # 2. Search for faculty (e.g. 'Turing')
        r2 = self.client.get('/api/search?q=Turing')
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertTrue(any('Turing' in item['title'] for item in d2['results']))

        # 3. Search for department / class
        r3 = self.client.get('/api/search?q=CS')
        self.assertEqual(r3.status_code, 200)
        d3 = r3.get_json()
        self.assertGreater(len(d3['results']), 0)

if __name__ == '__main__':
    unittest.main()

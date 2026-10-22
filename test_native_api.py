"""Isolated native contract/security checks; no production factory or real AI calls.

All storage configuration is set before extension initialization. Browser blueprints
are registered to exercise the existing lifecycle handlers and their real commits.
Run: .venv/bin/python -m unittest -q test_native_api
"""
import io
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from flask import Flask
from PIL import Image

from extensions import db, login_manager, csrf
from models import (User, Department, Class, Subject, Student, AttendanceRecord,
                    ClassTeacherAssignment, PhotoVerificationRequest,
                    StudentPhotoSubmissionImage, StudentTrainingImage,
                    PhotoReviewHistory, Permission, UserPermission)
from routes.native_api import native_api_bp


class NativeAPITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Explicit temporary configuration BEFORE any app/DB startup.
        cls.storage = tempfile.TemporaryDirectory(prefix='smartattend-native-test-')
        cls.app = Flask(__name__)
        cls.app.config.update(TESTING=True, SECRET_KEY='isolated-test-secret',
                              SQLALCHEMY_DATABASE_URI='sqlite://',
                              SQLALCHEMY_TRACK_MODIFICATIONS=False,
                              UPLOAD_FOLDER=cls.storage.name,
                              MAX_CONTENT_LENGTH=16 * 1024 * 1024,
                              WTF_CSRF_ENABLED=False, WTF_CSRF_CHECK_DEFAULT=False)
        db.init_app(cls.app)
        login_manager.init_app(cls.app)
        csrf.init_app(cls.app)
        from routes.student import student_bp
        from routes.teacher import teacher_bp
        from routes.auth import auth_bp
        cls.app.register_blueprint(student_bp, url_prefix='/student')
        cls.app.register_blueprint(teacher_bp, url_prefix='/teacher')
        cls.app.register_blueprint(auth_bp, url_prefix='/auth')
        cls.app.register_blueprint(native_api_bp)
        cls.previous_loader = login_manager._user_callback
        login_manager.user_loader(lambda uid: db.session.get(User, int(uid)))
        # Legacy lifecycle reads Config rather than current_app; isolate both.
        cls.config_patch = patch('config.Config.UPLOAD_FOLDER', cls.storage.name)
        cls.config_patch.start()

    @classmethod
    def tearDownClass(cls):
        login_manager._user_callback = cls.previous_loader
        cls.config_patch.stop()
        cls.storage.cleanup()

    def setUp(self):
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        d1 = Department(name='Computing', code='CSE')
        d2 = Department(name='Other', code='OTH')
        db.session.add_all([d1, d2])
        db.session.flush()
        c1 = Class(name='Owned class', department_id=d1.id)
        c2 = Class(name='Other class', department_id=d2.id)
        db.session.add_all([c1, c2])
        db.session.flush()
        s1 = Student(name='Own student', student_id='REG1', class_id=c1.id)
        s2 = Student(name='Other student', student_id='REG2', class_id=c2.id)
        db.session.add_all([s1, s2])
        db.session.flush()
        self.ids = dict(student=s1.id, other_student=s2.id, class_id=c1.id)
        self.users = {}
        for role in ('admin', 'director', 'hod', 'teacher', 'student', 'other_teacher', 'other_student'):
            actual_role = role.removeprefix('other_')
            user = User(username=role, name=role.title(), role=actual_role, department='CSE',
                        student_id=s1.id if role == 'student' else s2.id if role == 'other_student' else None,
                        is_active_account=True)
            user.set_password('test-pass-123')
            db.session.add(user)
            db.session.flush()
            self.users[role] = user.id
        subj = Subject(name='Assigned subject', class_id=c1.id, teacher_id=self.users['teacher'])
        other = Subject(name='Other subject', class_id=c2.id, teacher_id=self.users['other_teacher'])
        db.session.add_all([subj, other])
        db.session.add(ClassTeacherAssignment(class_id=c1.id, teacher_id=self.users['teacher'], is_active=True))
        db.session.commit()
        self.ids.update(subject=subj.id, other_subject=other.id)
        self.client = self.app.test_client()
        self.token = None
        from utils.job_manager import attendance_jobs
        self.jobs_patch = patch.object(attendance_jobs, 'jobs', {})
        self.jobs_patch.start()

    def tearDown(self):
        self.jobs_patch.stop()
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def login(self, role='student'):
        # A new client isolates cookie sessions when switching users.
        self.client = self.app.test_client()
        token = self.client.get('/api/v1/auth/session').json['csrf_token']
        response = self.client.post('/api/v1/auth/login', json={'identifier': role, 'password': 'test-pass-123'},
                                    headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 200, response.json)
        self.token = response.json['csrf_token']
        return response

    def mutate(self, path, **kwargs):
        return self.client.post('/api/v1' + path, headers={'X-CSRFToken': self.token}, **kwargs)

    @staticmethod
    def image():
        image = io.BytesIO()
        Image.new('RGB', (100, 100), 'white').save(image, 'PNG')
        image.seek(0)
        return image, 'photo.png'

    def draft(self, other=False):
        student = db.session.get(Student, self.ids['other_student' if other else 'student'])
        sub = PhotoVerificationRequest(student_id=student.id, class_id=student.class_id, status='DRAFT')
        db.session.add(sub)
        db.session.flush()
        path = Path(self.storage.name) / f'photo-{sub.id}.png'
        Image.new('RGB', (20, 20), 'white').save(path)
        image = StudentPhotoSubmissionImage(student_id=student.id, submission_id=sub.id,
                                           filename=path.name, filepath=str(path), status='PENDING')
        db.session.add(image)
        db.session.commit()
        return sub.id, image.id

    def test_auth_csrf_rotation_logout_and_inactive(self):
        self.assertEqual(self.client.get('/api/v1/dashboard').status_code, 401)
        self.assertEqual(self.client.post('/api/v1/auth/login', json={}).status_code, 400)
        original = self.client.get('/api/v1/auth/session').json['csrf_token']
        self.assertEqual(self.client.post('/api/v1/auth/login', json={'identifier': 'student', 'password': 'x'}).status_code, 400)
        self.login()
        self.assertNotEqual(original, self.token)
        self.assertEqual(self.client.post('/api/v1/auth/logout', headers={'X-CSRFToken': original}).status_code, 400)
        self.assertIsNone(self.mutate('/auth/logout').json['user'])
        self.assertEqual(self.client.get('/api/v1/dashboard').status_code, 401)
        self.login()
        db.session.get(User, self.users['student']).is_active_account = False
        db.session.commit()
        self.assertEqual(self.client.get('/api/v1/dashboard').status_code, 401)

    def test_registration_cannot_choose_role(self):
        self.token = self.client.get('/api/v1/auth/session').json['csrf_token']
        data = dict(name='New Teacher', username='new.teacher', email='new@example.test', password='strong-pass', role='admin')
        response = self.mutate('/auth/register', json=data)
        self.assertEqual(response.status_code, 201)
        user = User.query.filter_by(username='new.teacher').one()
        self.assertEqual(user.role, 'teacher')
        self.assertFalse(user.is_active_account)
        self.assertEqual(self.mutate('/auth/register', json=data).status_code, 409)
        self.assertEqual(self.mutate('/auth/login', json={'identifier': 'new.teacher', 'password': 'strong-pass'}).status_code, 401)

    def test_all_role_dashboards_and_scope(self):
        for role, count in [('admin', 2), ('director', 2), ('hod', 1), ('teacher', 1)]:
            self.login(role)
            dashboard = self.client.get('/api/v1/dashboard')
            self.assertEqual(dashboard.status_code, 200, dashboard.json)
            self.assertEqual(dashboard.json['role'], role)
            self.assertTrue(all(isinstance(m['value'], str) for m in dashboard.json['metrics']))
            self.assertEqual(len(dashboard.json['sections'][0]['rows']), count)
            self.assertEqual(self.client.get('/api/v1/students').json['total'], count)
            self.assertEqual(self.client.get('/api/v1/student/profile').status_code, 403)
        self.login()
        self.assertEqual(self.client.get('/api/v1/dashboard').status_code, 200)
        self.assertEqual(self.client.get('/api/v1/student/profile').json['student']['id'], self.ids['student'])
        self.assertEqual(self.client.get('/api/v1/students').status_code, 403)
        self.assertEqual(self.client.get('/api/v1/teacher/photo-reviews').status_code, 403)

    def test_permission_and_unlinked_student(self):
        permission = Permission(code='view_dashboard', name='Dashboard')
        db.session.add(permission)
        db.session.flush()
        db.session.add(UserPermission(user_id=self.users['teacher'], permission_id=permission.id, is_granted=False))
        db.session.get(User, self.users['student']).student_id = None
        db.session.commit()
        self.login('teacher')
        self.assertEqual(self.client.get('/api/v1/dashboard').status_code, 403)
        self.login()
        self.assertEqual(self.client.get('/api/v1/student/profile').status_code, 404)

    def test_attendance_isolation_and_pagination(self):
        for key, subject in [('student', 'subject'), ('other_student', 'other_subject')]:
            db.session.add(AttendanceRecord(student_id=self.ids[key], subject_id=self.ids[subject], date=date.today(), status='present'))
        db.session.commit()
        self.login()
        result = self.client.get('/api/v1/student/attendance').json
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['items'][0]['subject_id'], self.ids['subject'])
        self.assertEqual(self.client.get('/api/v1/student/attendance?per_page=101').status_code, 400)

    def test_photo_lifecycle_and_review_scope(self):
        sub_id, image_id = self.draft()
        _, other_image = self.draft(other=True)
        self.login()
        self.assertEqual(self.client.get(f'/api/v1/photos/{other_image}').status_code, 404)
        self.assertEqual(self.client.get(f'/api/v1/photos/{image_id}').status_code, 200)
        response = self.mutate('/student/photos/submit')
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['submission']['status'], 'PENDING_TEACHER')
        self.assertEqual(self.client.delete(f'/api/v1/student/photos/{image_id}', headers={'X-CSRFToken': self.token}).status_code, 409)
        self.login('other_teacher')
        self.assertEqual(self.mutate(f'/teacher/photo-reviews/{sub_id}', json={'action': 'APPROVE'}).status_code, 404)
        self.login('teacher')
        self.assertEqual(self.client.get('/api/v1/teacher/photo-reviews').json['total'], 1)
        self.assertEqual(self.mutate(f'/teacher/photo-reviews/{sub_id}', json={'action': 'REJECT', 'comments': 'no'}).status_code, 400)
        response = self.mutate(f'/teacher/photo-reviews/{sub_id}', json={'action': 'REQUEST_RESUBMISSION', 'comments': 'Use brighter light', 'flagged_images': [image_id]})
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['submission']['status'], 'RESUBMISSION_REQUIRED')
        self.login()
        self.assertEqual(self.mutate('/student/photos/submit').status_code, 200)
        self.login('teacher')
        response = self.mutate(f'/teacher/photo-reviews/{sub_id}', json={'action': 'APPROVE'})
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(StudentTrainingImage.query.filter_by(student_id=self.ids['student']).count(), 1)
        self.assertEqual(PhotoReviewHistory.query.count(), 2)
        self.assertEqual(self.mutate(f'/teacher/photo-reviews/{sub_id}', json={'action': 'APPROVE'}).status_code, 409)

    def test_upload_validation_and_deletion(self):
        self.login()
        response = self.mutate('/student/photos', data={'photos': (io.BytesIO(b'not an image'), 'fake.png')})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(PhotoVerificationRequest.query.count(), 0)
        detector = ModuleType('ai.detector')
        detector.validate_image_quality = lambda *args, **kwargs: {'is_valid': True}
        with patch.dict('sys.modules', {'ai.detector': detector}):
            response = self.mutate('/student/photos', data={'photos': self.image()})
        self.assertEqual(response.status_code, 201, response.json)
        image_id = response.json['submission']['images'][0]['id']
        self.assertEqual(self.client.delete(f'/api/v1/student/photos/{image_id}', headers={'X-CSRFToken': self.token}).status_code, 200)
        self.assertEqual(StudentPhotoSubmissionImage.query.count(), 0)

    def test_jobs_ownership_validation_and_worker_dispatch(self):
        from utils.job_manager import attendance_jobs
        from routes.teacher import run_attendance_background_job
        self.login('teacher')
        with patch.object(attendance_jobs, 'submit_task') as submit:
            response = self.mutate('/teacher/attendance/jobs', data={'subject_id': str(self.ids['subject']), 'date': '2026-10-22', 'photos': self.image()})
        self.assertEqual(response.status_code, 202, response.json)
        self.assertIs(submit.call_args.args[0], run_attendance_background_job)
        job_id = response.json['job_id']
        self.assertEqual(self.client.get(f'/api/v1/teacher/attendance/jobs/{job_id}').json['status'], 'queued')
        duplicate = self.mutate('/teacher/attendance/jobs', data={'subject_id': str(self.ids['subject']), 'date': '2026-10-22', 'photos': self.image()})
        self.assertEqual(duplicate.status_code, 409)
        attendance_jobs.complete_job(job_id, {'total_students': 1, 'present_count': 1, 'absent_count': 0, 'redirect_url': 'private'})
        result = self.client.get(f'/api/v1/teacher/attendance/jobs/{job_id}').json
        self.assertEqual(result['progress'], 100)
        self.assertNotIn('redirect_url', result['result'])
        self.login('other_teacher')
        self.assertEqual(self.client.get(f'/api/v1/teacher/attendance/jobs/{job_id}').status_code, 404)
        self.assertEqual(self.mutate('/teacher/attendance/jobs', data={'subject_id': str(self.ids['subject']), 'date': '2026-10-22', 'photos': self.image()}).status_code, 404)


if __name__ == '__main__':
    unittest.main()

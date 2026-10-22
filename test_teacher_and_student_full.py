"""
End-to-End Automated Comprehensive Test Suite for Teacher & Student Features
Validates all routes, forms, APIs, and workflows for Teacher and Student roles:
- Teacher Dashboard, Classes, Subjects, Lectures, Student Add/Edit/CSV Import
- Teacher Attendance: UI, Manual API, Asynchronous processing, Export & Monthly Report
- Teacher Photo Verifications: Listing, Detail, Approval/Resubmission/Rejection Actions
- Student Dashboard: Attendance records, percentage, subject metrics
- Student Face Verification: Guidelines, Photo Upload, Preview, Delete, Final Submit
- Student Profile & Password Change
- Security & Role Isolation between Teachers and Students
"""

import os
import io
import json
import csv
import unittest
from unittest.mock import patch
from datetime import datetime, date
from PIL import Image

from app import create_app
from extensions import db
from models import (
    User, Student, Class, Department, Subject, ClassTeacherAssignment,
    AttendanceRecord, ApprovalRequest,
    PhotoVerificationRequest, StudentPhotoSubmissionImage, PhotoReviewHistory,
    Notification
)

class TestTeacherAndStudentFeatures(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.app.config['WTF_CSRF_ENABLED'] = False

    def setUp(self):
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()
        self._ensure_test_environment()

    def tearDown(self):
        db.session.rollback()
        self.app_context.pop()

    def _ensure_test_environment(self):
        """Prepares consistent DB entities for testing teacher & student actions."""
        # 1. Department
        dept = Department.query.filter_by(code='TEST_CSE').first()
        if not dept:
            dept = Department(name='Test Computer Science', code='TEST_CSE', year=1)
            db.session.add(dept)
            db.session.flush()
        self.dept = dept

        # 2. Class
        cls_a = Class.query.filter_by(name='Test Class A').first()
        if not cls_a:
            cls_a = Class(name='Test Class A', section='A', year=2, department_id=dept.id)
            db.session.add(cls_a)
            db.session.flush()
        self.class_a = cls_a

        # 3. Teacher
        teacher = User.query.filter_by(username='test_teacher_1').first()
        if not teacher:
            teacher = User(
                username='test_teacher_1',
                name='Prof. Test One',
                role='teacher',
                email='test.teacher1@smartattend.edu',
                employee_id='T_TEST_001',
                department='Computer Science',
                is_active_account=True
            )
            teacher.set_password('password123')
            db.session.add(teacher)
            db.session.flush()
        self.teacher = teacher

        # 4. Class Teacher Assignment
        cta = ClassTeacherAssignment.query.filter_by(class_id=cls_a.id, teacher_id=teacher.id).first()
        if not cta:
            cta = ClassTeacherAssignment(class_id=cls_a.id, teacher_id=teacher.id, is_active=True)
            db.session.add(cta)
            db.session.flush()

        # 5. Subject
        subject = Subject.query.filter_by(code='TS101').first()
        if not subject:
            subject = Subject(name='Data Structures Test', code='TS101', class_id=cls_a.id, teacher_id=teacher.id, credits=4)
            db.session.add(subject)
            db.session.flush()
        self.subject = subject

        # 6. Student & User
        student = Student.query.filter_by(student_id='TEST_STU_A').first()
        if not student:
            student = Student(
                student_id='TEST_STU_A',
                roll_number='201',
                name='Alice Student',
                class_id=cls_a.id,
                email='alice@smartattend.edu',
                branch='TEST_CSE'
            )
            db.session.add(student)
            db.session.flush()
        self.student = student

        student_user = User.query.filter_by(username='TEST_STU_A').first()
        if not student_user:
            student_user = User(
                username='TEST_STU_A',
                name='Alice Student',
                role='student',
                email='alice@smartattend.edu',
                student_id=student.id,
                is_active_account=True
            )
            student_user.set_password('password123')
            db.session.add(student_user)
            db.session.flush()
        self.student_user = student_user

        db.session.commit()

    def _login(self, username, password='password123'):
        self.client.get('/auth/logout', follow_redirects=True)
        return self.client.post('/auth/login', data={
            'identifier': username,
            'password': password
        }, follow_redirects=True)

    def _create_synthetic_image(self, width=200, height=200, color=(100, 150, 200)):
        img = Image.new('RGB', (width, height), color=color)
        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=90)
        buf.seek(0)
        return buf

    # =========================================================================
    # TEACHER FEATURE TESTS
    # =========================================================================

    def test_01_teacher_dashboard(self):
        """Test teacher dashboard loads successfully with stats and classes"""
        res = self._login(self.teacher.username)
        self.assertEqual(res.status_code, 200)

        dash_res = self.client.get('/teacher/dashboard')
        self.assertEqual(dash_res.status_code, 200)
        html = dash_res.data.decode('utf-8')
        self.assertIn('Teacher Dashboard', html)
        self.assertIn('My Subjects', html)

    def test_02_teacher_request_access(self):
        """Test teacher can view request access page, fetch subjects via API, and submit request"""
        self._login(self.teacher.username)

        # GET Page
        get_res = self.client.get('/teacher/request-access')
        self.assertEqual(get_res.status_code, 200)
        self.assertIn('Request Subject Access', get_res.data.decode('utf-8'))

        # GET API class subjects
        api_res = self.client.get(f'/teacher/api/class_subjects/{self.class_a.id}')
        self.assertEqual(api_res.status_code, 200)
        subjs = api_res.get_json()
        self.assertTrue(isinstance(subjs, list))
        self.assertTrue(any(s['id'] == self.subject.id for s in subjs))

        # POST Request Access
        post_res = self.client.post('/teacher/request-access', data={
            'class_id': self.class_a.id,
            'subject_id': self.subject.id,
            'message': 'Requesting access for lab sessions'
        }, follow_redirects=True)
        self.assertEqual(post_res.status_code, 200)

        # Verify DB
        req = ApprovalRequest.query.filter_by(
            teacher_id=self.teacher.id,
            subject_id=self.subject.id
        ).order_by(ApprovalRequest.id.desc()).first()
        self.assertIsNotNone(req)
        self.assertEqual(req.note, 'Requesting access for lab sessions')

    def test_03_teacher_classes_roster_and_crud(self):
        """Test teacher view class roster, add student, and edit student"""
        self._login(self.teacher.username)

        # View classes
        cls_res = self.client.get(f'/teacher/classes/{self.subject.id}')
        self.assertEqual(cls_res.status_code, 200)
        self.assertIn(self.student.name, cls_res.data.decode('utf-8'))

        # Add new student to class
        new_stu_id = f"T_STU_{int(datetime.utcnow().timestamp())}"
        add_res = self.client.post(f'/teacher/classes/{self.subject.id}/add-student', data={
            'student_id': new_stu_id,
            'roll_number': '305',
            'name': 'Bob Tester',
            'email': f'{new_stu_id}@smartattend.edu'
        }, follow_redirects=True)
        self.assertEqual(add_res.status_code, 200)

        created_stu = Student.query.filter_by(student_id=new_stu_id).first()
        self.assertIsNotNone(created_stu)
        self.assertEqual(created_stu.name, 'Bob Tester')

        # Edit student
        edit_res = self.client.post(f'/teacher/classes/edit-student/{created_stu.id}', data={
            'student_id': new_stu_id,
            'roll_number': '306',
            'name': 'Bob Tester Updated',
            'email': f'updated_{new_stu_id}@smartattend.edu'
        }, follow_redirects=True)
        self.assertEqual(edit_res.status_code, 200)

        db.session.refresh(created_stu)
        self.assertEqual(created_stu.roll_number, '306')
        self.assertEqual(created_stu.name, 'Bob Tester Updated')

    def test_04_teacher_csv_import_students(self):
        """Test teacher can batch import students via CSV"""
        self._login(self.teacher.username)

        csv_buffer = io.StringIO()
        writer = csv.writer(csv_buffer)
        writer.writerow(['student_id', 'roll_number', 'name', 'email'])
        writer.writerow(['CSV_STU_1', '401', 'Charlie CSV', 'charlie@smartattend.edu'])
        writer.writerow(['CSV_STU_2', '402', 'Diana CSV', 'diana@smartattend.edu'])
        csv_bytes = io.BytesIO(csv_buffer.getvalue().encode('utf-8'))

        res = self.client.post(
            f'/teacher/classes/{self.subject.id}/import-csv',
            data={'csv_file': (csv_bytes, 'students.csv')},
            content_type='multipart/form-data',
            follow_redirects=True
        )
        self.assertEqual(res.status_code, 200)

        s1 = Student.query.filter_by(student_id='CSV_STU_1').first()
        s2 = Student.query.filter_by(student_id='CSV_STU_2').first()
        self.assertIsNotNone(s1)
        self.assertIsNotNone(s2)
        self.assertEqual(s1.name, 'Charlie CSV')
        self.assertEqual(s2.name, 'Diana CSV')

    def test_05_teacher_lectures_scheduling(self):
        """Test teacher can view lectures page and schedule a lecture session"""
        self._login(self.teacher.username)

        lec_page = self.client.get('/teacher/lectures')
        self.assertEqual(lec_page.status_code, 200)

        payload = {
            'dept': self.dept.name,
            'year': 'Second Year',
            'division': 'A',
            'name': self.subject.name,
            'code': self.subject.code,
            'dates': [{'date': date.today().strftime('%Y-%m-%d'), 'time': '10:00 AM'}]
        }
        post_lec = self.client.post('/teacher/lectures', data={
            'payload': json.dumps(payload)
        }, follow_redirects=True)
        self.assertEqual(post_lec.status_code, 200)

        req = ApprovalRequest.query.filter_by(
            teacher_id=self.teacher.id,
            subject_id=self.subject.id
        ).order_by(ApprovalRequest.id.desc()).first()
        self.assertIsNotNone(req)

    def test_06_teacher_attendance_marking_and_apis(self):
        """Test teacher attendance endpoints: UI, divisions API, schedules API, and manual attendance marking"""
        self._login(self.teacher.username)

        # GET mark attendance
        page = self.client.get('/teacher/mark-attendance')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Vision Attendance Console', page.data.decode('utf-8'))

        # Subject divisions API
        div_res = self.client.get(f'/teacher/api/subject_divisions/{self.subject.id}')
        self.assertEqual(div_res.status_code, 200)
        div_data = div_res.get_json()
        self.assertIn('divisions', div_data)

        # Approved schedules API
        sched_res = self.client.get(f'/teacher/api/approved_schedules/{self.subject.id}')
        self.assertEqual(sched_res.status_code, 200)

        # Mark attendance manually via API
        today_str = date.today().strftime('%Y-%m-%d')
        manual_res = self.client.post('/teacher/api/mark-attendance-manual', json={
            'student_id': self.student.id,
            'subject_id': self.subject.id,
            'date': today_str,
            'status': 'present'
        })
        self.assertEqual(manual_res.status_code, 200)
        man_json = manual_res.get_json()
        self.assertTrue(man_json.get('success'))

        # Verify AttendanceRecord in DB
        record = AttendanceRecord.query.filter_by(
            student_id=self.student.id,
            subject_id=self.subject.id,
            date=date.today()
        ).first()
        self.assertIsNotNone(record)
        self.assertEqual(record.status, 'present')

    def test_07_teacher_records_and_reports(self):
        """Test teacher records view, export to CSV, monthly report, and session deletion"""
        self._login(self.teacher.username)

        # View records
        rec_page = self.client.get('/teacher/records')
        self.assertEqual(rec_page.status_code, 200)

        # Export records CSV
        exp_res = self.client.get(f'/teacher/records/export?subject_id={self.subject.id}&format=csv')
        self.assertEqual(exp_res.status_code, 200)
        self.assertIn(b'Roll No', exp_res.data)
        self.assertIn(b'Present', exp_res.data)

        # Monthly report
        month_str = date.today().strftime('%Y-%m')
        rep_res = self.client.get(f'/teacher/monthly-report?subject_id={self.subject.id}&month={month_str}')
        self.assertEqual(rep_res.status_code, 200)

        # Delete session
        del_res = self.client.post('/teacher/delete-session', json={
            'subject_id': self.subject.id,
            'date': date.today().strftime('%Y-%m-%d'),
            'time_slot': '10:00 AM'
        })
        self.assertEqual(del_res.status_code, 200)
        self.assertTrue(del_res.get_json().get('success'))

    def test_08_teacher_photo_verification_review_actions(self):
        """Test teacher photo verification queue, detail review, and approval action"""
        # Create student photo verification request in PENDING_TEACHER
        req = PhotoVerificationRequest(
            student_id=self.student.id,
            class_id=self.class_a.id,
            assigned_teacher_id=self.teacher.id,
            status='PENDING_TEACHER',
            submitted_at=datetime.utcnow()
        )
        db.session.add(req)
        db.session.flush()

        test_dir = os.path.join(self.app.config['UPLOAD_FOLDER'], 'student_verification', f'student_{self.student.id}')
        os.makedirs(test_dir, exist_ok=True)
        test_path = os.path.join(test_dir, 'teacher_test_face.jpg')
        with open(test_path, 'wb') as f:
            f.write(self._create_synthetic_image().read())

        img = StudentPhotoSubmissionImage(
            submission_id=req.id,
            student_id=self.student.id,
            filename='teacher_test_face.jpg',
            filepath=test_path,
            status='PENDING'
        )
        db.session.add(img)
        db.session.commit()

        # Login teacher
        self._login(self.teacher.username)

        # 1. Listing
        queue_res = self.client.get('/teacher/photo-verifications')
        self.assertEqual(queue_res.status_code, 200)
        self.assertIn(self.student.name, queue_res.data.decode('utf-8'))

        # 2. Detail
        detail_res = self.client.get(f'/teacher/photo-verifications/{req.id}')
        self.assertEqual(detail_res.status_code, 200)
        self.assertIn('Face Photo Inspection', detail_res.data.decode('utf-8'))

        # 3. Action APPROVE
        action_res = self.client.post(f'/teacher/photo-verifications/{req.id}/action', data={
            'action': 'APPROVE',
            'comments': 'Photos meet institution standards.'
        }, follow_redirects=True)
        self.assertEqual(action_res.status_code, 200)

        db.session.refresh(req)
        self.assertEqual(req.status, 'TEACHER_APPROVED')

        # Clean up
        PhotoReviewHistory.query.filter_by(submission_id=req.id).delete()
        StudentPhotoSubmissionImage.query.filter_by(submission_id=req.id).delete()
        PhotoVerificationRequest.query.filter_by(id=req.id).delete()
        db.session.commit()

    # =========================================================================
    # STUDENT FEATURE TESTS
    # =========================================================================

    def test_09_student_dashboard_and_attendance_view(self):
        """Test student dashboard renders with metrics, attendance log, and subjects"""
        # Add an attendance record so student has stats
        att = AttendanceRecord(
            student_id=self.student.id,
            subject_id=self.subject.id,
            date=date.today(),
            time_slot='10:00 - 11:00 AM',
            status='present',
            method='yolo'
        )
        db.session.add(att)
        db.session.commit()

        self._login(self.student_user.username)

        dash_res = self.client.get('/student/dashboard')
        self.assertEqual(dash_res.status_code, 200)
        html = dash_res.data.decode('utf-8')
        self.assertIn(self.student.name, html)
        self.assertIn(self.student.student_id, html)
        self.assertIn('Overall Attendance', html)
        self.assertIn('Present', html)

    def test_10_student_password_change(self):
        """Test student can change password and log in with new password"""
        self._login(self.student_user.username, 'password123')

        new_pw = 'AlicePass2026!'
        change_res = self.client.post('/student/change-password', data={
            'current_password': 'password123',
            'new_password': new_pw,
            'confirm_password': new_pw
        }, follow_redirects=True)
        self.assertEqual(change_res.status_code, 200)

        # Logout & Login with new password
        login_new = self._login(self.student_user.username, new_pw)
        self.assertEqual(login_new.status_code, 200)

        # Restore password back to 'password123'
        self.student_user.set_password('password123')
        db.session.commit()

    def test_11_student_face_verification_workflow(self):
        """Test student face verification lifecycle: GET page, photo upload, preview, delete, and submit"""
        self._login(self.student_user.username)

        # 1. GET face verification page
        page_res = self.client.get('/student/face-verification')
        self.assertEqual(page_res.status_code, 200)
        html = page_res.data.decode('utf-8')
        self.assertIn('Biometric Face Verification', html)
        self.assertIn(self.student.name, html)

        # 2. Upload photo with mocked biometric validation to test storage & lifecycle
        with patch('ai.detector.validate_image_quality', return_value={'is_valid': True, 'faces': 1}):
            test_img = self._create_synthetic_image(250, 250)
            upload_res = self.client.post(
                '/student/face-verification/upload',
                data={'photos': (test_img, 'alice_selfie.jpg')},
                content_type='multipart/form-data',
                follow_redirects=True
            )
            self.assertEqual(upload_res.status_code, 200)

        # Verify image was saved
        saved_img = StudentPhotoSubmissionImage.query.filter_by(student_id=self.student.id).order_by(StudentPhotoSubmissionImage.id.desc()).first()
        self.assertIsNotNone(saved_img)

        # 3. Test secure serving of student's photo
        photo_res = self.client.get(f'/student/face-verification/photo/{saved_img.id}')
        self.assertEqual(photo_res.status_code, 200)

        # 4. Test delete photo
        del_res = self.client.post(f'/student/face-verification/delete/{saved_img.id}', follow_redirects=True)
        self.assertEqual(del_res.status_code, 200)
        self.assertIsNone(StudentPhotoSubmissionImage.query.get(saved_img.id))

        # 5. Upload again & Submit for teacher verification
        with patch('ai.detector.validate_image_quality', return_value={'is_valid': True, 'faces': 1}):
            test_img2 = self._create_synthetic_image(250, 250)
            self.client.post(
                '/student/face-verification/upload',
                data={'photos': (test_img2, 'alice_final.jpg')},
                content_type='multipart/form-data',
                follow_redirects=True
            )
        submit_res = self.client.post('/student/face-verification/submit', follow_redirects=True)
        self.assertEqual(submit_res.status_code, 200)

        sub_req = PhotoVerificationRequest.query.filter_by(student_id=self.student.id).order_by(PhotoVerificationRequest.id.desc()).first()
        self.assertIsNotNone(sub_req)
        self.assertEqual(sub_req.status, 'PENDING_TEACHER')

        # Clean up
        PhotoReviewHistory.query.filter_by(student_id=self.student.id).delete()
        StudentPhotoSubmissionImage.query.filter_by(student_id=self.student.id).delete()
        PhotoVerificationRequest.query.filter_by(student_id=self.student.id).delete()
        db.session.commit()

    # =========================================================================
    # ROLE ISOLATION & ACCESS CONTROL
    # =========================================================================

    def test_12_role_isolation_guards(self):
        """Verify students cannot access teacher routes, and teachers cannot submit on student routes"""
        # Student attempting teacher dashboard
        self._login(self.student_user.username)
        bad_teacher_res = self.client.get('/teacher/dashboard', follow_redirects=False)
        self.assertIn(bad_teacher_res.status_code, [302, 403])

        bad_mark_res = self.client.get('/teacher/mark-attendance', follow_redirects=False)
        self.assertIn(bad_mark_res.status_code, [302, 403])

        # Teacher attempting student face verification upload
        self._login(self.teacher.username)
        bad_stu_res = self.client.get('/student/face-verification', follow_redirects=False)
        self.assertIn(bad_stu_res.status_code, [302, 403])

if __name__ == '__main__':
    unittest.main()

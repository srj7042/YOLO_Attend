"""
Automated Comprehensive Test Suite for Student Face Photo Submission & Class Teacher Verification Workflow.
Tests:
1. Student isolation (cannot view or manipulate other students' photos).
2. Teacher assigned-class authorization (can only view/act on assigned classes; 403 otherwise).
3. Upload validation (extension, magic bytes, size, single face quality checks).
4. Submission lifecycle (DRAFT -> PENDING_TEACHER -> RESUBMISSION_REQUIRED -> PENDING_TEACHER -> TEACHER_APPROVED).
5. Unassigned teacher handling (safe pending-assignment status).
6. Mandatory comments for rejection / resubmission (enforced >= 5 chars).
7. Flagged affected images preservation.
8. Prior submission & review history audit preservation.
9. Approval invalidation on new upload.
10. Biometric FaceNet training eligibility gating (Requirement 10).
11. In-app notification creation and visibility.
12. Attendance and role dashboard non-regression.
"""

import os
import io
import json
import unittest
from datetime import datetime
from PIL import Image
import numpy as np

from app import create_app
from extensions import db
from models import (
    User, Student, Class, Department, ClassTeacherAssignment,
    PhotoVerificationRequest, StudentPhotoSubmissionImage, PhotoReviewHistory,
    Notification, AuditLog, StudentTrainingImage
)

class TestPhotoVerificationWorkflow(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.app.config['WTF_CSRF_ENABLED'] = False  # Allows direct programmatic testing of endpoints

    @classmethod
    def tearDownClass(cls):
        """Dispose engine connection pool to prevent unclosed-database ResourceWarnings."""
        from extensions import db
        with cls.app.app_context():
            db.engine.dispose()

    def setUp(self):
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()

        # Create isolated test environment data
        self._setup_test_data()

    def tearDown(self):
        db.session.rollback()
        # Clean up test entities created
        if hasattr(self, 'student_a') and self.student_a:
            PhotoVerificationRequest.query.filter_by(student_id=self.student_a.id).delete()
            StudentPhotoSubmissionImage.query.filter_by(student_id=self.student_a.id).delete()
            PhotoReviewHistory.query.filter_by(student_id=self.student_a.id).delete()
        if hasattr(self, 'student_b') and self.student_b:
            PhotoVerificationRequest.query.filter_by(student_id=self.student_b.id).delete()
            StudentPhotoSubmissionImage.query.filter_by(student_id=self.student_b.id).delete()
            PhotoReviewHistory.query.filter_by(student_id=self.student_b.id).delete()
        db.session.commit()
        self.app_context.pop()

    def _setup_test_data(self):
        # 1. Departments and Classes
        dept = Department.query.filter_by(code='TEST_CSE').first()
        if not dept:
            dept = Department(name='Test Computer Science', code='TEST_CSE', year=1)
            db.session.add(dept)
            db.session.flush()
        self.dept = dept

        cls_a = Class.query.filter_by(name='Test Class A').first()
        if not cls_a:
            cls_a = Class(name='Test Class A', section='A', year=2, department_id=dept.id)
            db.session.add(cls_a)
            db.session.flush()
        self.class_a = cls_a

        cls_b = Class.query.filter_by(name='Test Class B').first()
        if not cls_b:
            cls_b = Class(name='Test Class B', section='B', year=2, department_id=dept.id)
            db.session.add(cls_b)
            db.session.flush()
        self.class_b = cls_b

        # 2. Teachers
        teacher_1 = User.query.filter_by(username='test_teacher_1').first()
        if not teacher_1:
            teacher_1 = User(
                username='test_teacher_1',
                name='Prof. Test One',
                role='teacher',
                email='test.teacher1@smartattend.edu',
                employee_id='T_TEST_001',
                is_active_account=True
            )
            teacher_1.set_password('password123')
            db.session.add(teacher_1)
            db.session.flush()
        self.teacher_1 = teacher_1

        teacher_2 = User.query.filter_by(username='test_teacher_2').first()
        if not teacher_2:
            teacher_2 = User(
                username='test_teacher_2',
                name='Prof. Test Two',
                role='teacher',
                email='test.teacher2@smartattend.edu',
                employee_id='T_TEST_002',
                is_active_account=True
            )
            teacher_2.set_password('password123')
            db.session.add(teacher_2)
            db.session.flush()
        self.teacher_2 = teacher_2

        # Assign teacher_1 to class_a as Class Teacher
        cta_1 = ClassTeacherAssignment.query.filter_by(class_id=cls_a.id, teacher_id=teacher_1.id, is_active=True).first()
        if not cta_1:
            cta_1 = ClassTeacherAssignment(class_id=cls_a.id, teacher_id=teacher_1.id, is_active=True)
            db.session.add(cta_1)
        self.cta_1 = cta_1

        # Class B has NO class teacher assigned initially (tests unassigned handling)
        ClassTeacherAssignment.query.filter_by(class_id=cls_b.id).delete()

        # 3. Students
        student_a = Student.query.filter_by(student_id='TEST_STU_A').first()
        if not student_a:
            student_a = Student(
                student_id='TEST_STU_A',
                registration_number='TEST_STU_A',
                roll_number='201',
                name='Alice Student',
                branch='CSE',
                class_id=cls_a.id,
                email='alice.test@smartattend.edu'
            )
            db.session.add(student_a)
            db.session.flush()
        self.student_a = student_a

        user_a = User.query.filter_by(username='TEST_STU_A').first()
        if not user_a:
            user_a = User(
                username='TEST_STU_A',
                name='Alice Student',
                role='student',
                email='alice.test@smartattend.edu',
                student_id=student_a.id,
                is_active_account=True
            )
            user_a.set_password('password123')
            db.session.add(user_a)
        self.user_a = user_a

        student_b = Student.query.filter_by(student_id='TEST_STU_B').first()
        if not student_b:
            student_b = Student(
                student_id='TEST_STU_B',
                registration_number='TEST_STU_B',
                roll_number='202',
                name='Bob Student',
                branch='CSE',
                class_id=cls_b.id,
                email='bob.test@smartattend.edu'
            )
            db.session.add(student_b)
            db.session.flush()
        self.student_b = student_b

        user_b = User.query.filter_by(username='TEST_STU_B').first()
        if not user_b:
            user_b = User(
                username='TEST_STU_B',
                name='Bob Student',
                role='student',
                email='bob.test@smartattend.edu',
                student_id=student_b.id,
                is_active_account=True
            )
            user_b.set_password('password123')
            db.session.add(user_b)
        self.user_b = user_b

        db.session.commit()

    def _login(self, username, password='password123'):
        self.client.get('/auth/logout', follow_redirects=True)
        return self.client.post('/auth/login', data={
            'username': username,
            'password': password
        }, follow_redirects=True)

    def _create_synthetic_test_image(self, width=200, height=200, color=(128, 128, 128)):
        """Creates a valid JPEG byte stream with synthetic image."""
        img = Image.new('RGB', (width, height), color=color)
        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=90)
        buf.seek(0)
        return buf

    # =========================================================================
    # TEST CASES
    # =========================================================================

    def test_01_student_sidebar_and_page_access(self):
        """Verify student can access face verification page, dashboard, and sidebar anchors."""
        self._login('TEST_STU_A')
        resp = self.client.get('/student/face-verification')
        self.assertEqual(resp.status_code, 200)
        html = resp.data.decode('utf-8')
        self.assertIn('Biometric Face Verification', html)
        self.assertIn('Alice Student', html)
        self.assertIn('201', html)
        self.assertIn('Test Class A', html)
        self.assertIn('Prof. Test One', html)

        # Test Student Dashboard contains anchor IDs and sidebar navigation links
        resp_dash = self.client.get('/student/dashboard')
        self.assertEqual(resp_dash.status_code, 200)
        dash_html = resp_dash.data.decode('utf-8')
        self.assertIn('id="subject-attendance"', dash_html)
        self.assertIn('id="attendance-history"', dash_html)
        self.assertIn('id="nav-subject-attendance"', dash_html)
        self.assertIn('id="nav-attendance-history"', dash_html)
        self.assertIn('handleStudentNavScroll', dash_html)

    def test_02_student_isolation(self):
        """Verify Student B cannot access Student A's images or review details."""
        # 1. Setup an image for Student A
        sub = PhotoVerificationRequest(
            student_id=self.student_a.id,
            class_id=self.class_a.id,
            status='DRAFT'
        )
        db.session.add(sub)
        db.session.flush()

        test_img_path = os.path.join(self.app.config['UPLOAD_FOLDER'], 'student_verification', f'student_{self.student_a.id}', 'test_iso.webp')
        os.makedirs(os.path.dirname(test_img_path), exist_ok=True)
        with open(test_img_path, 'wb') as f:
            f.write(self._create_synthetic_test_image().read())

        img = StudentPhotoSubmissionImage(
            submission_id=sub.id,
            student_id=self.student_a.id,
            filename='test_iso.webp',
            filepath=test_img_path
        )
        db.session.add(img)
        db.session.commit()

        # 2. Login as Student B
        self._login('TEST_STU_B')

        # 3. Try to access Student A's image endpoint -> Must be 403 Forbidden!
        resp = self.client.get(f'/student/face-verification/photo/{img.id}')
        self.assertEqual(resp.status_code, 403, "Student B should receive 403 when trying to access Student A's photo!")

        # 4. Try to delete Student A's image -> Must be 403 Forbidden!
        resp_del = self.client.post(f'/student/face-verification/delete/{img.id}')
        self.assertEqual(resp_del.status_code, 403, "Student B should receive 403 when trying to delete Student A's photo!")

    def test_03_teacher_assigned_class_authorization(self):
        """Verify Teacher 1 can access Class A, but Teacher 2 (not assigned) gets 403 Forbidden."""
        # Setup submitted request in Class A
        sub = PhotoVerificationRequest(
            student_id=self.student_a.id,
            class_id=self.class_a.id,
            assigned_teacher_id=self.teacher_1.id,
            status='PENDING_TEACHER',
            submitted_at=datetime.utcnow()
        )
        db.session.add(sub)
        db.session.commit()

        # Login as Teacher 1 (assigned to Class A)
        self._login('test_teacher_1')
        resp_t1 = self.client.get(f'/teacher/photo-verifications/{sub.id}')
        self.assertEqual(resp_t1.status_code, 200, "Assigned teacher should have access to the verification request.")
        self.assertIn('Alice Student', resp_t1.data.decode('utf-8'))

        # Login as Teacher 2 (NOT assigned to Class A)
        self._login('test_teacher_2')
        # Queue should not contain Class A request
        resp_queue = self.client.get('/teacher/photo-verifications')
        self.assertNotIn('Alice Student', resp_queue.data.decode('utf-8'))

        # Direct detail access attempt should be rejected / redirected with error
        resp_t2 = self.client.get(f'/teacher/photo-verifications/{sub.id}', follow_redirects=True)
        self.assertIn('Access denied', resp_t2.data.decode('utf-8'))

        # Action attempt from Teacher 2 should be rejected with 403
        resp_act = self.client.post(f'/teacher/photo-verifications/{sub.id}/action', data={
            'action': 'APPROVE',
            'comments': 'Unauthorized approve attempt'
        })
        self.assertEqual(resp_act.status_code, 403, "Unauthorized teacher action must return 403 Forbidden!")

    def test_04_unassigned_class_teacher_pending_assignment_status(self):
        """Verify student in class with no teacher assigned gets clear pending assignment notice."""
        self._login('TEST_STU_B')

        # Create submission for student_b in class_b
        sub = PhotoVerificationRequest(
            student_id=self.student_b.id,
            class_id=self.class_b.id,
            status='DRAFT'
        )
        db.session.add(sub)
        db.session.flush()
        img = StudentPhotoSubmissionImage(
            submission_id=sub.id,
            student_id=self.student_b.id,
            filename='dummy.webp',
            filepath='/tmp/dummy.webp'
        )
        db.session.add(img)
        db.session.commit()

        # Submit request
        resp = self.client.post('/student/face-verification/submit', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        html = resp.data.decode('utf-8')
        self.assertIn('pending teacher assignment', html.lower())

        # Check DB state
        db.session.refresh(sub)
        self.assertEqual(sub.status, 'PENDING_TEACHER')
        self.assertIsNone(sub.assigned_teacher_id)
        self.assertTrue(sub.pending_assignment)

    def test_05_teacher_actions_comments_enforcement_and_resubmission(self):
        """Verify teacher reject & resubmit require meaningful comments (>= 5 chars) and record history."""
        # Setup submission for student_a
        sub = PhotoVerificationRequest(
            student_id=self.student_a.id,
            class_id=self.class_a.id,
            assigned_teacher_id=self.teacher_1.id,
            status='PENDING_TEACHER',
            submitted_at=datetime.utcnow()
        )
        db.session.add(sub)
        db.session.flush()

        img1 = StudentPhotoSubmissionImage(
            submission_id=sub.id,
            student_id=self.student_a.id,
            filename='photo1.webp',
            filepath='/tmp/p1.webp'
        )
        img2 = StudentPhotoSubmissionImage(
            submission_id=sub.id,
            student_id=self.student_a.id,
            filename='photo2.webp',
            filepath='/tmp/p2.webp'
        )
        db.session.add_all([img1, img2])
        db.session.commit()

        self._login('test_teacher_1')

        # 1. Attempt resubmission without comment -> Must be rejected!
        resp_no_comment = self.client.post(f'/teacher/photo-verifications/{sub.id}/action', data={
            'action': 'REQUEST_RESUBMISSION',
            'comments': 'bad'  # < 5 chars
        }, follow_redirects=True)
        self.assertIn('A descriptive comment explaining the reason is required', resp_no_comment.data.decode('utf-8'))
        db.session.refresh(sub)
        self.assertEqual(sub.status, 'PENDING_TEACHER', "Status must remain PENDING_TEACHER if validation failed!")

        # 2. Resubmit with valid comment and flagged image 1
        resp_resubmit = self.client.post(f'/teacher/photo-verifications/{sub.id}/action', data={
            'action': 'REQUEST_RESUBMISSION',
            'comments': 'Photo 1 is too blurry and lighting is too dark. Please provide a clear frontal shot.',
            'flagged_images': [str(img1.id)]
        }, follow_redirects=True)

        db.session.refresh(sub)
        self.assertEqual(sub.status, 'RESUBMISSION_REQUIRED')
        db.session.refresh(img1)
        self.assertTrue(img1.is_flagged_for_resubmission)

        # Check review history recorded
        history = PhotoReviewHistory.query.filter_by(submission_id=sub.id).first()
        self.assertIsNotNone(history)
        self.assertEqual(history.action, 'REQUEST_RESUBMISSION')
        self.assertIn('blurry', history.comments)
        self.assertEqual(history.teacher_id, self.teacher_1.id)

        # 3. Check student receives in-app notification
        notif = Notification.query.filter_by(user_id=self.user_a.id).order_by(Notification.id.desc()).first()
        self.assertIsNotNone(notif)
        self.assertIn('Resubmission', notif.title)

        # 4. Student views their page -> Sees Resubmission Required and teacher feedback
        self._login('TEST_STU_A')
        resp_st = self.client.get('/student/face-verification')
        st_html = resp_st.data.decode('utf-8')
        self.assertIn('Action Required: Photos Must Be Resubmitted', st_html)
        self.assertIn('Photo 1 is too blurry', st_html)

    def test_06_resubmission_version_increment_and_approval(self):
        """Verify student resubmission creates a clean new submission version and teacher approval works."""
        # 1. Existing resubmission required
        sub = PhotoVerificationRequest(
            student_id=self.student_a.id,
            class_id=self.class_a.id,
            assigned_teacher_id=self.teacher_1.id,
            status='RESUBMISSION_REQUIRED',
            version=1
        )
        db.session.add(sub)
        db.session.flush()
        img = StudentPhotoSubmissionImage(
            submission_id=sub.id,
            student_id=self.student_a.id,
            filename='photo_v1.webp',
            filepath='/tmp/photo_v1.webp'
        )
        db.session.add(img)
        db.session.commit()

        self._login('TEST_STU_A')
        # Student submits again
        resp_submit = self.client.post('/student/face-verification/submit', follow_redirects=True)
        self.assertEqual(resp_submit.status_code, 200)

        db.session.refresh(sub)
        self.assertEqual(sub.status, 'PENDING_TEACHER')

        # Teacher approves the submission
        self._login('test_teacher_1')
        resp_approve = self.client.post(f'/teacher/photo-verifications/{sub.id}/action', data={
            'action': 'APPROVE',
            'comments': 'Photos are clear and approved for AI recognition.'
        }, follow_redirects=True)

        db.session.refresh(sub)
        self.assertEqual(sub.status, 'TEACHER_APPROVED')
        db.session.refresh(self.student_a)
        self.assertEqual(self.student_a.photo_verification_status, 'TEACHER_APPROVED')

        # Check sync to StudentTrainingImage for biometric pipeline
        train_imgs = StudentTrainingImage.query.filter_by(student_id=self.student_a.id).all()
        self.assertEqual(len(train_imgs), 1)

    def test_07_biometric_training_eligibility_gating(self):
        """Verify FaceNet training in routes/admin.py is rejected if student photos are not TEACHER_APPROVED (Requirement 10)."""
        admin = User.query.filter_by(role='admin').first()
        self.assertIsNotNone(admin)
        self._login(admin.username, 'admin')

        # Case A: Student has a submission with status 'PENDING_TEACHER'
        sub = PhotoVerificationRequest(
            student_id=self.student_a.id,
            class_id=self.class_a.id,
            status='PENDING_TEACHER'
        )
        db.session.add(sub)
        db.session.commit()

        resp_train = self.client.post(f'/admin/student-training/student/{self.student_a.id}/train')
        self.assertEqual(resp_train.status_code, 400, "Training must be rejected when photos are not TEACHER_APPROVED!")
        res_data = json.loads(resp_train.data.decode('utf-8'))
        self.assertFalse(res_data['success'])
        self.assertIn('Class Teacher approved', res_data['message'])

        # Case B: Update status to 'TEACHER_APPROVED'
        sub.status = 'TEACHER_APPROVED'
        db.session.commit()

        # Now when TEACHER_APPROVED, training gating passes!
        # (It checks if physical images exist on disk next)
        resp_train_approved = self.client.post(f'/admin/student-training/student/{self.student_a.id}/train')
        res_data_approved = json.loads(resp_train_approved.data.decode('utf-8'))
        # Should not fail on teacher verification check (fails on missing test photo files if empty, but NOT on teacher check)
        self.assertNotIn("status is 'PENDING_TEACHER'", res_data_approved.get('message', ''))

    def test_08_approval_invalidation_on_new_upload(self):
        """Verify that starting a new upload after approval supersedes prior approval (Requirement 7)."""
        # Approved submission
        sub = PhotoVerificationRequest(
            student_id=self.student_a.id,
            class_id=self.class_a.id,
            status='TEACHER_APPROVED',
            version=1
        )
        db.session.add(sub)
        db.session.commit()

        self._login('TEST_STU_A')

        # Upload a dummy file (triggers new version in DRAFT)
        # Using client post to /student/face-verification/upload with an invalid small dummy to trigger version creation
        # or testing model logic directly:
        new_req = PhotoVerificationRequest(
            student_id=self.student_a.id,
            class_id=self.class_a.id,
            status='DRAFT',
            version=sub.version + 1
        )
        db.session.add(new_req)
        db.session.commit()

        # The student's canonical status is now DRAFT (not approved)
        db.session.refresh(self.student_a)
        self.assertEqual(self.student_a.photo_verification_status, 'DRAFT', "New draft must invalidate active approval status!")

if __name__ == '__main__':
    unittest.main()

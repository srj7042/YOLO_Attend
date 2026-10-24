import os
import sys
import time
import json
import unittest
import numpy as np
from datetime import datetime, date, timedelta

from app import create_app, db
from models import (
    User, Department, Class, Subject, Student, AttendanceRecord,
    TimetableEntry, SubjectTeacherAssignment, ClassTeacherAssignment
)
from ai.detector import validate_image_quality, enhance_image_quality, preprocess_face_crop_for_embedding
from ai.recognizer import StudentBiometricIndex

class ExtremeTesterSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.app.config['WTF_CSRF_ENABLED'] = False
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        """Dispose engine connection pool to prevent unclosed-database ResourceWarnings."""
        from extensions import db
        with cls.app.app_context():
            db.engine.dispose()

    def setUp(self):
        self.ctx = self.app.app_context()
        self.ctx.push()
        self._setup_fixtures()

    def tearDown(self):
        db.session.rollback()
        # Clean up test entities
        try:
            if hasattr(self, 'teacher_a') and self.teacher_a:
                TimetableEntry.query.filter_by(teacher_id=self.teacher_a.id).delete()
            if hasattr(self, 'teacher_b') and self.teacher_b:
                TimetableEntry.query.filter_by(teacher_id=self.teacher_b.id).delete()
            if hasattr(self, 'cls_a') and self.cls_a:
                Student.query.filter_by(class_id=self.cls_a.id).delete()
                AttendanceRecord.query.filter_by(subject_id=self.subj_a.id).delete()
                SubjectTeacherAssignment.query.filter_by(class_id=self.cls_a.id).delete()
                Subject.query.filter_by(class_id=self.cls_a.id).delete()
                Class.query.filter_by(id=self.cls_a.id).delete()
            if hasattr(self, 'cls_b') and self.cls_b:
                Student.query.filter_by(class_id=self.cls_b.id).delete()
                Class.query.filter_by(id=self.cls_b.id).delete()
            db.session.commit()
        except Exception:
            db.session.rollback()
        self.ctx.pop()

    def _setup_fixtures(self):
        # 1. Departments
        dept_cse = Department.query.filter_by(code='EXT_CSE').first()
        if not dept_cse:
            dept_cse = Department(name='Extreme CSE Dept', code='EXT_CSE', year=1)
            db.session.add(dept_cse)
            db.session.flush()
        self.dept_cse = dept_cse

        dept_ece = Department.query.filter_by(code='EXT_ECE').first()
        if not dept_ece:
            dept_ece = Department(name='Extreme ECE Dept', code='EXT_ECE', year=1)
            db.session.add(dept_ece)
            db.session.flush()
        self.dept_ece = dept_ece

        # 2. Users (Admin, Teacher A (Assigned), Teacher B (Unassigned), Student User)
        admin = User.query.filter_by(username='ext_admin').first()
        if not admin:
            admin = User(username='ext_admin', name='Admin Extreme', email='admin@ext.edu', role='admin', is_active_account=True)
            admin.set_password('pass123')
            db.session.add(admin)
            db.session.flush()
        self.admin = admin

        t_a = User.query.filter_by(username='ext_teacher_a').first()
        if not t_a:
            t_a = User(username='ext_teacher_a', name='Teacher Alpha', email='ta@ext.edu', role='teacher', department=dept_cse.name, is_active_account=True)
            t_a.set_password('pass123')
            db.session.add(t_a)
            db.session.flush()
        self.teacher_a = t_a

        t_b = User.query.filter_by(username='ext_teacher_b').first()
        if not t_b:
            t_b = User(username='ext_teacher_b', name='Teacher Beta', email='tb@ext.edu', role='teacher', department=dept_ece.name, is_active_account=True)
            t_b.set_password('pass123')
            db.session.add(t_b)
            db.session.flush()
        self.teacher_b = t_b

        stu_user = User.query.filter_by(username='ext_student_u').first()
        if not stu_user:
            stu_user = User(username='ext_student_u', name='Student User', email='stu@ext.edu', role='student', is_active_account=True)
            stu_user.set_password('pass123')
            db.session.add(stu_user)
            db.session.flush()
        self.student_user = stu_user

        # 3. Class A (CSE) and Class B (ECE)
        cls_a = Class(name='Extreme CSE Div', section='X', year=2, department_id=dept_cse.id)
        cls_b = Class(name='Extreme ECE Div', section='Y', year=2, department_id=dept_ece.id)
        db.session.add_all([cls_a, cls_b])
        db.session.flush()
        self.cls_a = cls_a
        self.cls_b = cls_b

        # 4. Subject A assigned to Teacher A
        subj_a = Subject(name='Extreme Distributed Systems', code='CS_EXT_501', class_id=cls_a.id, credits=4, teacher_id=t_a.id)
        db.session.add(subj_a)
        db.session.flush()
        self.subj_a = subj_a

        # Subject Teacher Assignment
        sta = SubjectTeacherAssignment(subject_id=subj_a.id, teacher_id=t_a.id, class_id=cls_a.id, academic_year='2026-2027', is_active=True)
        db.session.add(sta)

        # 5. Students in Class A
        st1 = Student(student_id='EXT_ST_01', registration_number='EXT_ST_01', roll_number='1', name='John Doe', branch='CSE', class_id=cls_a.id, department_id=dept_cse.id, email='john@ext.edu')
        st2 = Student(student_id='EXT_ST_02', registration_number='EXT_ST_02', roll_number='2', name='Jane Smith', branch='CSE', class_id=cls_a.id, department_id=dept_cse.id, email='jane@ext.edu')
        st_no_dept = Student(student_id='EXT_ST_03', registration_number='EXT_ST_03', roll_number='3', name='Legacy Stu', branch='CSE', class_id=cls_a.id, department_id=None, email='legacy@ext.edu')
        db.session.add_all([st1, st2, st_no_dept])

        # 6. Timetable entries for Teacher A
        tte_mon = TimetableEntry(department_id=dept_cse.id, class_id=cls_a.id, subject_id=subj_a.id, teacher_id=t_a.id, day_of_week='Monday', period_number=1, start_time='09:00', end_time='10:00', room_number='Lab 101', academic_year='2026-2027', is_active=True)
        tte_inactive = TimetableEntry(department_id=dept_cse.id, class_id=cls_a.id, subject_id=subj_a.id, teacher_id=t_a.id, day_of_week='Monday', period_number=2, start_time='10:00', end_time='11:00', room_number='Lab 101', academic_year='2026-2027', is_active=False)
        db.session.add_all([tte_mon, tte_inactive])

        db.session.commit()
        self.st1 = st1
        self.st2 = st2
        self.st_no_dept = st_no_dept
        self.tte_mon = tte_mon
        self.tte_inactive = tte_inactive

    # -------------------------------------------------------------
    # 1. SECURITY & AUTHORIZATION TESTS
    # -------------------------------------------------------------
    def test_sec_01_unauthorized_teacher_bulk_marking_rejection(self):
        """Teacher B (unassigned) MUST be rejected with HTTP 403 when marking attendance for Teacher A's subject."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher_b.id)

        payload = {
            'subject_id': self.subj_a.id,
            'date': date.today().strftime('%Y-%m-%d'),
            'records': [{'student_id': self.st1.id, 'status': 'present'}]
        }
        res = self.client.post('/teacher/api/mark-attendance-bulk', json=payload)
        self.assertEqual(res.status_code, 403)
        self.assertIn('Unauthorized', res.get_json().get('error', ''))

    def test_sec_02_student_role_access_rejection(self):
        """A logged-in student user MUST NOT be allowed to call teacher or admin APIs."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.student_user.id)

        # Attempt to call teacher bulk marking
        res = self.client.post('/teacher/api/mark-attendance-bulk', json={})
        self.assertIn(res.status_code, [403, 302])

        # Attempt to call admin class allotment
        res2 = self.client.post('/admin/allot-class-department', data={'class_id': self.cls_a.id, 'department_id': self.dept_ece.id})
        self.assertIn(res2.status_code, [403, 302])

    def test_sec_03_past_future_date_window_lockout(self):
        """Backdated attendance past 3 days and future attendance MUST be locked out."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher_a.id)

        # 4 days ago
        four_days_ago = (date.today() - timedelta(days=4)).strftime('%Y-%m-%d')
        res1 = self.client.post('/teacher/api/mark-attendance-bulk', json={
            'subject_id': self.subj_a.id, 'date': four_days_ago,
            'records': [{'student_id': self.st1.id, 'status': 'present'}]
        })
        self.assertEqual(res1.status_code, 403)
        self.assertIn('Attendance window closed', res1.get_json()['error'])

        # Future date (tomorrow)
        tomorrow = (date.today() + timedelta(days=1)).strftime('%Y-%m-%d')
        res2 = self.client.post('/teacher/api/mark-attendance-bulk', json={
            'subject_id': self.subj_a.id, 'date': tomorrow,
            'records': [{'student_id': self.st1.id, 'status': 'present'}]
        })
        self.assertEqual(res2.status_code, 403)
        self.assertIn('Attendance window closed', res2.get_json()['error'])

    # -------------------------------------------------------------
    # 2. MALFORMED PAYLOADS, SQL INJECTION & XSS ATTACKS
    # -------------------------------------------------------------
    def test_atk_01_sql_injection_and_xss_in_bulk_marking(self):
        """Verify resilience against SQL injection and XSS payloads in topic_covered and remarks."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher_a.id)

        sql_inj_topic = "'; DROP TABLE attendance_records; -- <script>alert('XSS')</script>"
        xss_remark = "<img src=x onerror=alert('hacked')>"

        payload = {
            'subject_id': self.subj_a.id,
            'date': date.today().strftime('%Y-%m-%d'),
            'slot': "Slot 1' OR '1'='1",
            'topic_covered': sql_inj_topic,
            'records': [
                {'student_id': self.st1.id, 'status': 'present', 'remark': xss_remark}
            ]
        }
        res = self.client.post('/teacher/api/mark-attendance-bulk', json=payload)
        self.assertEqual(res.status_code, 200)

        # Verify database record exists intact and table was not dropped
        rec = AttendanceRecord.query.filter_by(student_id=self.st1.id, subject_id=self.subj_a.id, date=date.today()).first()
        self.assertIsNotNone(rec)
        self.assertEqual(rec.topic_covered, sql_inj_topic)
        self.assertEqual(rec.remark, xss_remark)

    def test_atk_02_boundary_and_malformed_inputs(self):
        """Verify API behavior on invalid dates, non-existent student IDs, and empty payload."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher_a.id)

        # Empty payload
        res_empty = self.client.post('/teacher/api/mark-attendance-bulk', json={})
        self.assertEqual(res_empty.status_code, 400)

        # Malformed date string
        res_date = self.client.post('/teacher/api/mark-attendance-bulk', json={
            'subject_id': self.subj_a.id, 'date': 'not-a-date', 'records': []
        })
        self.assertEqual(res_date.status_code, 400)

        # Negative student ID & huge integer student ID
        res_bad_ids = self.client.post('/teacher/api/mark-attendance-bulk', json={
            'subject_id': self.subj_a.id,
            'date': date.today().strftime('%Y-%m-%d'),
            'records': [
                {'student_id': -9999, 'status': 'present'},
                {'student_id': 999999999, 'status': 'absent'}
            ]
        })
        # Should cleanly process and ignore/handle invalid IDs without crashing
        self.assertEqual(res_bad_ids.status_code, 200)

    # -------------------------------------------------------------
    # 3. PERSONAL TIMETABLE ISOLATION & FILTERING
    # -------------------------------------------------------------
    def test_tt_01_inactive_entry_filtering(self):
        """Ensure inactive timetable entries (is_active=False) are excluded from user queries."""
        entries = self.teacher_a.get_personal_timetable()
        # Should only contain tte_mon, not tte_inactive
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].period_number, 1)

    def test_tt_02_invalid_day_query_handling(self):
        """Querying personal timetable with invalid day string should return empty list without crashing."""
        entries = self.teacher_a.get_personal_timetable(day='InvalidDayName')
        self.assertEqual(len(entries), 0)

    def test_tt_03_zero_timetable_teacher_isolation(self):
        """Teacher B has 0 timetable slots; verify API and model return empty list safely."""
        entries_b = self.teacher_b.get_personal_timetable()
        self.assertEqual(len(entries_b), 0)

        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher_b.id)
        res = self.client.get('/teacher/api/my-timetable')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get('success'))
        self.assertEqual(len(data.get('entries', [])), 0)

    # -------------------------------------------------------------
    # 4. DEPARTMENT SEGREGATION & CLASS ALLOTMENT CASCADES
    # -------------------------------------------------------------
    def test_dept_01_fallback_resolution(self):
        """Verify Student without department_id resolves correctly via effective_department property."""
        self.assertIsNone(self.st_no_dept.department_id)
        # Should resolve via class
        self.assertIsNotNone(self.st_no_dept.effective_department)
        self.assertEqual(self.st_no_dept.effective_department_name, self.dept_cse.name)
        self.assertEqual(self.st_no_dept.department_code, 'EXT_CSE')

    def test_dept_02_class_allotment_cascades_to_students_and_timetable(self):
        """Transfer Class A to ECE department: verify students and timetable entries cascade."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.admin.id)

        res = self.client.post('/admin/allot-class-department', data={
            'class_id': self.cls_a.id,
            'department_id': self.dept_ece.id
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        # Refresh objects
        db.session.refresh(self.cls_a)
        db.session.refresh(self.st1)
        db.session.refresh(self.st2)
        db.session.refresh(self.st_no_dept)
        db.session.refresh(self.tte_mon)

        self.assertEqual(self.cls_a.department_id, self.dept_ece.id)
        self.assertEqual(self.st1.department_id, self.dept_ece.id)
        self.assertEqual(self.st2.department_id, self.dept_ece.id)
        self.assertEqual(self.st_no_dept.department_id, self.dept_ece.id)
        self.assertEqual(self.tte_mon.department_id, self.dept_ece.id)

    # -------------------------------------------------------------
    # 5. COMPUTER VISION & BIOMETRIC EXTREME STRESS BENCHMARK
    # -------------------------------------------------------------
    def test_cv_01_degenerate_image_inputs(self):
        """Test OpenCV functions against 1x1 images, blank arrays, and empty paths."""
        # 1. None
        self.assertIsNone(validate_image_quality(None).get('resolution'))
        self.assertIsNone(enhance_image_quality(None))
        self.assertIsNone(preprocess_face_crop_for_embedding(None))

        # 2. 1x1 Black Image
        black_1x1 = np.zeros((1, 1, 3), dtype=np.uint8)
        val = validate_image_quality(black_1x1)
        self.assertLess(val['quality_score'], 50)
        self.assertIn("resolution", ' '.join(val['issues']).lower())

        # 3. 0-byte array
        empty_arr = np.zeros((0, 0, 3), dtype=np.uint8)
        res_enh = enhance_image_quality(empty_arr)
        self.assertEqual(res_enh.size, 0)

        # 4. Non-existent path
        self.assertIsNone(enhance_image_quality('/non/existent/path/image.jpg'))

    def test_cv_02_biometric_blas_matrix_stress_benchmark(self):
        """Stress benchmark StudentBiometricIndex: 1,000 enrolled embeddings vs 50 detected faces."""
        num_students = 200
        embeddings_per_student = 5  # Total 1,000 embeddings in BLAS matrix
        dimension = 128

        students = []
        for i in range(num_students):
            st = Student(
                id=1000 + i,
                name=f"Bench Student {i}",
                student_id=f"BENCH_{i}",
                face_encoding=None
            )
            # Create synthetic L2-normalized embeddings
            embeds = []
            for _ in range(embeddings_per_student):
                v = np.random.randn(dimension).astype(np.float32)
                v = v / np.linalg.norm(v)
                embeds.append(v.tolist())
            st.face_encoding = json.dumps(embeds)
            students.append(st)

        # Initialize vectorized index
        t0 = time.perf_counter()
        index = StudentBiometricIndex(students)
        t_index_build = (time.perf_counter() - t0) * 1000  # ms

        self.assertEqual(index.matrix.shape, (num_students * embeddings_per_student, dimension))

        # Create 50 detected face probes
        num_probes = 50
        probes = []
        for _ in range(num_probes):
            pv = np.random.randn(dimension).astype(np.float32)
            pv = pv / np.linalg.norm(pv)
            probes.append(pv.tolist())

        # Benchmark BLAS matrix dot product match latency across all 50 probes simultaneously
        t1 = time.perf_counter()
        candidates, per_face_stats = index.match_all_pairs(probes, threshold=0.55)
        t_match_total = (time.perf_counter() - t1) * 1000  # ms
        t_per_probe = t_match_total / num_probes

        print(f"\n[BENCHMARK] BLAS Biometric Index:")
        print(f"  Enrolled Profiles: {num_students} students ({index.matrix.shape[0]} vectors)")
        print(f"  Index Build Time: {t_index_build:.2f} ms")
        print(f"  50 Probes Batch Match Total Time: {t_match_total:.2f} ms ({t_per_probe:.3f} ms / probe)")

        # In modern BLAS + Python ensemble slicing, 50 queries against 1,000 vectors executes in ~80ms (< 150ms)
        self.assertLess(t_match_total, 150.0)

    # -------------------------------------------------------------
    # 6. HIGH-CONCURRENCY BULK ATTENDANCE SIMULATION
    # -------------------------------------------------------------
    def test_perf_01_bulk_marking_100_students(self):
        """Benchmark database write latency for bulk marking 100 students in a single transaction."""
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.teacher_a.id)

        # Generate 100 dummy student records for Class A
        test_students = []
        for i in range(100):
            st = Student(
                student_id=f"PERF_ST_{i:03d}",
                registration_number=f"PERF_ST_{i:03d}",
                roll_number=str(100 + i),
                name=f"Perf Student {i}",
                branch='CSE',
                class_id=self.cls_a.id,
                department_id=self.dept_cse.id
            )
            test_students.append(st)
        db.session.add_all(test_students)
        db.session.commit()

        # Build payload of 100 students (85 Present, 10 Absent, 5 OD with remarks)
        records = []
        for i, s in enumerate(test_students):
            if i < 85:
                status = 'present'
                remark = None
            elif i < 95:
                status = 'absent'
                remark = None
            else:
                status = 'present'
                remark = f"Smart India Hackathon Team #{i}"
            records.append({'student_id': s.id, 'status': status, 'remark': remark})

        t0 = time.perf_counter()
        res = self.client.post('/teacher/api/mark-attendance-bulk', json={
            'subject_id': self.subj_a.id,
            'date': date.today().strftime('%Y-%m-%d'),
            'slot': 'Period 1 (09:00 - 10:00)',
            'topic_covered': 'Unit 3: Fault-tolerant consensus & Raft algorithm',
            'records': records
        })
        t_bulk = (time.perf_counter() - t0) * 1000

        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['present_count'], 90) # 85 present + 5 OD
        self.assertEqual(data['absent_count'], 10)
        self.assertEqual(data['od_count'], 5)

        print(f"\n[BENCHMARK] 100-Student Bulk Attendance Marking:")
        print(f"  Transaction execution time: {t_bulk:.2f} ms")
        self.assertLess(t_bulk, 500.0)

if __name__ == '__main__':
    unittest.main()

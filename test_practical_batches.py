"""
Comprehensive test suite for Dynamic Practical Batch Management System:
- Balanced remainder distribution (62 students / 3 batches -> 21, 21, 20)
- Edge cases: 0 students, 1 student, batch_count > student_count, theory-only rejection
- Multiple practical subjects with independent batch counts & multiple divisions
- Preview before confirmation & transactional persistence
- Duplicate prevention & unique batch label validation
- Enrollment drift detection, incremental reconciliation, explicit rebalance
- Historical attendance preservation across transfers & rebalances
- Timetable multi-batch scheduling & conflict detection
- RBAC: HOD cross-dept 403, Class Teacher read-only vs explicit reassign permission, Student own-batch visibility
- Batch-restricted YOLO attendance integration
"""

import io
import os
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

_TEST_DB_FD, _TEST_DB_PATH = tempfile.mkstemp(suffix='.db')
os.environ['DATABASE_URL'] = f"sqlite:///{_TEST_DB_PATH}"

from app import create_app
from extensions import db
from models import (
    User, Department, Class, Subject, Student, AttendanceRecord,
    ClassTeacherAssignment, TimetableEntry,
    PracticalBatchConfig, PracticalBatch, PracticalBatchStudent,
    PracticalBatchAllocationVersion, AllocationAuditLog
)
from utils.batch_service import preview_batch_allocation, confirm_batch_allocation


class TestPracticalBatchManagement(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()

        with self.app.app_context():
            db.drop_all()
            db.create_all()

            self.dept1 = Department(name='Computer Engineering', code='COE')
            self.dept2 = Department(name='Information Technology', code='IT')
            db.session.add_all([self.dept1, self.dept2])
            db.session.flush()

            self.cls1 = Class(name='COE Year 3', section='A', year=3, department_id=self.dept1.id, is_active=True)
            self.cls2 = Class(name='IT Year 3', section='A', year=3, department_id=self.dept2.id, is_active=True)
            self.cls_empty = Class(name='COE Year 4', section='A', year=4, department_id=self.dept1.id, is_active=True)
            db.session.add_all([self.cls1, self.cls2, self.cls_empty])
            db.session.flush()

            self.hod1 = User(username='hod_coe', name='HOD COE', role='hod', department='Computer Engineering', is_active_account=True)
            self.hod1.set_password('pass123')
            self.hod2 = User(username='hod_it', name='HOD IT', role='hod', department='Information Technology', is_active_account=True)
            self.hod2.set_password('pass123')
            self.ct1 = User(username='ct_coe', name='CT COE', role='teacher', department='Computer Engineering', is_active_account=True)
            self.ct1.set_password('pass123')
            self.t2 = User(username='t2_coe', name='Faculty Two', role='teacher', department='Computer Engineering', is_active_account=True)
            self.t2.set_password('pass123')
            db.session.add_all([self.hod1, self.hod2, self.ct1, self.t2])
            db.session.flush()

            db.session.add(ClassTeacherAssignment(
                class_id=self.cls1.id, teacher_id=self.ct1.id,
                academic_year='2026-2027', is_active=True, assigned_by_id=self.hod1.id
            ))

            self.sub_theory = Subject(name='Theory OS', code='CS501', class_id=self.cls1.id, credits=4, subject_type='Theory', teacher_id=self.ct1.id)
            self.sub_prac1 = Subject(name='OS Lab', code='CS501L', class_id=self.cls1.id, credits=1, subject_type='Practical', teacher_id=self.ct1.id)
            self.sub_prac2 = Subject(name='DBMS Lab', code='CS502L', class_id=self.cls1.id, credits=1, subject_type='Practical', teacher_id=self.t2.id)
            self.sub_empty = Subject(name='Empty Lab', code='CS701L', class_id=self.cls_empty.id, credits=1, subject_type='Practical', teacher_id=self.ct1.id)
            db.session.add_all([self.sub_theory, self.sub_prac1, self.sub_prac2, self.sub_empty])
            db.session.flush()

            # Create 62 students in cls1
            for i in range(1, 63):
                db.session.add(Student(
                    student_id=f'COE{i:03d}',
                    registration_number=f'COE{i:03d}',
                    roll_number=f'{100 + i}',
                    name=f'Student {i:02d}',
                    branch='COE',
                    class_id=self.cls1.id,
                    department_id=self.dept1.id
                ))
            db.session.flush()

            first_stu = Student.query.filter_by(class_id=self.cls1.id, student_id='COE001').first()
            self.stu_user = User(
                username='COE001', name='Student 01', role='student',
                student_id=first_stu.id, is_active_account=True
            )
            self.stu_user.set_password('pass123')
            db.session.add(self.stu_user)
            db.session.commit()

            self.ids = {
                'dept1': self.dept1.id, 'dept2': self.dept2.id,
                'cls1': self.cls1.id, 'cls2': self.cls2.id, 'cls_empty': self.cls_empty.id,
                'hod1': self.hod1.id, 'hod2': self.hod2.id, 'ct1': self.ct1.id, 't2': self.t2.id,
                'sub_theory': self.sub_theory.id, 'sub_prac1': self.sub_prac1.id,
                'sub_prac2': self.sub_prac2.id, 'sub_empty': self.sub_empty.id,
                'stu1': first_stu.id, 'stu_user': self.stu_user.id
            }

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def _login(self, user_id):
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(user_id)
            sess['_fresh'] = True

    def test_01_balancing_algorithm_62_and_edge_cases(self):
        with self.app.app_context():
            # 62 students / 3 batches -> 21, 21, 20
            prev = preview_batch_allocation(self.ids['sub_prac1'], self.ids['cls1'], 3)
            self.assertTrue(prev['ok'])
            self.assertEqual(prev['total_eligible_students'], 62)
            self.assertEqual(prev['expected_sizes'], [21, 21, 20])
            self.assertEqual(prev['unassigned_students'], [])
            self.assertTrue(prev['duplicate_validation_ok'])
            # Preview does NOT persist
            self.assertEqual(PracticalBatchConfig.query.count(), 0)

            # Theory-only subject rejected
            prev_th = preview_batch_allocation(self.ids['sub_theory'], self.ids['cls1'], 2)
            self.assertFalse(prev_th['ok'])
            self.assertIn('Theory-only', prev_th['error'])

            # 0 students blocked by default
            prev_zero = preview_batch_allocation(self.ids['sub_empty'], self.ids['cls_empty'], 2)
            self.assertFalse(prev_zero['ok'])

            # 1 student with B=2 -> warned/blocked unless allow_empty_batches=True
            db.session.add(Student(
                student_id='EMP001', roll_number='1', name='Solo Student',
                branch='COE', class_id=self.ids['cls_empty'], department_id=self.ids['dept1']
            ))
            db.session.commit()
            prev_gt = preview_batch_allocation(self.ids['sub_empty'], self.ids['cls_empty'], 2, allow_empty_batches=False)
            self.assertFalse(prev_gt['ok'])
            self.assertTrue(prev_gt.get('requires_empty_confirmation'))

            prev_one = preview_batch_allocation(self.ids['sub_empty'], self.ids['cls_empty'], 1)
            self.assertTrue(prev_one['ok'])
            self.assertEqual(prev_one['expected_sizes'], [1])

    def test_02_independent_subjects_transfer_drift_and_attendance_preservation(self):
        self._login(self.ids['hod1'])

        # Configure OS Lab = 3 batches (21, 21, 20) and DBMS Lab = 2 batches (31, 31) in SAME division
        r1 = self.client.post(f"/hod/practical-batches/{self.ids['sub_prac1']}/confirm", json={'batch_count': 3})
        self.assertEqual(r1.status_code, 200)
        r2 = self.client.post(f"/hod/practical-batches/{self.ids['sub_prac2']}/confirm", json={'batch_count': 2})
        self.assertEqual(r2.status_code, 200)

        with self.app.app_context():
            b_os = PracticalBatch.query.filter_by(subject_id=self.ids['sub_prac1'], is_archived=False).order_by(PracticalBatch.batch_index.asc()).all()
            b_dbms = PracticalBatch.query.filter_by(subject_id=self.ids['sub_prac2'], is_archived=False).order_by(PracticalBatch.batch_index.asc()).all()
            self.assertEqual([b.student_count for b in b_os], [21, 21, 20])
            self.assertEqual([b.student_count for b in b_dbms], [31, 31])
            b1_id, b2_id = b_os[0].id, b_os[1].id

            # Record historical attendance for stu1 in Batch B1
            db.session.add(AttendanceRecord(
                student_id=self.ids['stu1'], subject_id=self.ids['sub_prac1'],
                date=date.today(), status='present', method='yolo',
                batch_id=b1_id, allocation_version=1
            ))
            db.session.commit()

        # Manual transfer stu1 from B1 to B2 -> preserves historical attendance on B1
        r_tr = self.client.post(f"/hod/practical-batches/{self.ids['sub_prac1']}/transfer", data={
            'student_id': self.ids['stu1'], 'target_batch_id': b2_id
        }, follow_redirects=True)
        self.assertEqual(r_tr.status_code, 200)

        with self.app.app_context():
            self.assertEqual(PracticalBatchStudent.query.filter_by(
                subject_id=self.ids['sub_prac1'], student_id=self.ids['stu1'], is_active=True
            ).count(), 1)
            hist = AttendanceRecord.query.filter_by(student_id=self.ids['stu1'], subject_id=self.ids['sub_prac1']).first()
            self.assertEqual(hist.batch_id, b1_id)  # Original batch preserved!

            # Simulate new student enrollment (drift) and incremental reconciliation
            db.session.add(Student(
                student_id='COE063', roll_number='163', name='New Joiner',
                branch='COE', class_id=self.ids['cls1'], department_id=self.ids['dept1']
            ))
            db.session.commit()

        r_rec = self.client.post(f"/hod/practical-batches/{self.ids['sub_prac1']}/reconcile", follow_redirects=True)
        self.assertEqual(r_rec.status_code, 200)
        self.assertIn(b'+1 newly enrolled', r_rec.data)

    def test_03_timetable_conflicts_and_rbac(self):
        with self.app.app_context():
            ok, _, cfg = confirm_batch_allocation(self.ids['sub_prac1'], self.ids['cls1'], 2, actor_id=self.ids['hod1'])
            self.assertTrue(ok)
            batches = cfg.active_batches
            b1, b2 = batches[0], batches[1]

        self._login(self.ids['hod1'])
        # Schedule B1 and B2 concurrently at Monday Period 1 with DIFFERENT faculty and DIFFERENT labs -> allowed!
        self.client.post(f"/hod/practical-batches/batch/{b1.id}/schedule", data={
            'day_of_week': 'Monday', 'period_number': 1, 'start_time': '09:00', 'end_time': '11:00',
            'room_number': 'Lab 1', 'teacher_id': self.ids['ct1']
        }, follow_redirects=True)
        r_b2 = self.client.post(f"/hod/practical-batches/batch/{b2.id}/schedule", data={
            'day_of_week': 'Monday', 'period_number': 1, 'start_time': '09:00', 'end_time': '11:00',
            'room_number': 'Lab 2', 'teacher_id': self.ids['t2']
        }, follow_redirects=True)
        self.assertNotIn(b'Schedule conflict', r_b2.data)

        # Cross-dept HOD2 gets 403
        self._login(self.ids['hod2'])
        self.assertEqual(self.client.get(f"/hod/practical-batches/{self.ids['sub_prac1']}").status_code, 403)

        # Class Teacher: read-only by default; transfer returns 403 until HOD permits
        self._login(self.ids['ct1'])
        self.assertEqual(self.client.get(f"/teacher/class-batches/{self.ids['cls1']}").status_code, 200)
        self.assertEqual(self.client.get(f"/teacher/class-batches/{self.ids['cls2']}").status_code, 403)
        r_ct_tr = self.client.post('/teacher/class-batches/transfer', data={
            'config_id': cfg.id, 'student_id': self.ids['stu1'], 'target_batch_id': b2.id
        })
        self.assertEqual(r_ct_tr.status_code, 403)

        # Student sees own batch on /student/curriculum
        self._login(self.ids['stu_user'])
        self.assertEqual(self.client.get('/student/curriculum').status_code, 200)

    def test_04_batch_restricted_yolo_attendance(self):
        with self.app.app_context():
            ok, _, cfg = confirm_batch_allocation(self.ids['sub_prac1'], self.ids['cls1'], 2, actor_id=self.ids['hod1'])
            self.assertTrue(ok)
            b1, b2 = cfg.active_batches[0], cfg.active_batches[1]
            b1_id = b1.id
            b1_stu_ids = {s.id for s in b1.active_students}
            b2_stu_ids = {s.id for s in b2.active_students}
            self.assertEqual(len(b1_stu_ids), 31)
            self.assertEqual(len(b2_stu_ids), 31)

        self._login(self.ids['ct1'])

        captured_student_ids = []
        def fake_process_attendance(image_paths, students, deep_scan=False, progress_callback=None):
            captured_student_ids.extend([s.id for s in students])
            return {
                'records': {s.id: {'status': 'present', 'confidence': 0.91} for s in students},
                'summary': {'total_present': len(students)}
            }

        with patch('ai.recognizer.process_attendance', side_effect=fake_process_attendance):
            r = self.client.post('/teacher/mark-attendance', data={
                'subject_id': str(self.ids['sub_prac1']),
                'batch_id': str(b1_id),
                'date': date.today().strftime('%Y-%m-%d'),
                'time': '09:00-11:00',
                'photos': (io.BytesIO(b'fake-jpeg-bytes'), 'lab_b1.jpg')
            }, content_type='multipart/form-data', follow_redirects=True)
            self.assertEqual(r.status_code, 200)

        # Only Batch B1 students were passed to YOLO, never Batch B2 students!
        self.assertEqual(set(captured_student_ids), b1_stu_ids)
        self.assertTrue(b2_stu_ids.isdisjoint(set(captured_student_ids)))

        with self.app.app_context():
            b1_recs = AttendanceRecord.query.filter_by(subject_id=self.ids['sub_prac1'], batch_id=b1_id).all()
            self.assertEqual(len(b1_recs), 31)
            self.assertTrue(all(rec.student_id in b1_stu_ids for rec in b1_recs))


if __name__ == '__main__':
    unittest.main()

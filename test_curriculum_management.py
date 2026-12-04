"""
Comprehensive test suite for Academic Curriculum Management module:
- HOD permissions & cross-department isolation
- Master Admin authority
- Curriculum & course CRUD, validation (L/T/P hours, TAE/CAE/ESE/INT/EXT marks, credits)
- Duplicate course code prevention
- Sync to operational Subjects & AttendanceRecord preservation
- Archive vs Delete protection when attendance exists
- Class Teacher scoped access & unauthorized class rejection
- Student read-only curriculum access
- CSV & Excel template, validation preview, transactional import, and export
"""

import io
import os
import tempfile
import unittest
from datetime import date

_TEST_DB_FD, _TEST_DB_PATH = tempfile.mkstemp(suffix='.db')
os.environ['DATABASE_URL'] = f"sqlite:///{_TEST_DB_PATH}"

from app import create_app
from extensions import db
from models import (
    User, Department, Program, AcademicYear, Class, Subject, Student,
    AttendanceRecord, ClassTeacherAssignment, Curriculum, CurriculumCourse,
    CurriculumVersionLog
)
from utils.curriculum_service import (
    validate_course_payload, sync_curriculum_to_classes,
    generate_curriculum_template, parse_and_validate_import
)


class TestCurriculumManagement(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()

        with self.app.app_context():
            db.drop_all()
            db.create_all()
            self.ay = AcademicYear.query.filter_by(name='2026-2027').first()
            if not self.ay:
                self.ay = AcademicYear(name='2026-2027', is_current=True, is_active=True)
                db.session.add(self.ay)

            self.dept1 = Department(name='Computer Engineering', code='COE')
            self.dept2 = Department(name='Information Technology', code='IT')
            db.session.add_all([self.dept1, self.dept2])
            db.session.flush()

            self.prog1 = Program(department_id=self.dept1.id, code='BTECH-COE', name='B.Tech COE')
            self.prog2 = Program(department_id=self.dept2.id, code='BTECH-IT', name='B.Tech IT')
            db.session.add_all([self.prog1, self.prog2])

            self.cls1 = Class(name='COE Year 3', section='A', year=3, department_id=self.dept1.id, is_active=True)
            self.cls2 = Class(name='IT Year 3', section='A', year=3, department_id=self.dept2.id, is_active=True)
            db.session.add_all([self.cls1, self.cls2])
            db.session.flush()

            self.admin = User(username='admin_curr', name='Master Admin', role='admin', is_active_account=True)
            self.admin.set_password('pass123')
            self.hod1 = User(username='hod_coe', name='HOD COE', role='hod', department='Computer Engineering', is_active_account=True)
            self.hod1.set_password('pass123')
            self.hod2 = User(username='hod_it', name='HOD IT', role='hod', department='Information Technology', is_active_account=True)
            self.hod2.set_password('pass123')
            self.ct1 = User(username='ct_coe', name='CT COE', role='teacher', department='Computer Engineering', is_active_account=True)
            self.ct1.set_password('pass123')
            self.other_teacher = User(username='t_it', name='Teacher IT', role='teacher', department='Information Technology', is_active_account=True)
            self.other_teacher.set_password('pass123')

            self.student_rec = Student(
                student_id='COE001', registration_number='COE001', roll_number='101',
                name='Test Student COE', branch='COE', class_id=self.cls1.id, department_id=self.dept1.id
            )
            db.session.add(self.student_rec)
            db.session.flush()

            self.student_user = User(
                username='COE001', name='Test Student COE', role='student',
                student_id=self.student_rec.id, is_active_account=True
            )
            self.student_user.set_password('pass123')
            db.session.add_all([self.admin, self.hod1, self.hod2, self.ct1, self.other_teacher, self.student_user])
            db.session.flush()

            self.cta = ClassTeacherAssignment(
                class_id=self.cls1.id, teacher_id=self.ct1.id,
                academic_year='2026-2027', is_active=True, assigned_by_id=self.hod1.id
            )
            db.session.add(self.cta)
            db.session.commit()

            self.ids = {
                'ay_id': self.ay.id, 'dept1_id': self.dept1.id, 'dept2_id': self.dept2.id,
                'prog1_id': self.prog1.id, 'prog2_id': self.prog2.id,
                'cls1_id': self.cls1.id, 'cls2_id': self.cls2.id,
                'admin_id': self.admin.id, 'hod1_id': self.hod1.id, 'hod2_id': self.hod2.id,
                'ct1_id': self.ct1.id, 'other_teacher_id': self.other_teacher.id,
                'student_user_id': self.student_user.id, 'student_rec_id': self.student_rec.id
            }

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def _login_as(self, user_id):
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(user_id)
            sess['_fresh'] = True

    def test_01_hod_crud_validation_and_department_isolation(self):
        self._login_as(self.ids['hod1_id'])

        # Create curriculum for COE
        r = self.client.post('/hod/curriculum/create', data={
            'title': 'COE Sem 5 Scheme',
            'program_id': self.ids['prog1_id'],
            'academic_year_id': self.ids['ay_id'],
            'year_level': '3',
            'semester': '5',
            'section': 'All',
            'status': 'Active'
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'COE Sem 5 Scheme', r.data)

        with self.app.app_context():
            curr = Curriculum.query.filter_by(title='COE Sem 5 Scheme').first()
            self.assertIsNotNone(curr)
            self.assertEqual(curr.department_id, self.ids['dept1_id'])
            self.assertEqual(curr.version, 1)
            self.assertEqual(CurriculumVersionLog.query.filter_by(curriculum_id=curr.id).count(), 1)
            curr_id = curr.id

        # Add valid course
        r_add = self.client.post(f'/hod/curriculum/{curr_id}/courses/add', data={
            'course_code': 'CS501',
            'course_name': 'Operating Systems',
            'course_category': 'Core',
            'subject_type': 'Theory',
            'l_hours': '3', 't_hours': '1', 'p_hours': '0',
            'credits': '4',
            'tae_marks': '20', 'cae_marks': '20', 'ese_marks': '60',
            'int_marks': '0', 'ext_marks': '0'
        }, follow_redirects=True)
        self.assertEqual(r_add.status_code, 200)

        # Duplicate course code rejected
        r_dup = self.client.post(f'/hod/curriculum/{curr_id}/courses/add', data={
            'course_code': 'cs501',
            'course_name': 'Duplicate OS',
            'course_category': 'Core',
            'subject_type': 'Theory',
            'l_hours': '3', 't_hours': '0', 'p_hours': '0',
            'credits': '3',
            'tae_marks': '20', 'cae_marks': '20', 'ese_marks': '60',
            'int_marks': '0', 'ext_marks': '0'
        }, follow_redirects=True)
        self.assertIn(b'Duplicate Course Code', r_dup.data)

        # Mismatched total_weekly_hours & total_marks validation
        with self.app.app_context():
            _, errs = validate_course_payload({
                'course_code': 'CS502', 'course_name': 'DBMS',
                'l_hours': 3, 't_hours': 0, 'p_hours': 2, 'total_weekly_hours': 99,
                'credits': 4, 'tae_marks': 20, 'cae_marks': 20, 'ese_marks': 60, 'total_marks': 50
            }, curr_id)
            self.assertTrue(any('Total Weekly Hours' in e for e in errs))
            self.assertTrue(any('Total Marks' in e for e in errs))

        # Cross-department isolation: HOD2 (IT) cannot edit/archive/export HOD1's (COE) curriculum
        self._login_as(self.ids['hod2_id'])
        r_edit_403 = self.client.post(f'/hod/curriculum/{curr_id}/edit', data={'title': 'Hacked'})
        self.assertEqual(r_edit_403.status_code, 403)
        r_arch_403 = self.client.post(f'/hod/curriculum/{curr_id}/archive')
        self.assertEqual(r_arch_403.status_code, 403)
        r_exp_403 = self.client.get(f'/hod/curriculum/{curr_id}/export')
        self.assertEqual(r_exp_403.status_code, 403)

        # Master Admin can access any department
        self._login_as(self.ids['admin_id'])
        r_adm = self.client.get(f"/hod/curriculum?department_id={self.ids['dept1_id']}")
        self.assertEqual(r_adm.status_code, 200)
        self.assertIn(b'COE Sem 5 Scheme', r_adm.data)

    def test_02_sync_attendance_preservation_and_archive_protection(self):
        with self.app.app_context():
            curr = Curriculum(
                department_id=self.ids['dept1_id'], program_id=self.ids['prog1_id'],
                academic_year_id=self.ids['ay_id'], academic_year_label='2026-2027',
                year_level=3, semester=5, section='A', title='COE Sem 5', status='Active'
            )
            db.session.add(curr)
            db.session.flush()
            cc = CurriculumCourse(
                curriculum_id=curr.id, course_code='CS505', course_name='Computer Networks',
                course_category='Core', subject_type='Theory',
                l_hours=3, t_hours=0, p_hours=0, total_weekly_hours=3, credits=3,
                tae_marks=20, cae_marks=20, ese_marks=60, int_marks=0, ext_marks=0, total_marks=100
            )
            db.session.add(cc)
            db.session.commit()
            curr_id, cc_id = curr.id, cc.id

        self._login_as(self.ids['hod1_id'])
        # Sync to cls1
        r_sync = self.client.post(f'/hod/curriculum/{curr_id}/sync', data={'class_ids': [self.ids['cls1_id']]}, follow_redirects=True)
        self.assertEqual(r_sync.status_code, 200)
        self.assertIn(b'1 subject(s) created', r_sync.data)

        # Re-sync must NOT create duplicates
        r_sync2 = self.client.post(f'/hod/curriculum/{curr_id}/sync', data={'class_ids': [self.ids['cls1_id']]}, follow_redirects=True)
        self.assertIn(b'0 subject(s) created, 1 updated', r_sync2.data)

        # Add an AttendanceRecord referencing that synced Subject
        with self.app.app_context():
            subj = Subject.query.filter_by(class_id=self.ids['cls1_id'], code='CS505').first()
            self.assertIsNotNone(subj)
            att = AttendanceRecord(
                student_id=self.ids['student_rec_id'], subject_id=subj.id,
                date=date.today(), status='present', method='yolo'
            )
            db.session.add(att)
            db.session.commit()
            subj_id = subj.id

        # Attempting permanent delete must be blocked
        r_del = self.client.post(f'/hod/curriculum/courses/{cc_id}/remove', data={'action_mode': 'delete'}, follow_redirects=True)
        self.assertIn(b'Cannot delete', r_del.data)

        # Archiving succeeds and preserves historical AttendanceRecord
        r_arch = self.client.post(f'/hod/curriculum/courses/{cc_id}/remove', data={'action_mode': 'archive'}, follow_redirects=True)
        self.assertIn(b'archived successfully', r_arch.data)
        with self.app.app_context():
            self.assertTrue(CurriculumCourse.query.get(cc_id).is_archived)
            self.assertEqual(AttendanceRecord.query.filter_by(subject_id=subj_id).count(), 1)

    def test_03_class_teacher_and_student_rbac(self):
        with self.app.app_context():
            curr1 = Curriculum(
                department_id=self.ids['dept1_id'], program_id=self.ids['prog1_id'],
                academic_year_id=self.ids['ay_id'], academic_year_label='2026-2027',
                year_level=3, semester=5, section='All', title='COE Year 3 Curriculum', status='Active'
            )
            db.session.add(curr1)
            db.session.flush()
            db.session.add(CurriculumCourse(
                curriculum_id=curr1.id, course_code='CS510', course_name='Compiler Design',
                course_category='Core', subject_type='Theory',
                l_hours=3, t_hours=0, p_hours=0, total_weekly_hours=3, credits=3,
                tae_marks=20, cae_marks=20, ese_marks=60, total_marks=100
            ))
            db.session.commit()

        # Class Teacher sees assigned class curriculum
        self._login_as(self.ids['ct1_id'])
        r_ct = self.client.get(f"/teacher/class-curriculum/{self.ids['cls1_id']}")
        self.assertEqual(r_ct.status_code, 200)
        self.assertIn(b'Compiler Design', r_ct.data)

        # Class Teacher CANNOT access another class's curriculum
        r_ct_403 = self.client.get(f"/teacher/class-curriculum/{self.ids['cls2_id']}")
        self.assertEqual(r_ct_403.status_code, 403)

        # Student sees read-only curriculum for their class
        self._login_as(self.ids['student_user_id'])
        r_stu = self.client.get('/student/curriculum')
        self.assertEqual(r_stu.status_code, 200)
        self.assertIn(b'Compiler Design', r_stu.data)

        # Student CANNOT access HOD curriculum management
        r_stu_hod = self.client.get('/hod/curriculum', follow_redirects=False)
        self.assertIn(r_stu_hod.status_code, (302, 403))

    def test_04_csv_excel_import_validation_and_export(self):
        with self.app.app_context():
            curr = Curriculum(
                department_id=self.ids['dept1_id'], program_id=self.ids['prog1_id'],
                academic_year_id=self.ids['ay_id'], academic_year_label='2026-2027',
                year_level=3, semester=6, section='All', title='COE Sem 6', status='Active'
            )
            db.session.add(curr)
            db.session.commit()
            curr_id = curr.id

        self._login_as(self.ids['hod1_id'])

        # Template downloads
        self.assertEqual(self.client.get('/hod/curriculum/template?format=csv').status_code, 200)
        self.assertEqual(self.client.get('/hod/curriculum/template?format=xlsx').status_code, 200)

        # Import preview with 1 valid row + 1 invalid row (missing name & negative marks)
        csv_content = (
            "course_code,course_name,course_category,subject_type,l_hours,t_hours,p_hours,credits,tae_marks,cae_marks,ese_marks,int_marks,ext_marks\n"
            "CS601,Cloud Computing,Core,Theory,3,1,0,4,20,20,60,0,0\n"
            "CS602,,Core,Theory,3,0,0,0,-5,20,60,0,0\n"
        )
        r_prev = self.client.post(
            f'/hod/curriculum/{curr_id}/import-preview',
            data={'file': (io.BytesIO(csv_content.encode('utf-8')), 'test.csv')},
            content_type='multipart/form-data'
        )
        self.assertEqual(r_prev.status_code, 200)
        pdata = r_prev.get_json()
        self.assertEqual(pdata['valid_count'], 1)
        self.assertEqual(pdata['error_count'], 1)

        # Commit valid row transactionally
        r_comm = self.client.post(
            f'/hod/curriculum/{curr_id}/import-commit',
            json={'rows': pdata['valid_rows']}
        )
        self.assertEqual(r_comm.status_code, 200)
        self.assertEqual(r_comm.get_json()['imported_count'], 1)

        # Export CSV and Excel
        self.assertEqual(self.client.get(f'/hod/curriculum/{curr_id}/export?format=csv').status_code, 200)
        self.assertEqual(self.client.get(f'/hod/curriculum/{curr_id}/export?format=xlsx').status_code, 200)


if __name__ == '__main__':
    unittest.main()

"""
Comprehensive test suite for University Academic Hierarchy & Student Progression:
- Configurable program durations (2-yr/4-sem M.Tech & 4-yr/8-sem B.Tech)
- Distinct Admission Cohorts vs Academic Sessions vs Year of Study vs Semesters
- Dynamic Divisions (no hardcoded A/B/C)
- CourseOffering reuse without duplicating CurriculumCourse
- Authorized Student Progression (promotion, year rollover, backlogs, HOLD, audit log)
- Historical AttendanceRecord immutability after student promotion
- HOD & Class Teacher RBAC isolation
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
    Institution, Department, Program, AdmissionCohort, AcademicYear,
    ProgramSemester, Class, User, Student, Subject, Curriculum,
    CurriculumCourse, CourseOffering, StudentAcademicEnrollment,
    StudentProgressionLog, AttendanceRecord, ClassTeacherAssignment,
    CohortSemesterActivation, CohortSemesterTransitionLog
)
from sqlalchemy.exc import IntegrityError
from utils.academic_hierarchy_service import (
    configure_program_structure, create_dynamic_division,
    offer_curriculum_to_division, promote_students_authorized,
    update_student_progression_state, get_active_semester_for_scope,
    activate_or_transition_semester
)
from utils.batch_service import confirm_batch_allocation


class TestAcademicHierarchyAndProgression(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()

        with self.app.app_context():
            db.drop_all()
            db.create_all()

            self.inst = Institution(name='Test Institute', code='TI', is_active=True)
            db.session.add(self.inst)
            db.session.flush()

            self.ay_25 = AcademicYear(name='2025-2026', is_current=False, is_active=True)
            self.ay_26 = AcademicYear(name='2026-2027', is_current=True, is_active=True)
            db.session.add_all([self.ay_25, self.ay_26])

            self.dept_coe = Department(institution_id=self.inst.id, name='Computer Engineering', code='COE')
            self.dept_it = Department(institution_id=self.inst.id, name='Information Technology', code='IT')
            db.session.add_all([self.dept_coe, self.dept_it])
            db.session.flush()

            # 4-yr / 8-sem B.Tech AND 2-yr / 4-sem M.Tech
            self.prog_btech = Program(
                department_id=self.dept_coe.id, code='BTECH-COE', name='B.Tech COE',
                duration_years=4, total_semesters=8, semesters_per_year=2,
                progression_rule='CREDIT_BASED', max_backlogs_for_promotion=2
            )
            self.prog_mtech = Program(
                department_id=self.dept_coe.id, code='MTECH-COE', name='M.Tech COE',
                duration_years=2, total_semesters=4, semesters_per_year=2,
                progression_rule='ALL_CLEAR', max_backlogs_for_promotion=0
            )
            db.session.add_all([self.prog_btech, self.prog_mtech])
            db.session.flush()

            self.hod_coe = User(username='hod_coe', name='HOD COE', role='hod', department='Computer Engineering', is_active_account=True)
            self.hod_coe.set_password('pass123')
            self.hod_it = User(username='hod_it', name='HOD IT', role='hod', department='Information Technology', is_active_account=True)
            self.hod_it.set_password('pass123')
            self.ct_coe = User(username='ct_coe', name='CT COE', role='teacher', department='Computer Engineering', is_active_account=True)
            self.ct_coe.set_password('pass123')
            db.session.add_all([self.hod_coe, self.hod_it, self.ct_coe])
            db.session.commit()

            self.ids = {
                'ay25': self.ay_25.id, 'ay26': self.ay_26.id,
                'dept_coe': self.dept_coe.id, 'dept_it': self.dept_it.id,
                'prog_btech': self.prog_btech.id, 'prog_mtech': self.prog_mtech.id,
                'hod_coe': self.hod_coe.id, 'hod_it': self.hod_it.id, 'ct_coe': self.ct_coe.id
            }

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def _login(self, uid):
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(uid)
            sess['_fresh'] = True

    def test_01_configurable_program_durations_cohorts_and_dynamic_divisions(self):
        with self.app.app_context():
            btech = Program.query.get(self.ids['prog_btech'])
            mtech = Program.query.get(self.ids['prog_mtech'])

            ok1, _ = configure_program_structure(btech, 4, 8, 2, 'CREDIT_BASED', 2, self.ids['ay25'])
            ok2, _ = configure_program_structure(mtech, 2, 4, 2, 'ALL_CLEAR', 0, self.ids['ay26'])
            self.assertTrue(ok1 and ok2)
            self.assertEqual(ProgramSemester.query.filter_by(program_id=btech.id, academic_year_id=self.ids['ay25']).count(), 8)
            self.assertEqual(ProgramSemester.query.filter_by(program_id=mtech.id, academic_year_id=self.ids['ay26']).count(), 4)

            cohort_24 = AdmissionCohort(program_id=btech.id, code='COHORT-2024', name='2024 Batch', admission_year=2024)
            cohort_26 = AdmissionCohort(program_id=mtech.id, code='COHORT-2026', name='2026 MTech Batch', admission_year=2026)
            db.session.add_all([cohort_24, cohort_26])
            db.session.commit()

            # Dynamic non-A/B/C division names
            ok_d1, _, div1 = create_dynamic_division(btech.id, cohort_24.id, self.ids['ay25'], 2, 'D1')
            ok_d2, _, div2 = create_dynamic_division(btech.id, cohort_24.id, self.ids['ay26'], 3, 'D1')
            self.assertTrue(ok_d1 and ok_d2)
            self.assertEqual(div1.year, 1)
            self.assertEqual(div1.semester_number, 2)
            self.assertEqual(div2.year, 2)
            self.assertEqual(div2.semester_number, 3)

    def test_02_course_offering_reuse_progression_and_immutable_attendance(self):
        with self.app.app_context():
            btech = Program.query.get(self.ids['prog_btech'])
            configure_program_structure(btech, 4, 8, 2, 'CREDIT_BASED', 2, self.ids['ay25'])
            configure_program_structure(btech, 4, 8, 2, 'CREDIT_BASED', 2, self.ids['ay26'])

            cohort = AdmissionCohort(program_id=btech.id, code='COHORT-2025', name='2025 Batch', admission_year=2025)
            db.session.add(cohort)
            db.session.flush()

            _, _, div_sem2 = create_dynamic_division(btech.id, cohort.id, self.ids['ay25'], 2, 'Alpha')
            _, _, div_sem3 = create_dynamic_division(btech.id, cohort.id, self.ids['ay26'], 3, 'Alpha')

            # Curriculum with 1 practical course reused across offerings
            curr = Curriculum(
                department_id=self.ids['dept_coe'], program_id=btech.id,
                academic_year_id=self.ids['ay25'], academic_year_label='2025-2026',
                year_level=1, semester=2, section='All', title='BTech Sem 2', status='Active'
            )
            db.session.add(curr)
            db.session.flush()
            cc = CurriculumCourse(
                curriculum_id=curr.id, course_code='CS201L', course_name='Data Structures Lab',
                course_category='Laboratory', subject_type='Practical',
                l_hours=0, t_hours=0, p_hours=2, total_weekly_hours=2, credits=1,
                tae_marks=0, cae_marks=0, ese_marks=0, int_marks=25, ext_marks=25, total_marks=50
            )
            db.session.add(cc)
            db.session.commit()

            # Offer same CurriculumCourse in AY25 Sem 2 and AY26 Sem 3 -> CourseOffering created without duplicating CurriculumCourse!
            offer_curriculum_to_division(curr, div_sem2.id, self.ids['ay25'])
            offer_curriculum_to_division(curr, div_sem3.id, self.ids['ay26'])
            self.assertEqual(CurriculumCourse.query.filter_by(course_code='CS201L').count(), 1)
            self.assertEqual(CourseOffering.query.filter_by(curriculum_course_id=cc.id).count(), 2)

            # Enroll 2 students in Sem 2 (AY 2025-2026)
            s1 = Student(student_id='S1', roll_number='1', name='Alice', branch='COE', class_id=div_sem2.id, department_id=self.ids['dept_coe'], cohort_id=cohort.id)
            s2 = Student(student_id='S2', roll_number='2', name='Bob', branch='COE', class_id=div_sem2.id, department_id=self.ids['dept_coe'], cohort_id=cohort.id)
            db.session.add_all([s1, s2])
            db.session.flush()

            e1 = StudentAcademicEnrollment(
                student_id=s1.id, program_id=btech.id, cohort_id=cohort.id,
                academic_year_id=self.ids['ay25'], class_id=div_sem2.id,
                year_of_study=1, semester_number=2, enrollment_status='ACTIVE', is_current=True
            )
            e2 = StudentAcademicEnrollment(
                student_id=s2.id, program_id=btech.id, cohort_id=cohort.id,
                academic_year_id=self.ids['ay25'], class_id=div_sem2.id,
                year_of_study=1, semester_number=2, enrollment_status='ACTIVE', is_current=True
            )
            db.session.add_all([e1, e2])
            db.session.flush()

            # Configure Practical Batches for Sem 2 division & mark attendance for s1
            subj_sem2 = Subject.query.filter_by(class_id=div_sem2.id, code='CS201L').first()
            ok_b, _, cfg = confirm_batch_allocation(subj_sem2.id, div_sem2.id, 2, actor_id=self.ids['hod_coe'])
            self.assertTrue(ok_b)
            b1_sem2 = cfg.active_batches[0]

            db.session.add(ClassTeacherAssignment(
                class_id=div_sem2.id, teacher_id=self.ids['ct_coe'],
                academic_year='2025-2026', is_active=True, assigned_by_id=self.ids['hod_coe']
            ))
            db.session.commit()

            s1_id, s2_id, div2_id, div3_id, subj2_id, b1_id, e1_id = s1.id, s2.id, div_sem2.id, div_sem3.id, subj_sem2.id, b1_sem2.id, e1.id

        # Mark YOLO attendance in Sem 2 Batch B1
        self._login(self.ids['ct_coe'])
        with patch('ai.recognizer.process_attendance', return_value={'records': {s1_id: {'status': 'present', 'confidence': 0.95}}, 'summary': {}}):
            self.client.post('/teacher/mark-attendance', data={
                'subject_id': str(subj2_id),
                'batch_id': str(b1_id),
                'date': date.today().strftime('%Y-%m-%d'),
                'time': '10:00-12:00',
                'photos': (io.BytesIO(b'img'), 'sem2.jpg')
            }, content_type='multipart/form-data')

        with self.app.app_context():
            # Put s2 on HOLD -> promotion must block s2 and promote s1 to Sem 3 (Year 2)
            update_student_progression_state(s2_id, 'HOLD', reason='Fee hold', authorized_by_id=self.ids['hod_coe'])
            res = promote_students_authorized([s1_id, s2_id], self.ids['ay26'], 3, target_class_id=div3_id, authorized_by_id=self.ids['hod_coe'])
            self.assertEqual(len(res['promoted']), 1)
            self.assertEqual(len(res['blocked']), 1)
            self.assertEqual(res['promoted'][0]['to_year'], 2)
            self.assertEqual(res['promoted'][0]['to_semester'], 3)

            # Verify historical Sem 2 enrollment preserved & historical attendance remains immutable on Sem 2
            old_e1 = StudentAcademicEnrollment.query.get(e1_id)
            self.assertFalse(old_e1.is_current)
            self.assertEqual(old_e1.enrollment_status, 'PROMOTED')
            att = AttendanceRecord.query.filter_by(student_id=s1_id, subject_id=subj2_id).first()
            self.assertEqual(att.enrollment_id, e1_id)
            self.assertEqual(att.semester_number, 2)
            self.assertEqual(att.batch_id, b1_id)

        # HOD RBAC: cross-department HOD IT gets 403 on COE program config
        self._login(self.ids['hod_it'])
        r_403 = self.client.post('/hod/academic-structure/program/configure', data={
            'program_id': self.ids['prog_btech'], 'duration_years': 4, 'total_semesters': 8, 'semesters_per_year': 2
        })
        self.assertEqual(r_403.status_code, 403)

    def test_03_one_active_semester_rule_and_atomic_transition(self):
        with self.app.app_context():
            btech = Program.query.get(self.ids['prog_btech'])
            configure_program_structure(btech, 4, 8, 2, 'CREDIT_BASED', 2, self.ids['ay26'])

            cohort_y1 = AdmissionCohort(program_id=btech.id, code='COHORT-2026', name='2026 Batch', admission_year=2026)
            cohort_y2 = AdmissionCohort(program_id=btech.id, code='COHORT-2025', name='2025 Batch', admission_year=2025)
            db.session.add_all([cohort_y1, cohort_y2])
            db.session.commit()

            # Activate Sem 1 for Year 1 (2026 batch) and Sem 3 for Year 2 (2025 batch) independently
            ok1, _ = activate_or_transition_semester(btech.id, cohort_y1.id, self.ids['ay26'], 1, 1, actor_id=self.ids['hod_coe'])
            ok2, _ = activate_or_transition_semester(btech.id, cohort_y2.id, self.ids['ay26'], 2, 3, actor_id=self.ids['hod_coe'])
            self.assertTrue(ok1 and ok2)
            self.assertEqual(get_active_semester_for_scope(btech.id, cohort_y1.id, self.ids['ay26'], 1).semester_number, 1)
            self.assertEqual(get_active_semester_for_scope(btech.id, cohort_y2.id, self.ids['ay26'], 2).semester_number, 3)

            # Year mismatch rejected (Sem 3 cannot be activated on Year 1)
            ok_bad, msg_bad = activate_or_transition_semester(btech.id, cohort_y1.id, self.ids['ay26'], 1, 3, actor_id=self.ids['hod_coe'])
            self.assertFalse(ok_bad)
            self.assertIn('belongs to Year 2', msg_bad)

            # Database partial unique index prevents 2 active semesters in the same scope
            dup_act = CohortSemesterActivation(
                program_id=btech.id, cohort_id=cohort_y1.id,
                academic_year_id=self.ids['ay26'], year_of_study=1,
                semester_number=2, is_active=True
            )
            db.session.add(dup_act)
            with self.assertRaises(IntegrityError):
                db.session.commit()
            db.session.rollback()

            # Atomic transition Sem 1 -> Sem 2 for cohort_y1 Year 1
            ok_tr, _ = activate_or_transition_semester(btech.id, cohort_y1.id, self.ids['ay26'], 1, 2, actor_id=self.ids['hod_coe'], reason='Even sem start')
            self.assertTrue(ok_tr)
            self.assertEqual(CohortSemesterActivation.query.filter_by(
                program_id=btech.id, cohort_id=cohort_y1.id, academic_year_id=self.ids['ay26'], year_of_study=1, is_active=True
            ).count(), 1)
            self.assertEqual(get_active_semester_for_scope(btech.id, cohort_y1.id, self.ids['ay26'], 1).semester_number, 2)
            log = CohortSemesterTransitionLog.query.filter_by(cohort_id=cohort_y1.id, to_semester=2).first()
            self.assertEqual(log.from_semester, 1)

            c_y1_id = cohort_y1.id

        # Cross-dept HOD IT gets 403 on semester activation
        self._login(self.ids['hod_it'])
        r_403 = self.client.post('/hod/academic-structure/semester/activate', data={
            'program_id': self.ids['prog_btech'], 'cohort_id': c_y1_id,
            'academic_year_id': self.ids['ay26'], 'year_of_study': 1, 'target_semester_number': 1
        })
        self.assertEqual(r_403.status_code, 403)



if __name__ == '__main__':
    unittest.main()

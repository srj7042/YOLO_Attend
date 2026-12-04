"""
Automated tests for Automatic Academic Semester Progression:
- Scheduled automatic execution when scheduled_date <= today
- Idempotency on duplicate execution
- Failed job retry tracking & admin failure alert notifications
- Eligibility exceptions (HOLD, ALL_CLEAR backlogs) & exception override review
- Cross-year / cross-session rollover (Sem II -> Sem III, AY1 -> AY2)
- Historical AttendanceRecord & StudentAcademicEnrollment preservation
- Pre-transition & post-transition notifications for HOD, Class Teacher, Students
- Pause / Approve / Manual Execute controls & RBAC isolation (403)
"""

import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

_TEST_DB_FD, _TEST_DB_PATH = tempfile.mkstemp(suffix='.db')
os.environ['DATABASE_URL'] = f"sqlite:///{_TEST_DB_PATH}"
os.environ['DISABLE_SEMESTER_SCHEDULER'] = '1'

from app import create_app
from extensions import db
from models import (
    AcademicYear,
    AdmissionCohort,
    AttendanceRecord,
    Class,
    ClassTeacherAssignment,
    CohortSemesterActivation,
    Curriculum,
    CurriculumCourse,
    Department,
    Institution,
    Notification,
    Program,
    ProgramSemester,
    ProgressionException,
    SchedulerJobRun,
    SemesterTransitionSchedule,
    Student,
    StudentAcademicEnrollment,
    Subject,
    User,
)
from utils.academic_hierarchy_service import (
    activate_or_transition_semester,
    configure_program_structure,
)
from utils.semester_progression_service import (
    execute_semester_transition,
    preview_scheduled_transition,
    resolve_progression_exception,
    run_due_semester_transitions,
    schedule_semester_transition,
)


class TestAutoSemesterProgression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.app.config['WTF_CSRF_ENABLED'] = False

    def setUp(self):
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.session.rollback()
        db.session.remove()
        db.engine.dispose()
        db.drop_all()
        db.create_all()

        # Users: Admin, HOD (CSE), Other HOD (ECE), Class Teacher, 2 Students
        self.admin = User(username='admin_prog', email='admin@prog.test', role='admin', name='Sys Admin')
        self.admin.set_password('pass')
        self.dept = Department(code='CSE', name='Computer Science')
        self.other_dept = Department(code='ECE', name='Electronics')
        db.session.add_all([self.admin, self.dept, self.other_dept])
        db.session.flush()

        self.hod = User(username='hod_cse', email='hod_cse@prog.test', role='hod', name='CSE HOD', department='CSE')
        self.hod.set_password('pass')
        self.other_hod = User(username='hod_ece', email='hod_ece@prog.test', role='hod', name='ECE HOD', department='ECE')
        self.other_hod.set_password('pass')
        self.teacher = User(username='ct_cse', email='ct@prog.test', role='teacher', name='Class Teacher', department='CSE')
        self.teacher.set_password('pass')
        db.session.add_all([self.hod, self.other_hod, self.teacher])
        db.session.flush()

        # Academic Hierarchy
        self.inst = Institution(code='INST-1', name='Test Institute')
        self.ay1 = AcademicYear(name='2026-27', is_current=True)
        self.ay2 = AcademicYear(name='2027-28', is_current=False)
        db.session.add_all([self.inst, self.ay1, self.ay2])
        db.session.flush()

        self.program = Program(
            department_id=self.dept.id,
            code='BTECH-CSE',
            name='B.Tech CSE',
            duration_years=4,
            total_semesters=8,
            semesters_per_year=2,
            progression_rule='ALL_CLEAR',
            max_backlogs_for_promotion=0,
        )
        db.session.add(self.program)
        db.session.flush()

        self.cohort = AdmissionCohort(
            program_id=self.program.id,
            code='COHORT-2026',
            name='2026 Batch',
            admission_year=2026,
        )
        db.session.add(self.cohort)
        db.session.flush()

        # Configure Sem 1, Sem 2 in AY1 and Sem 3 in AY2
        configure_program_structure(
            self.program, 4, 8, 2,
            progression_rule='ALL_CLEAR', max_backlogs=0, academic_year_id=self.ay1.id,
        )
        ps2 = ProgramSemester.query.filter_by(program_id=self.program.id, academic_year_id=self.ay1.id, semester_number=2).first()
        ps2.end_date = date(2027, 5, 15)
        ps2.next_semester_number = 3
        ps2.next_academic_year_id = self.ay2.id
        ps2.auto_transition_enabled = True
        ps2.requires_approval = False

        ps3 = ProgramSemester(
            program_id=self.program.id,
            academic_year_id=self.ay2.id,
            year_of_study=2,
            year_label='Second Year',
            semester_number=3,
            semester_name='Semester III',
            start_date=date(2027, 7, 1),
            end_date=date(2027, 12, 15),
        )
        db.session.add(ps3)
        db.session.flush()

        # Activate Sem 1 initially
        ok, msg = activate_or_transition_semester(
            self.program.id, self.cohort.id, self.ay1.id, 1, 1,
            actor_id=self.hod.id, reason='Initial activation', enforce_dates=False,
        )
        assert ok, msg

        # Divisions & Class Teacher
        self.cls1 = Class(name='FY-CSE-A', section='A', year=1, semester_number=1, department_id=self.dept.id, program_id=self.program.id, cohort_id=self.cohort.id, academic_year_id=self.ay1.id)
        self.cls2 = Class(name='SY-CSE-A', section='A', year=2, semester_number=3, department_id=self.dept.id, program_id=self.program.id, cohort_id=self.cohort.id, academic_year_id=self.ay2.id)
        db.session.add_all([self.cls1, self.cls2])
        db.session.flush()

        db.session.add(ClassTeacherAssignment(class_id=self.cls1.id, teacher_id=self.teacher.id, is_active=True))

        # Students + Enrollments
        self.s1 = Student(
            student_id='S001', roll_number='101', name='Alice',
            branch='CSE', class_id=self.cls1.id,
            department_id=self.dept.id, cohort_id=self.cohort.id,
        )
        self.s2 = Student(
            student_id='S002', roll_number='102', name='Bob',
            branch='CSE', class_id=self.cls1.id,
            department_id=self.dept.id, cohort_id=self.cohort.id,
        )
        db.session.add_all([self.s1, self.s2])
        db.session.flush()

        self.stu_user1 = User(username='stu1', email='stu1@prog.test', role='student', name='Alice', department='CSE', student_id=self.s1.id)
        self.stu_user1.set_password('pass')
        self.stu_user2 = User(username='stu2', email='stu2@prog.test', role='student', name='Bob', department='CSE', student_id=self.s2.id)
        self.stu_user2.set_password('pass')
        db.session.add_all([self.stu_user1, self.stu_user2])
        db.session.flush()

        self.e1 = StudentAcademicEnrollment(
            student_id=self.s1.id, program_id=self.program.id, cohort_id=self.cohort.id,
            academic_year_id=self.ay1.id, year_of_study=1, semester_number=1,
            class_id=self.cls1.id, enrollment_status='ACTIVE', is_current=True,
        )
        self.e2 = StudentAcademicEnrollment(
            student_id=self.s2.id, program_id=self.program.id, cohort_id=self.cohort.id,
            academic_year_id=self.ay1.id, year_of_study=1, semester_number=1,
            class_id=self.cls1.id, enrollment_status='ACTIVE', is_current=True,
            backlog_subjects_json=json.dumps(['CS101']),
        )
        db.session.add_all([self.e1, self.e2])

        # Historical AttendanceRecord for s1 in Sem 1
        subj = Subject(name='Intro CS', code='CS101', class_id=self.cls1.id)
        db.session.add(subj)
        db.session.flush()
        db.session.add(AttendanceRecord(
            student_id=self.s1.id, subject_id=subj.id,
            date=date(2026, 9, 10), status='present', marked_by=self.teacher.id,
        ))
        db.session.commit()

        self.client = self.app.test_client()

    def tearDown(self):
        db.session.rollback()
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.ctx.pop()

    def _login(self, username, password='pass'):
        self.client.get('/auth/logout', follow_redirects=False)
        return self.client.post('/auth/login', data={'username': username, 'password': password}, follow_redirects=False)

    def test_scheduled_auto_execution_idempotency_exceptions_and_notifications(self):
        # Schedule Sem 1 -> Sem 2 on 2026-12-20 (auto_execute=True, requires_approval=False)
        ok, msg, sched = schedule_semester_transition(
            program_id=self.program.id,
            cohort_id=self.cohort.id,
            from_academic_year_id=self.ay1.id,
            from_year_of_study=1,
            from_semester_number=1,
            to_academic_year_id=self.ay1.id,
            to_year_of_study=1,
            to_semester_number=2,
            scheduled_date=date(2026, 12, 20),
            auto_execute=True,
            requires_approval=False,
            created_by_id=self.hod.id,
        )
        self.assertTrue(ok, msg)

        # Preview should show 1 eligible (Alice) and 1 ineligible (Bob with CS101 backlog under ALL_CLEAR)
        pv = preview_scheduled_transition(sched)
        self.assertEqual(pv['eligible_count'], 1)
        self.assertEqual(pv['ineligible_count'], 1)

        # Run scheduler 5 days before -> sends pre-notifications, does NOT execute yet
        run_due_semester_transitions(self.app, as_of_date=date(2026, 12, 15))
        db.session.refresh(sched)
        self.assertEqual(sched.status, 'SCHEDULED')
        self.assertIsNotNone(sched.pre_notified_at)
        self.assertGreaterEqual(Notification.query.filter_by(user_id=self.hod.id).count(), 1)
        self.assertGreaterEqual(Notification.query.filter_by(user_id=self.teacher.id).count(), 1)
        self.assertGreaterEqual(Notification.query.filter_by(user_id=self.stu_user1.id).count(), 1)

        # Run scheduler on due date -> executes transition atomically
        job_id = run_due_semester_transitions(self.app, as_of_date=date(2026, 12, 20))
        db.session.expire_all()
        job_run = SchedulerJobRun.query.get(job_id)
        self.assertEqual(job_run.status, 'SUCCESS')
        self.assertEqual(job_run.processed_count, 1)

        db.session.refresh(sched)
        self.assertEqual(sched.status, 'COMPLETED')

        # Active semester for cohort is now Sem 2 only (one active constraint)
        active_sems = CohortSemesterActivation.query.filter_by(
            program_id=self.program.id, cohort_id=self.cohort.id, is_active=True
        ).all()
        self.assertEqual(len(active_sems), 1)
        self.assertEqual(active_sems[0].semester_number, 2)

        # Alice promoted, historical Sem 1 enrollment preserved
        alice_curr = StudentAcademicEnrollment.query.filter_by(student_id=self.s1.id, is_current=True).one()
        self.assertEqual(alice_curr.semester_number, 2)
        alice_hist = StudentAcademicEnrollment.query.filter_by(student_id=self.s1.id, is_current=False).one()
        self.assertEqual(alice_hist.enrollment_status, 'PROMOTED')

        # Bob NOT promoted; ProgressionException created
        bob_curr = StudentAcademicEnrollment.query.filter_by(student_id=self.s2.id, is_current=True).one()
        self.assertEqual(bob_curr.semester_number, 1)
        exc = ProgressionException.query.filter_by(schedule_id=sched.id, student_id=self.s2.id).one()
        self.assertEqual(exc.status, 'PENDING_REVIEW')

        # Historical AttendanceRecord untouched
        self.assertEqual(AttendanceRecord.query.filter_by(student_id=self.s1.id).count(), 1)

        # Idempotency check: running again does not duplicate enrollments
        ok2, msg2, summary2 = execute_semester_transition(sched.id)
        self.assertTrue(ok2)
        self.assertTrue(summary2.get('already_completed'))
        self.assertEqual(StudentAcademicEnrollment.query.filter_by(student_id=self.s1.id).count(), 2)

        # Resolve Bob's exception via APPROVED_OVERRIDE
        ok_res, msg_res = resolve_progression_exception(exc.id, 'APPROVED_OVERRIDE', self.hod.id, notes='Special dean permit')
        self.assertTrue(ok_res, msg_res)
        db.session.refresh(exc)
        self.assertEqual(exc.status, 'APPROVED_OVERRIDE')
        bob_after = StudentAcademicEnrollment.query.filter_by(student_id=self.s2.id, is_current=True).one()
        self.assertEqual(bob_after.semester_number, 2)

    def test_cross_year_session_rollover_and_curriculum_sync(self):
        # Transition Cohort from Sem 1 -> Sem 2 first, then schedule Sem 2 (AY1, Y1) -> Sem 3 (AY2, Y2)
        activate_or_transition_semester(
            self.program.id, self.cohort.id, self.ay1.id, 1, 2,
            actor_id=self.hod.id, reason='Prep Sem 2', enforce_dates=False,
        )
        # Move Alice to Sem 2
        self.e1.semester_number = 2
        # Add active Curriculum for AY2 Year 2 Sem 3
        curr = Curriculum(
            department_id=self.dept.id, program_id=self.program.id,
            academic_year_id=self.ay2.id, academic_year_label='2027-28',
            year_level=2, semester=3, title='SY CSE Sem 3', status='Active', is_archived=False,
        )
        db.session.add(curr)
        db.session.flush()
        db.session.add(CurriculumCourse(
            curriculum_id=curr.id, course_code='CS201', course_name='Data Structures',
            course_category='Core', subject_type='Theory', l_hours=3, total_weekly_hours=3, credits=4,
            total_marks=100,
        ))
        db.session.commit()

        # Schedule using ProgramSemester defaults (ps2 -> Sem 3 in ay2)
        ok, msg, sched = schedule_semester_transition(
            program_id=self.program.id,
            cohort_id=self.cohort.id,
            from_academic_year_id=self.ay1.id,
            from_year_of_study=1,
            from_semester_number=2,
            target_class_id=self.cls2.id,
            created_by_id=self.hod.id,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(sched.to_academic_year_id, self.ay2.id)
        self.assertEqual(sched.to_semester_number, 3)
        self.assertEqual(sched.to_year_of_study, 2)

        ok_exec, msg_exec, summary = execute_semester_transition(sched.id, actor_id=self.hod.id)
        self.assertTrue(ok_exec, msg_exec)
        self.assertEqual(summary['promoted_count'], 1)
        self.assertGreaterEqual(summary['synced_offerings'], 1)

        alice_y2 = StudentAcademicEnrollment.query.filter_by(student_id=self.s1.id, is_current=True).one()
        self.assertEqual(alice_y2.academic_year_id, self.ay2.id)
        self.assertEqual(alice_y2.year_of_study, 2)
        self.assertEqual(alice_y2.semester_number, 3)
        self.assertEqual(alice_y2.class_id, self.cls2.id)

    def test_failed_job_retry_and_admin_alert(self):
        ok, _, sched = schedule_semester_transition(
            program_id=self.program.id,
            cohort_id=self.cohort.id,
            from_academic_year_id=self.ay1.id,
            from_year_of_study=1,
            from_semester_number=1,
            to_academic_year_id=self.ay1.id,
            to_year_of_study=1,
            to_semester_number=2,
            scheduled_date=date(2026, 12, 20),
            auto_execute=True,
            requires_approval=False,
            max_retries=2,
        )
        self.assertTrue(ok)

        with patch('utils.semester_progression_service.activate_or_transition_semester', side_effect=RuntimeError('Simulated DB lock')):
            run_due_semester_transitions(self.app, as_of_date=date(2026, 12, 20))
            db.session.refresh(sched)
            self.assertEqual(sched.retry_count, 1)
            self.assertEqual(sched.status, 'SCHEDULED')

            run_due_semester_transitions(self.app, as_of_date=date(2026, 12, 20))
            db.session.refresh(sched)
            self.assertEqual(sched.retry_count, 2)
            self.assertEqual(sched.status, 'FAILED')

        admin_alerts = Notification.query.filter_by(user_id=self.admin.id, category='scheduler_alert').all()
        self.assertEqual(len(admin_alerts), 2)

    def test_pause_approve_manual_execute_and_rbac(self):
        ok, _, sched = schedule_semester_transition(
            program_id=self.program.id,
            cohort_id=self.cohort.id,
            from_academic_year_id=self.ay1.id,
            from_year_of_study=1,
            from_semester_number=1,
            to_academic_year_id=self.ay1.id,
            to_year_of_study=1,
            to_semester_number=2,
            scheduled_date=date(2026, 12, 20),
            auto_execute=True,
            requires_approval=True,
            created_by_id=self.hod.id,
        )
        self.assertTrue(ok)

        # Cross-department HOD must receive 403
        self._login('hod_ece')
        resp_forbidden = self.client.get(f'/hod/progression-dashboard/{sched.id}/preview')
        self.assertEqual(resp_forbidden.status_code, 403)
        resp_pause_403 = self.client.post(f'/hod/progression-dashboard/{sched.id}/pause')
        self.assertEqual(resp_pause_403.status_code, 403)

        # Teacher must also be blocked (redirected away by role_required)
        self._login('ct_cse')
        resp_teacher = self.client.get('/hod/progression-dashboard', follow_redirects=False)
        self.assertIn(resp_teacher.status_code, (302, 403))

        # Authorized CSE HOD: dashboard loads (200), pause -> resume -> approve -> manual execute
        self._login('hod_cse')
        resp_dash = self.client.get('/hod/progression-dashboard')
        self.assertEqual(resp_dash.status_code, 200)

        self.client.post(f'/hod/progression-dashboard/{sched.id}/pause')
        db.session.refresh(sched)
        self.assertEqual(sched.status, 'PAUSED')

        # Scheduler skips PAUSED
        run_due_semester_transitions(self.app, as_of_date=date(2026, 12, 25))
        db.session.refresh(sched)
        self.assertEqual(sched.status, 'PAUSED')

        self.client.post(f'/hod/progression-dashboard/{sched.id}/approve')
        db.session.refresh(sched)
        self.assertTrue(sched.is_approved)
        self.assertEqual(sched.status, 'SCHEDULED')

        self.client.post(f'/hod/progression-dashboard/{sched.id}/execute')
        db.session.refresh(sched)
        self.assertEqual(sched.status, 'COMPLETED')


if __name__ == '__main__':
    unittest.main()

"""
Automatic Academic Semester Progression Service.

Handles scheduled semester transitions, eligibility evaluation, exception
workflows, idempotent execution, retries, pre/post notifications, and
failure alerting without duplicating existing academic hierarchy or
curriculum services.
"""
import json
import logging
from datetime import date, datetime, timedelta

from models import (
    AcademicYear,
    AdmissionCohort,
    Class,
    ClassTeacherAssignment,
    CohortSemesterActivation,
    Curriculum,
    Department,
    Notification,
    Program,
    ProgramSemester,
    ProgressionException,
    SchedulerJobRun,
    SemesterTransitionSchedule,
    Student,
    StudentAcademicEnrollment,
    User,
    db,
)
from utils.academic_hierarchy_service import (
    activate_or_transition_semester,
    offer_curriculum_to_division,
    promote_students_authorized,
)

logger = logging.getLogger(__name__)


def evaluate_student_eligibility(enrollment, program):
    """
    Evaluate whether an enrolled student is eligible for automatic semester promotion
    based on enrollment status and the program's configured progression_rule.
    Returns (eligible: bool, reason: str).
    """
    status = (enrollment.enrollment_status or 'ACTIVE').upper()
    if status in ('HOLD', 'DETAINED'):
        return False, f"Student enrollment status is {status}."
    if status != 'ACTIVE':
        return False, f"Enrollment status '{status}' is not eligible for promotion."

    backlogs = enrollment.backlogs
    rule = (program.progression_rule or 'CREDIT_BASED').upper()
    max_backlogs = program.max_backlogs_for_promotion if program.max_backlogs_for_promotion is not None else 4

    if rule == 'ALL_CLEAR' and len(backlogs) > 0:
        return False, f"Program rule ALL_CLEAR prohibits backlogs ({len(backlogs)} active: {', '.join(backlogs)})."
    if rule == 'CREDIT_BASED' and len(backlogs) > max_backlogs:
        return False, f"Backlog count ({len(backlogs)}) exceeds maximum allowed ({max_backlogs})."

    return True, "Eligible for promotion."


def schedule_semester_transition(
    program_id,
    cohort_id,
    from_academic_year_id,
    from_year_of_study,
    from_semester_number,
    to_academic_year_id=None,
    to_year_of_study=None,
    to_semester_number=None,
    scheduled_date=None,
    target_class_id=None,
    auto_execute=True,
    requires_approval=None,
    created_by_id=None,
    max_retries=3,
):
    """
    Create (or return existing idempotent) SemesterTransitionSchedule.
    Resolves missing target fields from the configured ProgramSemester record.
    Returns (ok: bool, message: str, schedule: SemesterTransitionSchedule | None).
    """
    program = Program.query.get(program_id)
    cohort = AdmissionCohort.query.get(cohort_id)
    if not program or not cohort:
        return False, "Invalid program or admission cohort.", None

    from_ps = ProgramSemester.query.filter_by(
        program_id=program_id,
        academic_year_id=from_academic_year_id,
        year_of_study=from_year_of_study,
        semester_number=from_semester_number,
    ).first()

    if to_semester_number is None:
        if from_ps and from_ps.next_semester_number is not None:
            to_semester_number = from_ps.next_semester_number
        else:
            to_semester_number = from_semester_number + 1

    if to_academic_year_id is None:
        if from_ps and from_ps.next_academic_year_id is not None:
            to_academic_year_id = from_ps.next_academic_year_id
        else:
            to_academic_year_id = from_academic_year_id

    if to_year_of_study is None:
        to_ps = ProgramSemester.query.filter_by(
            program_id=program_id,
            academic_year_id=to_academic_year_id,
            semester_number=to_semester_number,
        ).first()
        if to_ps:
            to_year_of_study = to_ps.year_of_study
        else:
            sem_per_year = max(1, program.semesters_per_year or 2)
            to_year_of_study = ((to_semester_number - 1) // sem_per_year) + 1

    if scheduled_date is None:
        if from_ps and from_ps.end_date:
            scheduled_date = from_ps.end_date
        else:
            return False, "Scheduled transition date or source semester end_date is required.", None

    if requires_approval is None:
        requires_approval = bool(from_ps.requires_approval) if from_ps else True

    if auto_execute is None and from_ps is not None:
        auto_execute = bool(from_ps.auto_transition_enabled)

    idempotency_key = (
        f"p{program_id}-c{cohort_id}-ay{from_academic_year_id}-"
        f"y{from_year_of_study}-s{from_semester_number}-to-ay{to_academic_year_id}-s{to_semester_number}"
    )

    existing = SemesterTransitionSchedule.query.filter_by(idempotency_key=idempotency_key).first()
    if existing:
        return True, "Transition schedule already exists (idempotent).", existing

    schedule = SemesterTransitionSchedule(
        program_id=program_id,
        cohort_id=cohort_id,
        from_academic_year_id=from_academic_year_id,
        from_year_of_study=from_year_of_study,
        from_semester_number=from_semester_number,
        to_academic_year_id=to_academic_year_id,
        to_year_of_study=to_year_of_study,
        to_semester_number=to_semester_number,
        target_class_id=target_class_id,
        scheduled_date=scheduled_date,
        auto_execute=bool(auto_execute),
        requires_approval=bool(requires_approval),
        is_approved=not bool(requires_approval),
        approved_by_id=created_by_id if not requires_approval else None,
        approved_at=datetime.utcnow() if not requires_approval else None,
        status='SCHEDULED',
        max_retries=max(1, int(max_retries or 3)),
        idempotency_key=idempotency_key,
        created_by_id=created_by_id,
    )
    db.session.add(schedule)
    db.session.commit()
    return True, "Semester transition scheduled.", schedule


def _get_scope_enrollments(schedule):
    return StudentAcademicEnrollment.query.filter_by(
        program_id=schedule.program_id,
        cohort_id=schedule.cohort_id,
        academic_year_id=schedule.from_academic_year_id,
        year_of_study=schedule.from_year_of_study,
        semester_number=schedule.from_semester_number,
        is_current=True,
    ).all()


def preview_scheduled_transition(schedule):
    """
    Dry-run evaluation of a scheduled transition.
    Returns dict with eligible list, ineligible list, counts, and progression rule.
    """
    program = schedule.program or Program.query.get(schedule.program_id)
    enrollments = _get_scope_enrollments(schedule)
    eligible = []
    ineligible = []

    for enr in enrollments:
        ok, reason = evaluate_student_eligibility(enr, program)
        entry = {
            'enrollment_id': enr.id,
            'student_id': enr.student_id,
            'student_name': enr.student.name if enr.student else f'Student #{enr.student_id}',
            'roll_no': enr.student.roll_number if enr.student else '',
            'status': enr.enrollment_status,
            'backlogs': enr.backlogs,
            'reason': reason,
        }
        if ok:
            eligible.append(entry)
        else:
            ineligible.append(entry)

    return {
        'schedule_id': schedule.id,
        'progression_rule': program.progression_rule if program else 'CREDIT_BASED',
        'max_backlogs': program.max_backlogs_for_promotion if program else 4,
        'total_students': len(enrollments),
        'eligible_count': len(eligible),
        'ineligible_count': len(ineligible),
        'eligible': eligible,
        'ineligible': ineligible,
    }


def _collect_stakeholder_user_ids(schedule, enrollments):
    """Return (hod_user_ids, teacher_user_ids, student_user_ids) for notifications."""
    program = schedule.program or Program.query.get(schedule.program_id)
    dept_id = program.department_id if program else None

    hod_ids = set()
    if dept_id:
        dept = Department.query.get(dept_id)
        if dept:
            dept_keys = {k.strip().lower() for k in (dept.code, dept.name) if k}
            hods = User.query.filter_by(role='hod', is_active_account=True).all()
            hod_ids = {
                u.id for u in hods
                if u.department and u.department.strip().lower() in dept_keys
            }

    class_ids = {enr.class_id for enr in enrollments if enr.class_id}
    if schedule.target_class_id:
        class_ids.add(schedule.target_class_id)

    teacher_ids = set()
    if class_ids:
        assignments = ClassTeacherAssignment.query.filter(
            ClassTeacherAssignment.class_id.in_(class_ids),
            ClassTeacherAssignment.is_active == True,
        ).all()
        teacher_ids = {a.teacher_id for a in assignments if a.teacher_id}

    student_ids = {enr.student_id for enr in enrollments if enr.student_id}
    student_user_ids = set()
    if student_ids:
        stu_users = User.query.filter(
            User.student_id.in_(student_ids),
            User.is_active_account == True,
        ).all()
        student_user_ids = {u.id for u in stu_users}

    return hod_ids, teacher_ids, student_user_ids


def _notify_users(user_ids, title, message, category='semester_progression', link_url='/hod/progression-dashboard'):
    for uid in user_ids:
        db.session.add(Notification(
            user_id=uid,
            title=title,
            message=message,
            category=category,
            link_url=link_url,
        ))


def send_pre_transition_notifications(schedule):
    """Send upcoming transition reminders once to HOD, Class Teachers, and Students."""
    if schedule.pre_notified_at is not None:
        return 0

    enrollments = _get_scope_enrollments(schedule)
    hod_ids, teacher_ids, student_user_ids = _collect_stakeholder_user_ids(schedule, enrollments)
    prog_name = schedule.program.code if schedule.program else f'Program #{schedule.program_id}'
    cohort_name = schedule.cohort.code if schedule.cohort else f'Cohort #{schedule.cohort_id}'

    title = f"Upcoming Semester Transition: {prog_name} ({cohort_name})"
    msg = (
        f"Semester {schedule.from_semester_number} -> Semester {schedule.to_semester_number} "
        f"is scheduled for {schedule.scheduled_date.strftime('%Y-%m-%d')}."
    )
    _notify_users(hod_ids, title, msg, link_url='/hod/progression-dashboard')
    _notify_users(teacher_ids, title, msg, link_url='/teacher/dashboard')
    _notify_users(student_user_ids, title, msg, link_url='/student/dashboard')

    schedule.pre_notified_at = datetime.utcnow()
    db.session.commit()
    return len(hod_ids) + len(teacher_ids) + len(student_user_ids)


def _notify_admins_of_failure(schedule, error_message):
    """Alert active administrators when a scheduled transition fails."""
    try:
        admins = User.query.filter_by(role='admin', is_active_account=True).all()
        admin_ids = {a.id for a in admins}
        if not admin_ids:
            return
        _notify_users(
            admin_ids,
            title=f"Semester Transition Failed (#{schedule.id})",
            message=(
                f"Transition Sem {schedule.from_semester_number} -> Sem {schedule.to_semester_number} "
                f"failed (attempt {schedule.retry_count}/{schedule.max_retries}): {error_message[:250]}"
            ),
            category='scheduler_alert',
            link_url='/hod/progression-dashboard',
        )
        db.session.commit()
    except Exception:
        logger.exception("Failed to create admin failure notification")
        db.session.rollback()


def _sync_curriculum_and_offerings(schedule, enrollments):
    """
    Ensure active Curriculum for the target semester is offered to target division(s).
    """
    target_curricula = Curriculum.query.filter_by(
        program_id=schedule.program_id,
        academic_year_id=schedule.to_academic_year_id,
        year_level=schedule.to_year_of_study,
        semester=schedule.to_semester_number,
        status='Active',
        is_archived=False,
    ).all()
    if not target_curricula:
        return 0

    target_class_ids = set()
    if schedule.target_class_id:
        target_class_ids.add(schedule.target_class_id)
    else:
        for enr in enrollments:
            if enr.class_id:
                target_class_ids.add(enr.class_id)

    synced = 0
    for curr in target_curricula:
        for cid in target_class_ids:
            ok, _, count = offer_curriculum_to_division(curr, cid, academic_year_id=schedule.to_academic_year_id)
            if ok:
                synced += count
    return synced


def execute_semester_transition(schedule_id, actor_id=None, force_manual=False):
    """
    Execute a SemesterTransitionSchedule atomically and idempotently.
    Returns (ok: bool, message: str, summary: dict).
    """
    schedule = SemesterTransitionSchedule.query.get(schedule_id)
    if not schedule:
        return False, "Transition schedule not found.", {}

    if schedule.status == 'COMPLETED':
        return True, "Transition already completed (idempotent skip).", {
            'already_completed': True,
            'schedule_id': schedule.id,
        }

    if schedule.status == 'PAUSED' and not force_manual:
        return False, "Transition schedule is paused.", {}

    if schedule.requires_approval and not schedule.is_approved and not force_manual:
        return False, "Transition requires HOD/Admin approval before execution.", {}

    try:
        program = schedule.program or Program.query.get(schedule.program_id)
        enrollments = _get_scope_enrollments(schedule)
        hod_ids, teacher_ids, student_user_ids = _collect_stakeholder_user_ids(schedule, enrollments)

        # 1. Atomically transition active semester for this cohort/year scope
        # If crossing year_of_study or academic_year boundary, deactivate source scope first
        if (
            schedule.to_academic_year_id != schedule.from_academic_year_id
            or schedule.to_year_of_study != schedule.from_year_of_study
        ):
            source_acts = CohortSemesterActivation.query.filter_by(
                program_id=schedule.program_id,
                cohort_id=schedule.cohort_id,
                academic_year_id=schedule.from_academic_year_id,
                year_of_study=schedule.from_year_of_study,
                is_active=True,
            ).all()
            now = datetime.utcnow()
            for act in source_acts:
                act.is_active = False
                act.deactivated_at = now
            db.session.flush()

        ok, sem_msg = activate_or_transition_semester(
            program_id=schedule.program_id,
            cohort_id=schedule.cohort_id,
            academic_year_id=schedule.to_academic_year_id,
            year_of_study=schedule.to_year_of_study,
            target_semester_number=schedule.to_semester_number,
            actor_id=actor_id,
            reason=f"Automatic progression schedule #{schedule.id}",
            enforce_dates=False,
        )
        if not ok:
            raise RuntimeError(f"Semester activation failed: {sem_msg}")

        # 2. Evaluate student eligibility: promote eligible, create ProgressionException for ineligible
        eligible_student_ids = []
        exception_count = 0
        held_user_ids = set()

        for enr in enrollments:
            is_eligible, reason = evaluate_student_eligibility(enr, program)
            if is_eligible:
                eligible_student_ids.append(enr.student_id)
            else:
                existing_exc = ProgressionException.query.filter_by(
                    schedule_id=schedule.id,
                    student_id=enr.student_id,
                ).first()
                if not existing_exc:
                    db.session.add(ProgressionException(
                        schedule_id=schedule.id,
                        student_id=enr.student_id,
                        enrollment_id=enr.id,
                        reason=reason,
                        backlog_subjects_json=enr.backlog_subjects_json,
                        status='PENDING_REVIEW',
                    ))
                    exception_count += 1
                if enr.student_id:
                    stu_u = User.query.filter_by(student_id=enr.student_id, is_active_account=True).first()
                    if stu_u:
                        held_user_ids.add(stu_u.id)

        promoted_count = 0
        if eligible_student_ids:
            promo_res = promote_students_authorized(
                student_ids=eligible_student_ids,
                target_academic_year_id=schedule.to_academic_year_id,
                target_semester_number=schedule.to_semester_number,
                target_class_id=schedule.target_class_id,
                authorized_by_id=actor_id,
                reason=f"Semester progression schedule #{schedule.id}",
            )
            promoted_count = len(promo_res.get('promoted', []))

        # 3. Sync curriculum offerings for the target semester
        synced_offerings = _sync_curriculum_and_offerings(schedule, enrollments)

        # 4. Mark schedule completed
        schedule.status = 'COMPLETED'
        schedule.executed_at = datetime.utcnow()
        schedule.last_error = None
        if force_manual and not schedule.is_approved:
            schedule.is_approved = True
            schedule.approved_by_id = actor_id
            schedule.approved_at = datetime.utcnow()

        # 5. Send post-transition notifications
        prog_code = program.code if program else f'Program #{schedule.program_id}'
        post_title = f"Semester Transition Completed: {prog_code}"
        post_msg = (
            f"Transitioned Sem {schedule.from_semester_number} -> Sem {schedule.to_semester_number}. "
            f"Promoted: {promoted_count}, Pending Exceptions: {exception_count}."
        )
        _notify_users(hod_ids, post_title, post_msg, link_url='/hod/progression-dashboard')
        _notify_users(teacher_ids, post_title, post_msg, link_url='/teacher/dashboard')

        promoted_user_ids = student_user_ids - held_user_ids
        _notify_users(
            promoted_user_ids,
            title=f"Promoted to Semester {schedule.to_semester_number}",
            message=f"You have been promoted to {prog_code} Semester {schedule.to_semester_number}.",
            link_url='/student/dashboard',
        )
        _notify_users(
            held_user_ids,
            title="Semester Progression Review Required",
            message=(
                f"Your progression to Semester {schedule.to_semester_number} is pending academic review. "
                "Please contact your Class Teacher or HOD."
            ),
            link_url='/student/dashboard',
        )

        db.session.commit()
        return True, post_msg, {
            'schedule_id': schedule.id,
            'promoted_count': promoted_count,
            'exception_count': exception_count,
            'synced_offerings': synced_offerings,
        }

    except Exception as exc:
        db.session.rollback()
        err_msg = str(exc)
        logger.exception("Semester transition #%s failed: %s", schedule_id, err_msg)

        # Record retry & failure status in a clean transaction
        sched = SemesterTransitionSchedule.query.get(schedule_id)
        if sched:
            sched.retry_count = (sched.retry_count or 0) + 1
            sched.last_error = err_msg[:1000]
            if sched.retry_count >= (sched.max_retries or 3):
                sched.status = 'FAILED'
            db.session.commit()
            _notify_admins_of_failure(sched, err_msg)
        return False, err_msg, {}


def resolve_progression_exception(exception_id, decision, actor_id, target_class_id=None, notes=''):
    """
    Resolve a PENDING_REVIEW ProgressionException.
    decision: 'APPROVED_OVERRIDE', 'DEFERRED', or 'HELD'.
    """
    exc = ProgressionException.query.get(exception_id)
    if not exc:
        return False, "Progression exception not found."

    decision = (decision or '').upper()
    if decision not in ('APPROVED_OVERRIDE', 'DEFERRED', 'HELD'):
        return False, f"Invalid decision '{decision}'."

    schedule = exc.schedule
    if decision == 'APPROVED_OVERRIDE':
        promo_res = promote_students_authorized(
            student_ids=[exc.student_id],
            target_academic_year_id=schedule.to_academic_year_id,
            target_semester_number=schedule.to_semester_number,
            target_class_id=target_class_id or schedule.target_class_id,
            authorized_by_id=actor_id,
            reason=f"Exception override (#{exc.id}): {notes or 'Authorized override'}",
            override_eligibility=True,
        )
        if not promo_res.get('promoted'):
            return False, f"Override promotion failed: {promo_res.get('blocked')}"

    elif decision == 'HELD' and exc.enrollment:
        exc.enrollment.enrollment_status = 'HOLD'

    exc.status = decision
    exc.reviewed_by_id = actor_id
    exc.reviewed_at = datetime.utcnow()
    exc.resolution_notes = (notes or '')[:300]
    db.session.commit()
    return True, f"Exception #{exc.id} marked as {decision}."


def run_due_semester_transitions(app, as_of_date=None):
    """
    Background job entrypoint:
    1. Sends pre-transition notifications for schedules due within 7 days.
    2. Executes all due SCHEDULED transitions where auto_execute=True and
       (not requires_approval or is_approved) and retry_count < max_retries.
    3. Records a SchedulerJobRun audit row.
    """
    today = as_of_date or date.today()
    with app.app_context():
        job_run = SchedulerJobRun(
            job_name='semester_progression_tick',
            started_at=datetime.utcnow(),
            status='RUNNING',
        )
        db.session.add(job_run)
        db.session.commit()

        processed = 0
        failed = 0
        details = []

        try:
            # Pre-notifications for upcoming transitions within 7 days
            notify_cutoff = today + timedelta(days=7)
            upcoming = SemesterTransitionSchedule.query.filter(
                SemesterTransitionSchedule.status == 'SCHEDULED',
                SemesterTransitionSchedule.pre_notified_at.is_(None),
                SemesterTransitionSchedule.scheduled_date <= notify_cutoff,
            ).all()
            for sched in upcoming:
                sent = send_pre_transition_notifications(sched)
                details.append(f"Pre-notified schedule #{sched.id} ({sent} recipients)")

            # Execute due transitions
            due_schedules = SemesterTransitionSchedule.query.filter(
                SemesterTransitionSchedule.status == 'SCHEDULED',
                SemesterTransitionSchedule.auto_execute == True,
                SemesterTransitionSchedule.scheduled_date <= today,
            ).order_by(SemesterTransitionSchedule.scheduled_date.asc(), SemesterTransitionSchedule.id.asc()).all()

            for sched in due_schedules:
                if sched.requires_approval and not sched.is_approved:
                    continue
                if (sched.retry_count or 0) >= (sched.max_retries or 3):
                    continue
                ok, msg, _ = execute_semester_transition(sched.id, actor_id=None, force_manual=False)
                if ok:
                    processed += 1
                    details.append(f"Schedule #{sched.id}: OK - {msg}")
                else:
                    failed += 1
                    details.append(f"Schedule #{sched.id}: FAIL - {msg}")

            job_run.finished_at = datetime.utcnow()
            job_run.processed_count = processed
            job_run.failed_count = failed
            job_run.status = 'PARTIAL' if (failed > 0 and processed > 0) else ('FAILED' if failed > 0 else 'SUCCESS')
            job_run.details = '\n'.join(details) if details else 'No due transitions.'
            db.session.commit()
        except Exception as exc:
            logger.exception("SchedulerJobRun failed: %s", exc)
            db.session.rollback()
            jr = SchedulerJobRun.query.get(job_run.id)
            if jr:
                jr.finished_at = datetime.utcnow()
                jr.status = 'FAILED'
                jr.failed_count = failed + 1
                jr.details = str(exc)[:1000]
                db.session.commit()
        return job_run.id

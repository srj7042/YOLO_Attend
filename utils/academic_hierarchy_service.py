"""
University Academic Hierarchy & Student Progression Service.
Manages configurable Program/Semester structures, Admission Cohorts,
Academic Sessions, Dynamic Divisions, Course Offerings, and Authorized
Student Progression (semester promotion, year rollover, backlogs, holds, corrections).
"""

import json
from datetime import datetime
from sqlalchemy import func
from extensions import db
from models import (
    Institution, Department, Program, AdmissionCohort, AcademicYear,
    ProgramSemester, Class, Student, Subject, Curriculum, CurriculumCourse,
    CourseOffering, StudentAcademicEnrollment, StudentProgressionLog,
    CohortSemesterActivation, CohortSemesterTransitionLog
)


def configure_program_structure(program, duration_years, total_semesters, semesters_per_year,
                                progression_rule='CREDIT_BASED', max_backlogs=4,
                                academic_year_id=None, semester_configs=None):
    """
    Configures any program's duration and semester structure dynamically (e.g., 2yr/4sem, 3yr/6sem, 4yr/8sem).
    Creates or updates ProgramSemester records for the given AcademicYear.
    """
    if duration_years < 1 or total_semesters < 1 or semesters_per_year < 1:
        return False, "Duration years, total semesters, and semesters per year must be >= 1."

    program.duration_years = int(duration_years)
    program.total_semesters = int(total_semesters)
    program.semesters_per_year = int(semesters_per_year)
    if progression_rule in ('ALL_CLEAR', 'CREDIT_BASED', 'FLEXIBLE'):
        program.progression_rule = progression_rule
    program.max_backlogs_for_promotion = max(0, int(max_backlogs))

    default_year_labels = {
        1: 'First Year', 2: 'Second Year', 3: 'Third Year',
        4: 'Fourth Year', 5: 'Fifth Year', 6: 'Sixth Year'
    }

    if semester_configs:
        for sc in semester_configs:
            sem_num = int(sc['semester_number'])
            yr_study = int(sc.get('year_of_study') or (((sem_num - 1) // program.semesters_per_year) + 1))
            ps = ProgramSemester.query.filter_by(
                program_id=program.id,
                academic_year_id=academic_year_id,
                semester_number=sem_num
            ).first()
            if not ps:
                ps = ProgramSemester(
                    program_id=program.id,
                    academic_year_id=academic_year_id,
                    semester_number=sem_num
                )
                db.session.add(ps)
            ps.year_of_study = yr_study
            ps.year_label = sc.get('year_label') or default_year_labels.get(yr_study, f'Year {yr_study}')
            ps.semester_name = sc.get('semester_name') or f'Semester {sem_num}'
            ps.duration_weeks = int(sc.get('duration_weeks') or 16)
            ps.start_date = sc.get('start_date')
            ps.end_date = sc.get('end_date')
            ps.is_active = True
    else:
        for sem_num in range(1, program.total_semesters + 1):
            yr_study = ((sem_num - 1) // program.semesters_per_year) + 1
            ps = ProgramSemester.query.filter_by(
                program_id=program.id,
                academic_year_id=academic_year_id,
                semester_number=sem_num
            ).first()
            if not ps:
                db.session.add(ProgramSemester(
                    program_id=program.id,
                    academic_year_id=academic_year_id,
                    year_of_study=yr_study,
                    year_label=default_year_labels.get(yr_study, f'Year {yr_study}'),
                    semester_number=sem_num,
                    semester_name=f'Semester {sem_num}',
                    duration_weeks=16,
                    is_active=True
                ))

    db.session.commit()
    return True, f"Configured {program.code}: {program.duration_years} yr(s), {program.total_semesters} semester(s)."


def create_dynamic_division(program_id, cohort_id, academic_year_id, semester_number, section_label, division_name=None):
    """
    Creates a Division (Class) dynamically for a specific Program, Admission Cohort,
    Academic Session, and Semester without hardcoded A/B/C restrictions.
    """
    prog = Program.query.get(program_id)
    cohort = AdmissionCohort.query.get(cohort_id) if cohort_id else None
    ay = AcademicYear.query.get(academic_year_id) if academic_year_id else None
    if not prog:
        return False, "Invalid program.", None

    sec = (section_label or '').strip()
    if not sec:
        return False, "Division/Section label is required.", None

    ps = ProgramSemester.query.filter_by(
        program_id=prog.id,
        academic_year_id=academic_year_id,
        semester_number=int(semester_number)
    ).first()
    yr_of_study = ps.year_of_study if ps else (((int(semester_number) - 1) // (prog.semesters_per_year or 2)) + 1)

    name = (division_name or f"{prog.code} Sem {semester_number}").strip()
    existing = Class.query.filter(
        Class.department_id == prog.department_id,
        Class.program_id == prog.id,
        Class.academic_year_id == academic_year_id,
        Class.semester_number == int(semester_number),
        func.lower(Class.section) == sec.lower()
    ).first()
    if existing:
        return False, f"Division '{sec}' already exists for {prog.code} Sem {semester_number} in this session.", existing

    cls = Class(
        name=name,
        section=sec,
        year=yr_of_study,
        department_id=prog.department_id,
        program_id=prog.id,
        cohort_id=cohort.id if cohort else None,
        academic_year_id=ay.id if ay else None,
        program_semester_id=ps.id if ps else None,
        semester_number=int(semester_number),
        is_active=True
    )
    db.session.add(cls)
    db.session.commit()
    return True, f"Created division '{cls.full_name}' (Year {yr_of_study}, Sem {semester_number}).", cls


def offer_curriculum_to_division(curriculum, class_id, academic_year_id=None):
    """
    Creates CourseOfferings + operational Subjects for a division from an existing
    Curriculum without duplicating CurriculumCourse definitions.
    """
    cls = Class.query.get(class_id)
    if not cls or cls.department_id != curriculum.department_id:
        return False, "Division does not belong to curriculum department.", 0

    ay_id = academic_year_id or cls.academic_year_id or curriculum.academic_year_id
    ps = ProgramSemester.query.filter_by(
        program_id=curriculum.program_id or cls.program_id,
        academic_year_id=ay_id,
        semester_number=curriculum.semester
    ).first()

    created_offerings = 0
    for cc in curriculum.active_courses:
        existing_subj = Subject.query.filter(
            Subject.class_id == cls.id,
            func.lower(Subject.code) == cc.course_code.lower()
        ).first()
        if not existing_subj:
            existing_subj = Subject(
                name=cc.course_name,
                code=cc.course_code,
                class_id=cls.id,
                credits=int(round(cc.credits or 0)),
                subject_type=cc.subject_type
            )
            db.session.add(existing_subj)
            db.session.flush()

        if not cc.linked_subject_id:
            cc.linked_subject_id = existing_subj.id

        offering = CourseOffering.query.filter_by(
            curriculum_course_id=cc.id,
            academic_year_id=ay_id,
            class_id=cls.id,
            semester_number=curriculum.semester
        ).first()
        if not offering:
            db.session.add(CourseOffering(
                curriculum_course_id=cc.id,
                academic_year_id=ay_id,
                program_semester_id=ps.id if ps else None,
                class_id=cls.id,
                subject_id=existing_subj.id,
                semester_number=curriculum.semester,
                is_active=True
            ))
            created_offerings += 1

    db.session.commit()
    return True, f"Offered {created_offerings} course(s) to {cls.full_name} for Sem {curriculum.semester}.", created_offerings


def promote_students_authorized(student_ids, target_academic_year_id, target_semester_number,
                                target_class_id=None, authorized_by_id=None, reason='Authorized semester promotion',
                                override_eligibility=False):
    """
    Explicitly promotes selected students to the target semester / academic session.
    - Respects Program.progression_rule & max_backlogs_for_promotion.
    - Preserves all previous StudentAcademicEnrollment records (marks them PROMOTED, is_current=False).
    - Never alters historical AttendanceRecord rows.
    """
    target_ay = AcademicYear.query.get(target_academic_year_id)
    if not target_ay:
        return {'ok': False, 'error': 'Invalid target academic session.'}

    target_cls = Class.query.get(target_class_id) if target_class_id else None
    promoted = []
    blocked = []

    for sid in student_ids:
        stu = Student.query.get(sid)
        if not stu:
            continue
        curr_enr = StudentAcademicEnrollment.query.filter_by(student_id=stu.id, is_current=True).first()
        if not curr_enr:
            blocked.append({'student_id': stu.id, 'name': stu.name, 'reason': 'No active enrollment found.'})
            continue
        if not override_eligibility:
            if curr_enr.enrollment_status == 'HOLD':
                blocked.append({'student_id': stu.id, 'name': stu.name, 'reason': 'Student is currently on Academic HOLD.'})
                continue

            prog = curr_enr.program or (target_cls.program if target_cls else None)
            backlogs = curr_enr.backlogs
            if prog:
                if prog.progression_rule == 'ALL_CLEAR' and len(backlogs) > 0:
                    blocked.append({'student_id': stu.id, 'name': stu.name, 'reason': f"ALL_CLEAR rule blocked promotion ({len(backlogs)} backlog(s))."})
                    continue
                if prog.progression_rule == 'CREDIT_BASED' and len(backlogs) > (prog.max_backlogs_for_promotion or 0):
                    blocked.append({'student_id': stu.id, 'name': stu.name, 'reason': f"Backlogs ({len(backlogs)}) exceed max allowed ({prog.max_backlogs_for_promotion})."})
                    continue
        else:
            prog = curr_enr.program or (target_cls.program if target_cls else None)

        if prog and int(target_semester_number) > (prog.total_semesters or 8):
            blocked.append({'student_id': stu.id, 'name': stu.name, 'reason': f"Target semester {target_semester_number} exceeds program total ({prog.total_semesters})."})
            continue

        sp_yr = (prog.semesters_per_year if prog else 2) or 2
        to_year = ((int(target_semester_number) - 1) // sp_yr) + 1
        ps = ProgramSemester.query.filter_by(
            program_id=prog.id if prog else None,
            academic_year_id=target_ay.id,
            semester_number=int(target_semester_number)
        ).first() if prog else None

        action_type = 'YEAR_ROLLOVER' if to_year > curr_enr.year_of_study else 'SEMESTER_PROMOTION'

        # Preserve old enrollment record
        curr_enr.is_current = False
        curr_enr.enrollment_status = 'PROMOTED'

        new_cls_id = target_cls.id if target_cls else curr_enr.class_id
        new_enr = StudentAcademicEnrollment(
            student_id=stu.id,
            program_id=prog.id if prog else curr_enr.program_id,
            cohort_id=curr_enr.cohort_id or stu.cohort_id,
            academic_year_id=target_ay.id,
            program_semester_id=ps.id if ps else None,
            class_id=new_cls_id,
            year_of_study=to_year,
            semester_number=int(target_semester_number),
            enrollment_status='ACTIVE',
            backlog_subjects_json=curr_enr.backlog_subjects_json,
            is_current=True,
            remarks=reason
        )
        db.session.add(new_enr)
        db.session.flush()

        if new_cls_id:
            stu.class_id = new_cls_id

        db.session.add(StudentProgressionLog(
            student_id=stu.id,
            from_enrollment_id=curr_enr.id,
            to_enrollment_id=new_enr.id,
            action=action_type,
            from_year=curr_enr.year_of_study,
            from_semester=curr_enr.semester_number,
            to_year=to_year,
            to_semester=int(target_semester_number),
            backlog_subjects_json=curr_enr.backlog_subjects_json,
            reason=reason,
            authorized_by_id=authorized_by_id
        ))
        promoted.append({'student_id': stu.id, 'name': stu.name, 'to_year': to_year, 'to_semester': int(target_semester_number)})

    db.session.commit()
    return {'ok': True, 'promoted': promoted, 'blocked': blocked}


def update_student_progression_state(student_id, action, backlogs=None, target_year=None, target_semester=None,
                                     target_class_id=None, reason='Authorized manual update', authorized_by_id=None):
    """
    Handles temporary HOLD, RELEASE_HOLD, BACKLOG_UPDATE, and authorized MANUAL_CORRECTION
    with immutable StudentProgressionLog audit trail.
    """
    enr = StudentAcademicEnrollment.query.filter_by(student_id=student_id, is_current=True).first()
    if not enr:
        return False, "No active enrollment found for student."

    from_yr, from_sem = enr.year_of_study, enr.semester_number
    if action == 'HOLD':
        enr.enrollment_status = 'HOLD'
    elif action == 'RELEASE_HOLD':
        enr.enrollment_status = 'ACTIVE'
    elif action == 'BACKLOG_UPDATE':
        clean_bl = [str(b).strip().upper() for b in (backlogs or []) if str(b).strip()]
        enr.backlog_subjects_json = json.dumps(clean_bl)
    elif action == 'MANUAL_CORRECTION':
        if target_year is not None:
            enr.year_of_study = int(target_year)
        if target_semester is not None:
            enr.semester_number = int(target_semester)
        if target_class_id:
            enr.class_id = int(target_class_id)
            enr.student.class_id = int(target_class_id)
    else:
        return False, "Unsupported progression action."

    enr.remarks = reason
    db.session.add(StudentProgressionLog(
        student_id=student_id,
        from_enrollment_id=enr.id,
        to_enrollment_id=enr.id,
        action=action,
        from_year=from_yr,
        from_semester=from_sem,
        to_year=enr.year_of_study,
        to_semester=enr.semester_number,
        backlog_subjects_json=enr.backlog_subjects_json,
        reason=reason,
        authorized_by_id=authorized_by_id
    ))
    db.session.commit()
    return True, f"Updated student progression ({action})."


def get_active_semester_for_scope(program_id, cohort_id, academic_year_id, year_of_study):
    """Returns the single active CohortSemesterActivation for the given scope, or None."""
    return CohortSemesterActivation.query.filter_by(
        program_id=program_id,
        cohort_id=cohort_id,
        academic_year_id=academic_year_id,
        year_of_study=year_of_study,
        is_active=True
    ).first()


def activate_or_transition_semester(program_id, cohort_id, academic_year_id, year_of_study,
                                    target_semester_number, actor_id=None, reason='',
                                    enforce_dates=False, current_date=None):
    """
    Atomically deactivates the currently active semester for
    (program_id, cohort_id, academic_year_id, year_of_study) and activates
    target_semester_number.
    - Enforces one-active-semester rule via DB transaction + partial unique index.
    - Does NOT automatically promote students or alter historical enrollments/attendance.
    """
    prog = Program.query.get(program_id)
    cohort = AdmissionCohort.query.get(cohort_id)
    ay = AcademicYear.query.get(academic_year_id)
    if not prog or not cohort or not ay:
        return False, "Invalid program, admission cohort, or academic session."
    if cohort.program_id != prog.id:
        return False, "Admission cohort does not belong to the selected program."

    ps = ProgramSemester.query.filter_by(
        program_id=prog.id,
        academic_year_id=ay.id,
        semester_number=int(target_semester_number)
    ).first()
    if not ps:
        return False, f"Semester {target_semester_number} is not configured for {prog.code} in session {ay.name}."
    if int(ps.year_of_study) != int(year_of_study):
        return False, f"Semester {target_semester_number} belongs to Year {ps.year_of_study}, not Year {year_of_study}."

    if enforce_dates and ps.start_date:
        ref_date = current_date or datetime.utcnow().date()
        if ref_date < ps.start_date:
            return False, f"Cannot activate {ps.semester_name} before its configured start date ({ps.start_date})."

    try:
        currently_active = CohortSemesterActivation.query.filter_by(
            program_id=prog.id,
            cohort_id=cohort.id,
            academic_year_id=ay.id,
            year_of_study=int(year_of_study),
            is_active=True
        ).all()

        from_sem = currently_active[0].semester_number if currently_active else None
        if from_sem == int(target_semester_number):
            return True, f"Semester {target_semester_number} is already active for {cohort.code} Year {year_of_study}."

        now = datetime.utcnow()
        for act in currently_active:
            act.is_active = False
            act.deactivated_at = now
        db.session.flush()  # Release partial unique index slot before activating target

        target_act = CohortSemesterActivation.query.filter_by(
            program_id=prog.id,
            cohort_id=cohort.id,
            academic_year_id=ay.id,
            year_of_study=int(year_of_study),
            semester_number=int(target_semester_number)
        ).first()

        if not target_act:
            target_act = CohortSemesterActivation(
                program_id=prog.id,
                cohort_id=cohort.id,
                academic_year_id=ay.id,
                year_of_study=int(year_of_study),
                program_semester_id=ps.id,
                semester_number=int(target_semester_number)
            )
            db.session.add(target_act)

        target_act.program_semester_id = ps.id
        target_act.is_active = True
        target_act.activated_at = now
        target_act.deactivated_at = None
        target_act.activated_by_id = actor_id
        target_act.transition_notes = reason or f"Activated Semester {target_semester_number}"

        db.session.add(CohortSemesterTransitionLog(
            program_id=prog.id,
            cohort_id=cohort.id,
            academic_year_id=ay.id,
            year_of_study=int(year_of_study),
            from_semester=from_sem,
            to_semester=int(target_semester_number),
            reason=reason or f"Transitioned from Sem {from_sem} to Sem {target_semester_number}",
            actor_id=actor_id
        ))
        db.session.commit()
        return True, f"Activated Semester {target_semester_number} for {cohort.code} (Year {year_of_study}, {ay.name})."
    except Exception as e:
        db.session.rollback()
        return False, f"Semester transition failed: {str(e)}"


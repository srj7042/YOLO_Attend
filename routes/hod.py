from flask import Blueprint, render_template, redirect, url_for, request, flash, jsonify, make_response, send_file, abort, current_app
from flask_login import login_required, current_user
import csv
import io
from datetime import datetime, date
from extensions import db
from models import (
    User, Class, Subject, Student, AttendanceRecord, ApprovalRequest,
    Department, PendingStudent, AuditLog, ClassTeacherAssignment,
    SubjectTeacherAssignment, generate_registration_and_roll_number,
    StudentDetentionStatus, TimetableEntry,
    AcademicYear, Program, Curriculum, CurriculumCourse, CurriculumVersionLog,
    PracticalBatchConfig, PracticalBatch, PracticalBatchStudent,
    PracticalBatchAllocationVersion, AllocationAuditLog,
    Institution, AdmissionCohort, ProgramSemester, CourseOffering,
    StudentAcademicEnrollment, StudentProgressionLog,
    CohortSemesterActivation, CohortSemesterTransitionLog,
    SemesterTransitionSchedule, ProgressionException, SchedulerJobRun
)
from utils.academic_hierarchy_service import (
    configure_program_structure, create_dynamic_division,
    offer_curriculum_to_division, promote_students_authorized,
    update_student_progression_state, get_active_semester_for_scope,
    activate_or_transition_semester
)
from utils.semester_progression_service import (
    schedule_semester_transition, preview_scheduled_transition,
    execute_semester_transition, resolve_progression_exception,
    run_due_semester_transitions
)
from utils.curriculum_service import (
    VALID_CATEGORIES, VALID_SUBJECT_TYPES, TEMPLATE_COLUMNS,
    validate_course_payload, record_curriculum_version, sync_curriculum_to_classes,
    generate_curriculum_template, parse_and_validate_import, export_curriculum_data
)
from utils.batch_service import (
    is_subject_practical_eligible, get_eligible_students_for_division,
    preview_batch_allocation, confirm_batch_allocation, detect_enrollment_drift,
    reconcile_enrollment_changes, transfer_student_between_batches
)
from utils.auth_utils import role_required, log_audit_event
from utils.hod_service import (
    get_hod_department, get_hod_dept_ids, is_class_in_hod_scope,
    is_subject_in_hod_scope, is_faculty_in_hod_scope, is_student_in_hod_scope,
    get_department_stats, assign_class_teacher_transaction,
    deactivate_class_teacher_transaction, assign_subject_teacher_transaction,
    deactivate_subject_teacher_transaction, search_students_scoped
)
from datetime import datetime, date, timedelta
from sqlalchemy import or_, and_, func
from flask_wtf.csrf import validate_csrf
from wtforms import ValidationError
import json

hod_bp = Blueprint('hod', __name__)

def verify_csrf():
    """Validates CSRF token for state-changing requests."""
    from flask import current_app
    if not current_app.config.get('WTF_CSRF_ENABLED', True) or current_app.config.get('TESTING', False):
        return True, None
    token = request.form.get('csrf_token') or request.headers.get('X-CSRFToken') or request.headers.get('X-CSRF-Token')
    if not token:
        return False, "CSRF token missing from request."
    try:
        validate_csrf(token)
        return True, None
    except (ValidationError, Exception) as e:
        return False, f"CSRF validation failed: {str(e)}"

# ==========================================
# 1. HOD DASHBOARD
# ==========================================
@hod_bp.route('/dashboard')
@login_required
@role_required('hod', 'admin')
def dashboard():
    dept = get_hod_department(current_user)
    if not dept:
        return render_template(
            'hod/no_department.html',
            title="Department Not Assigned",
            message="Your account is not currently assigned to any academic department. Please contact a system administrator to link your department."
        ), 200

    stats = get_department_stats(dept, current_user)
    dept_id = dept.id
    dept_name = dept.name

    classes = Class.query.filter_by(department_id=dept_id).order_by(Class.year.asc(), Class.section.asc()).all()
    class_ids = [c.id for c in classes]

    # Department faculty
    teachers = User.query.filter(
        User.role == 'teacher',
        or_(
            func.lower(User.department) == dept_name.lower(),
            func.lower(User.department) == dept.code.lower()
        )
    ).order_by(User.name.asc()).all()

    # Subjects
    subjects = Subject.query.filter(Subject.class_id.in_(class_ids or [0])).order_by(func.lower(Subject.name).asc()).all()
    subj_ids = [s.id for s in subjects]

    # Attendance statistics
    today = date.today()
    today_attendance_count = AttendanceRecord.query.filter(
        AttendanceRecord.subject_id.in_(subj_ids or [0]),
        AttendanceRecord.date == today
    ).count()

    today_present = AttendanceRecord.query.filter(
        AttendanceRecord.subject_id.in_(subj_ids or [0]),
        AttendanceRecord.date == today,
        AttendanceRecord.status == 'present'
    ).count()

    today_pct = round((today_present / today_attendance_count * 100) if today_attendance_count else 0, 1)

    # Pending approvals
    pending_approvals = ApprovalRequest.query.filter(
        ApprovalRequest.class_id.in_(class_ids or [0]),
        ApprovalRequest.status == 'pending'
    ).order_by(ApprovalRequest.created_at.desc()).limit(10).all()

    # Weekly attendance trend
    start_of_week = today - timedelta(days=today.weekday())
    weekly = []
    for i in range(7):
        d = start_of_week + timedelta(days=i)
        p = AttendanceRecord.query.filter(
            AttendanceRecord.subject_id.in_(subj_ids or [0]),
            AttendanceRecord.date == d,
            AttendanceRecord.status == 'present'
        ).count()
        a = AttendanceRecord.query.filter(
            AttendanceRecord.subject_id.in_(subj_ids or [0]),
            AttendanceRecord.date == d,
            AttendanceRecord.status == 'absent'
        ).count()
        weekly.append({'date': d.strftime('%a'), 'present': p, 'absent': a})

    return render_template(
        'hod/dashboard.html',
        dept=dept,
        dept_name=dept_name,
        stats=stats,
        today=today.strftime('%B %d, %Y'),
        today_attendance_count=today_attendance_count,
        today_pct=today_pct,
        classes=classes,
        teachers=teachers[:8],
        pending_approvals=pending_approvals,
        weekly=json.dumps(weekly)
    )

# ==========================================
# 2. CLASSES & DIVISIONS MANAGEMENT
# ==========================================
@hod_bp.route('/classes')
@login_required
@role_required('hod', 'admin')
def classes():
    dept = get_hod_department(current_user)
    if not dept:
        flash("No authorized department found for your account.", "error")
        return redirect(url_for('hod.dashboard'))

    # Filters
    year_filter = request.args.get('year', type=int)
    section_filter = request.args.get('section', '').strip()
    status_filter = request.args.get('status', '').strip() # 'active', 'archived', 'all'
    ct_filter = request.args.get('ct', '').strip() # 'assigned', 'unassigned'

    q = Class.query.filter_by(department_id=dept.id)

    if year_filter:
        q = q.filter(Class.year == year_filter)
    if section_filter and section_filter.lower() != 'all':
        q = q.filter(func.lower(Class.section) == section_filter.lower())
    if status_filter == 'active':
        q = q.filter(Class.is_active == True)
    elif status_filter == 'archived':
        q = q.filter(Class.is_active == False)

    classes_list = q.order_by(Class.year.asc(), Class.section.asc()).all()

    # Post-filter for class teacher status if requested
    if ct_filter == 'assigned':
        classes_list = [c for c in classes_list if c.current_class_teacher is not None]
    elif ct_filter == 'unassigned':
        classes_list = [c for c in classes_list if c.current_class_teacher is None]

    # Distinct years and divisions for dropdowns
    all_dept_classes = Class.query.filter_by(department_id=dept.id).all()
    available_years = sorted(list({c.year for c in all_dept_classes if c.year is not None}))
    available_sections = sorted(list({c.section for c in all_dept_classes if c.section}), key=str.lower)

    # Available eligible teachers for modal assignment
    eligible_teachers = User.query.filter(
        User.role == 'teacher',
        User.is_active_account == True,
        or_(
            func.lower(User.department) == dept.name.lower(),
            func.lower(User.department) == dept.code.lower()
        )
    ).order_by(User.name.asc()).all()

    return render_template(
        'hod/classes.html',
        dept=dept,
        classes=classes_list,
        total_classes_count=len(classes_list),
        available_years=available_years,
        available_sections=available_sections,
        eligible_teachers=eligible_teachers,
        selected_year=year_filter,
        selected_section=section_filter,
        selected_status=status_filter,
        selected_ct=ct_filter
    )

@hod_bp.route('/classes/create', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def create_class():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.classes'))

    dept = get_hod_department(current_user)
    if not dept:
        flash("Unauthorized: No department linked to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    name = request.form.get('name', '').strip()
    section = request.form.get('section', '').strip().upper()
    year_val = request.form.get('year', type=int)

    if not name:
        flash("Class name is required.", "error")
        return redirect(url_for('hod.classes'))

    if not section:
        flash("Division / Section is required (e.g. 'A', 'B', '1').", "error")
        return redirect(url_for('hod.classes'))

    if not year_val or year_val < 1:
        flash("Valid Academic Year (1 to 4) is required.", "error")
        return redirect(url_for('hod.classes'))

    # Duplicate check within department
    existing = Class.query.filter_by(
        department_id=dept.id,
        year=year_val,
        section=section
    ).first()

    if existing:
        flash(f"Duplicate Error: Division '{section}' for Year {year_val} already exists in {dept.name} ({existing.name}).", "error")
        return redirect(url_for('hod.classes'))

    try:
        new_class = Class(
            name=name,
            section=section,
            year=year_val,
            department_id=dept.id,
            is_active=True
        )
        db.session.add(new_class)
        db.session.flush()

        log_audit_event(
            action='create_class',
            description=f"Created new class '{new_class.full_name}' for Year {year_val} in {dept.name}."
        )
        db.session.commit()
        flash(f"Class '{new_class.full_name}' created successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to create class: {str(e)}", "error")

    return redirect(url_for('hod.classes'))

@hod_bp.route('/classes/edit/<int:class_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def edit_class(class_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.classes'))

    cls = Class.query.get_or_404(class_id)
    if not is_class_in_hod_scope(cls, current_user):
        flash("Unauthorized: Class does not belong to your department.", "error")
        return redirect(url_for('hod.classes'))

    name = request.form.get('name', '').strip()
    section = request.form.get('section', '').strip().upper()
    year_val = request.form.get('year', type=int)

    if not name or not section or not year_val:
        flash("Name, division, and year are required.", "error")
        return redirect(url_for('hod.classes'))

    # Duplicate check excluding current
    duplicate = Class.query.filter(
        Class.department_id == cls.department_id,
        Class.year == year_val,
        Class.section == section,
        Class.id != cls.id
    ).first()

    if duplicate:
        flash(f"Conflict: Another class already exists with Division '{section}' for Year {year_val}.", "error")
        return redirect(url_for('hod.classes'))

    try:
        old_name = cls.full_name
        cls.name = name
        cls.section = section
        cls.year = year_val
        log_audit_event(
            action='edit_class',
            description=f"Updated class details from '{old_name}' to '{cls.full_name}'."
        )
        db.session.commit()
        flash(f"Class updated to '{cls.full_name}'.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Update failed: {str(e)}", "error")

    return redirect(url_for('hod.classes'))

@hod_bp.route('/classes/archive/<int:class_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def archive_class(class_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.classes'))

    cls = Class.query.get_or_404(class_id)
    if not is_class_in_hod_scope(cls, current_user):
        flash("Unauthorized: Class does not belong to your department.", "error")
        return redirect(url_for('hod.classes'))

    try:
        cls.is_active = not getattr(cls, 'is_active', True)
        action_word = "activated" if cls.is_active else "archived / deactivated"
        log_audit_event(
            action='toggle_class_status',
            description=f"Class '{cls.full_name}' was {action_word}."
        )
        db.session.commit()
        flash(f"Class '{cls.full_name}' is now {action_word}.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Action failed: {str(e)}", "error")

    return redirect(url_for('hod.classes'))

@hod_bp.route('/classes/delete/<int:class_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def delete_class(class_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.classes'))

    cls = Class.query.get_or_404(class_id)
    if not is_class_in_hod_scope(cls, current_user):
        flash("Unauthorized: Class does not belong to your department.", "error")
        return redirect(url_for('hod.classes'))

    # Safe check: prevent orphaning students or attendance records
    student_count = Student.query.filter_by(class_id=cls.id).count()
    if student_count > 0:
        flash(f"Cannot delete class '{cls.full_name}': It contains {student_count} enrolled students. Use Archive/Deactivate instead to preserve historical records.", "error")
        return redirect(url_for('hod.classes'))

    # Check attendance records in class subjects
    subj_ids = [s.id for s in cls.subjects]
    if subj_ids:
        att_count = AttendanceRecord.query.filter(AttendanceRecord.subject_id.in_(subj_ids)).count()
        if att_count > 0:
            flash(f"Cannot delete class '{cls.full_name}': It has {att_count} historical attendance records. Use Archive instead.", "error")
            return redirect(url_for('hod.classes'))

    try:
        class_name = cls.full_name
        db.session.delete(cls)
        log_audit_event(
            action='delete_class',
            description=f"Deleted empty class '{class_name}'."
        )
        db.session.commit()
        flash(f"Class '{class_name}' deleted safely.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Cannot delete class: {str(e)}", "error")

    return redirect(url_for('hod.classes'))

@hod_bp.route('/classes/<int:class_id>')
@login_required
@role_required('hod', 'admin')
def class_detail(class_id):
    cls = Class.query.get_or_404(class_id)
    if not is_class_in_hod_scope(cls, current_user):
        flash("Unauthorized: Class does not belong to your authorized department.", "error")
        return redirect(url_for('hod.classes'))

    dept = cls.department
    page = request.args.get('page', 1, type=int)
    search_query = request.args.get('q', '').strip()
    status_filter = request.args.get('status', '').strip()

    # Roster query
    sq = Student.query.filter_by(class_id=cls.id)
    if search_query:
        term = f"%{search_query.lower()}%"
        sq = sq.filter(
            or_(
                func.lower(Student.name).like(term),
                func.lower(Student.roll_number).like(term),
                func.lower(Student.student_id).like(term),
                func.lower(Student.email).like(term)
            )
        )
    if status_filter == 'Trained':
        sq = sq.filter(or_(Student.training_status == 'Trained', Student.face_encoding.isnot(None)))
    elif status_filter == 'Training':
        sq = sq.filter(Student.training_status == 'Training')
    elif status_filter == 'Not Trained':
        sq = sq.filter(or_(Student.training_status == 'Not Trained', Student.training_status.is_(None)))

    sq = sq.order_by(func.lower(Student.name).asc(), Student.roll_number.asc())
    students_paginated = sq.paginate(page=page, per_page=25, error_out=False)

    # Class teacher
    current_ct = cls.current_class_teacher
    ct_assignment = cls.current_class_teacher_assignment

    # Subjects for this class
    subjects = Subject.query.filter_by(class_id=cls.id).all()

    # Eligible teachers for quick assignment
    eligible_teachers = User.query.filter(
        User.role == 'teacher',
        User.is_active_account == True,
        or_(
            func.lower(User.department) == dept.name.lower(),
            func.lower(User.department) == dept.code.lower()
        )
    ).order_by(User.name.asc()).all()

    # Attendance summary for this class
    subj_ids = [s.id for s in subjects]
    total_class_attendance = AttendanceRecord.query.filter(AttendanceRecord.subject_id.in_(subj_ids or [0])).count()
    present_class_attendance = AttendanceRecord.query.filter(
        AttendanceRecord.subject_id.in_(subj_ids or [0]),
        AttendanceRecord.status == 'present'
    ).count()
    att_pct = round((present_class_attendance / total_class_attendance * 100), 1) if total_class_attendance else 0.0

    return render_template(
        'hod/class_detail.html',
        cls=cls,
        dept=dept,
        students=students_paginated.items,
        pagination=students_paginated,
        total_students=students_paginated.total,
        current_ct=current_ct,
        ct_assignment=ct_assignment,
        subjects=subjects,
        eligible_teachers=eligible_teachers,
        search_query=search_query,
        status_filter=status_filter,
        att_pct=att_pct,
        total_class_attendance=total_class_attendance
    )

# ==========================================
# 3. FACULTY DIRECTORY & PROFILE
# ==========================================
@hod_bp.route('/faculty')
@login_required
@role_required('hod', 'admin')
def faculty():
    dept = get_hod_department(current_user)
    if not dept:
        flash("No department linked to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    search_query = request.args.get('q', '').strip()
    status_filter = request.args.get('status', '').strip() # 'active', 'inactive'
    resp_filter = request.args.get('role_type', '').strip() # 'class_teacher', 'subject_teacher', 'unassigned'
    sort_by = request.args.get('sort', 'name_asc')
    page = request.args.get('page', 1, type=int)

    q = User.query.filter(
        User.role.in_(['teacher', 'hod']),
        or_(
            func.lower(User.department) == dept.name.lower(),
            func.lower(User.department) == dept.code.lower()
        )
    )

    if search_query:
        term = f"%{search_query.lower()}%"
        q = q.filter(
            or_(
                func.lower(User.name).like(term),
                func.lower(User.employee_id).like(term),
                func.lower(User.email).like(term),
                func.lower(User.designation).like(term)
            )
        )

    if status_filter == 'active':
        q = q.filter(User.is_active_account == True)
    elif status_filter == 'inactive':
        q = q.filter(User.is_active_account == False)

    if sort_by == 'name_desc':
        q = q.order_by(User.name.desc())
    elif sort_by == 'id_asc':
        q = q.order_by(User.employee_id.asc())
    else:
        q = q.order_by(User.name.asc())

    all_faculty = q.all()

    # Filter by responsibility in memory based on actual persisted assignments
    if resp_filter:
        filtered = []
        for fac in all_faculty:
            summary = fac.workload_summary
            if resp_filter == 'class_teacher' and summary['is_class_teacher']:
                filtered.append(fac)
            elif resp_filter == 'subject_teacher' and summary['active_subjects_count'] > 0:
                filtered.append(fac)
            elif resp_filter == 'unassigned' and not summary['is_class_teacher'] and summary['active_subjects_count'] == 0:
                filtered.append(fac)
        all_faculty = filtered

    # Manual pagination over derived collection
    per_page = 15
    total = len(all_faculty)
    start = (page - 1) * per_page
    end = start + per_page
    paginated_faculty = all_faculty[start:end]

    class FakePagination:
        def __init__(self, items, page, per_page, total):
            self.items = items
            self.page = page
            self.per_page = per_page
            self.total = total
            self.pages = (total + per_page - 1) // per_page if per_page else 1
            self.has_prev = page > 1
            self.has_next = page < self.pages
            self.prev_num = page - 1
            self.next_num = page + 1

    pagination = FakePagination(paginated_faculty, page, per_page, total)

    return render_template(
        'hod/faculty.html',
        dept=dept,
        faculty_list=paginated_faculty,
        pagination=pagination,
        search_query=search_query,
        status_filter=status_filter,
        resp_filter=resp_filter,
        sort_by=sort_by,
        total_count=total
    )

@hod_bp.route('/faculty/<int:faculty_id>')
@login_required
@role_required('hod', 'admin')
def faculty_profile(faculty_id):
    fac = User.query.get_or_404(faculty_id)
    if not is_faculty_in_hod_scope(fac, current_user):
        flash("Unauthorized: This faculty profile does not belong to your department.", "error")
        return redirect(url_for('hod.faculty'))

    summary = fac.workload_summary

    # Active class teacher assignments
    cta_list = ClassTeacherAssignment.query.filter_by(teacher_id=fac.id, is_active=True).all()

    # Active subject assignments
    sta_list = SubjectTeacherAssignment.query.filter_by(teacher_id=fac.id, is_active=True).all()

    # Legacy subjects
    legacy_subjs = Subject.query.filter_by(teacher_id=fac.id).all()

    # Recent attendance sessions taken by this faculty
    recent_sessions = AttendanceRecord.query.filter_by(marked_by=fac.id).order_by(AttendanceRecord.date.desc(), AttendanceRecord.id.desc()).limit(15).all()

    return render_template(
        'hod/faculty_profile.html',
        faculty=fac,
        summary=summary,
        cta_list=cta_list,
        sta_list=sta_list,
        legacy_subjs=legacy_subjs,
        recent_sessions=recent_sessions
    )

# ==========================================
# 4. ASSIGNMENT MANAGEMENT WORKSPACE
# ==========================================
@hod_bp.route('/assignments')
@login_required
@role_required('hod', 'admin')
def assignments():
    dept = get_hod_department(current_user)
    if not dept:
        flash("No department assigned to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    active_tab = request.args.get('tab', 'class-teacher')
    selected_year = request.args.get('year', type=int)

    # Department classes
    classes_query = Class.query.filter_by(department_id=dept.id, is_active=True)
    if selected_year:
        classes_query = classes_query.filter_by(year=selected_year)
    classes = classes_query.order_by(func.lower(Class.name).asc(), Class.year.asc(), func.lower(Class.section).asc()).all()
    class_ids = [c.id for c in classes]

    # Eligible active teachers
    eligible_faculty = User.query.filter(
        User.role == 'teacher',
        User.is_active_account == True,
        or_(
            func.lower(User.department) == dept.name.lower(),
            func.lower(User.department) == dept.code.lower()
        )
    ).order_by(User.name.asc()).all()

    # Active class teacher assignments
    class_assignments = ClassTeacherAssignment.query.filter(
        ClassTeacherAssignment.class_id.in_(class_ids or [0]),
        ClassTeacherAssignment.is_active == True
    ).all()

    # Active subject teacher assignments
    subjects = Subject.query.filter(Subject.class_id.in_(class_ids or [0])).order_by(func.lower(Subject.name).asc()).all()
    subj_ids = [s.id for s in subjects]
    subject_assignments = SubjectTeacherAssignment.query.filter(
        SubjectTeacherAssignment.subject_id.in_(subj_ids or [0]),
        SubjectTeacherAssignment.is_active == True
    ).all()

    # Distinct years for filter
    all_classes = Class.query.filter_by(department_id=dept.id).all()
    years = sorted(list({c.year for c in all_classes if c.year is not None}))

    return render_template(
        'hod/assignments.html',
        dept=dept,
        active_tab=active_tab,
        selected_year=selected_year,
        years=years,
        classes=classes,
        eligible_faculty=eligible_faculty,
        class_assignments=class_assignments,
        subject_assignments=subject_assignments,
        subjects=subjects
    )

@hod_bp.route('/assign-class-teacher', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def assign_class_teacher():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.assignments', tab='class-teacher'))

    class_id = request.form.get('class_id', type=int)
    teacher_id = request.form.get('teacher_id', type=int)
    academic_year = request.form.get('academic_year', '').strip()

    if not class_id or not teacher_id:
        flash("Both class and faculty member must be selected.", "error")
        return redirect(url_for('hod.assignments', tab='class-teacher'))

    success, msg = assign_class_teacher_transaction(
        class_id=class_id,
        teacher_id=teacher_id,
        user=current_user,
        academic_year=academic_year
    )

    if success:
        flash(msg, 'success')
    else:
        flash(msg, 'error')

    return redirect(url_for('hod.assignments', tab='class-teacher'))

@hod_bp.route('/deactivate-class-teacher/<int:assignment_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def deactivate_class_teacher(assignment_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.assignments', tab='class-teacher'))

    success, msg = deactivate_class_teacher_transaction(assignment_id, current_user)
    if success:
        flash(msg, 'success')
    else:
        flash(msg, 'error')

    return redirect(url_for('hod.assignments', tab='class-teacher'))

@hod_bp.route('/assign-subject-teacher', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def assign_subject_teacher():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.assignments', tab='subject-teacher'))

    subject_id = request.form.get('subject_id', type=int)
    teacher_id = request.form.get('teacher_id', type=int)
    academic_year = request.form.get('academic_year', '').strip()

    if not subject_id or not teacher_id:
        flash("Both subject and faculty member must be selected.", "error")
        return redirect(url_for('hod.assignments', tab='subject-teacher'))

    success, msg = assign_subject_teacher_transaction(
        subject_id=subject_id,
        teacher_id=teacher_id,
        user=current_user,
        academic_year=academic_year
    )

    if success:
        flash(msg, 'success')
    else:
        flash(msg, 'error')

    return redirect(url_for('hod.assignments', tab='subject-teacher'))

@hod_bp.route('/deactivate-subject-teacher/<int:assignment_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def deactivate_subject_teacher(assignment_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.assignments', tab='subject-teacher'))

    success, msg = deactivate_subject_teacher_transaction(assignment_id, current_user)
    if success:
        flash(msg, 'success')
    else:
        flash(msg, 'error')

    return redirect(url_for('hod.assignments', tab='subject-teacher'))

# ==========================================
# 5. SUBJECT MANAGEMENT
# ==========================================
@hod_bp.route('/subjects')
@login_required
@role_required('hod', 'admin')
def subjects():
    dept = get_hod_department(current_user)
    if not dept:
        flash("No department assigned to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    selected_year = request.args.get('year', type=int)
    selected_class_id = request.args.get('class_id', type=int)
    selected_type = request.args.get('subject_type', '').strip()
    selected_teacher_id = request.args.get('teacher_id', '').strip()
    search_q = request.args.get('q', '').strip()

    classes = Class.query.filter_by(department_id=dept.id, is_active=True).order_by(Class.year.asc(), func.lower(Class.name).asc(), func.lower(Class.section).asc()).all()
    class_ids = [c.id for c in classes]
    available_years = sorted(list({c.year for c in classes if c.year is not None}))

    # Classes visible in the class selector blocks (filtered by selected_year if chosen)
    visible_classes = [c for c in classes if c.year == selected_year] if selected_year else classes

    q = Subject.query.filter(Subject.class_id.in_(class_ids or [0]))
    if selected_class_id:
        q = q.filter(Subject.class_id == selected_class_id)
    elif selected_year:
        year_class_ids = [c.id for c in visible_classes]
        q = q.filter(Subject.class_id.in_(year_class_ids or [0]))

    if selected_type:
        q = q.filter(func.lower(Subject.subject_type) == selected_type.lower())

    if selected_teacher_id == 'unassigned':
        q = q.filter(
            Subject.teacher_id.is_(None),
            ~Subject.teacher_assignments.any(SubjectTeacherAssignment.is_active == True)
        )
    elif selected_teacher_id.isdigit():
        tid = int(selected_teacher_id)
        q = q.filter(
            or_(
                Subject.teacher_id == tid,
                Subject.teacher_assignments.any(
                    (SubjectTeacherAssignment.teacher_id == tid) & (SubjectTeacherAssignment.is_active == True)
                )
            )
        )

    if search_q:
        like_pat = f"%{search_q}%"
        q = q.filter(
            or_(
                Subject.name.ilike(like_pat),
                Subject.code.ilike(like_pat)
            )
        )

    subjects_list = q.order_by(func.lower(Subject.name).asc()).all()

    active_filter_count = sum([
        bool(selected_year),
        bool(selected_class_id),
        bool(selected_type),
        bool(selected_teacher_id),
        bool(search_q),
    ])

    # Counts per year for year blocks
    all_dept_subjects = Subject.query.filter(Subject.class_id.in_(class_ids or [0])).all()
    year_stats = {}
    for yr in available_years:
        yr_cids = {c.id for c in classes if c.year == yr}
        year_stats[yr] = {
            'classes': len(yr_cids),
            'subjects': sum(1 for s in all_dept_subjects if s.class_id in yr_cids)
        }
    class_subject_counts = {c.id: sum(1 for s in all_dept_subjects if s.class_id == c.id) for c in classes}

    # Eligible teachers for quick assignment
    eligible_teachers = User.query.filter(
        User.role == 'teacher',
        User.is_active_account == True,
        or_(
            func.lower(User.department) == dept.name.lower(),
            func.lower(User.department) == dept.code.lower()
        )
    ).order_by(func.lower(User.name).asc()).all()

    return render_template(
        'hod/subjects.html',
        dept=dept,
        subjects=subjects_list,
        total_dept_subjects=len(all_dept_subjects),
        classes=classes,
        visible_classes=visible_classes,
        available_years=available_years,
        year_stats=year_stats,
        class_subject_counts=class_subject_counts,
        selected_year=selected_year,
        selected_class_id=selected_class_id,
        selected_type=selected_type,
        selected_teacher_id=selected_teacher_id,
        search_q=search_q,
        active_filter_count=active_filter_count,
        eligible_teachers=eligible_teachers
    )

@hod_bp.route('/subjects/create', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def create_subject():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.subjects'))

    name = request.form.get('name', '').strip()
    code = request.form.get('code', '').strip().upper()
    class_ids = request.form.getlist('class_ids', type=int)
    single_class_id = request.form.get('class_id', type=int)
    if single_class_id and single_class_id not in class_ids:
        class_ids.append(single_class_id)
    teacher_id = request.form.get('teacher_id', type=int)
    credits_val = request.form.get('credits', 4, type=int)
    subject_type = request.form.get('subject_type', 'Theory').strip().title()
    if subject_type not in ('Theory', 'Practical', 'Elective'):
        subject_type = 'Theory'

    if not name or not class_ids:
        flash("Subject name and at least one target class/division are required.", "error")
        return redirect(url_for('hod.subjects'))

    target_classes = []
    for cid in class_ids:
        cls = Class.query.get(cid)
        if not cls or not is_class_in_hod_scope(cls, current_user):
            flash("Unauthorized: One or more selected classes do not belong to your department.", "error")
            return redirect(url_for('hod.subjects'))
        target_classes.append(cls)

    teacher = None
    if teacher_id:
        t_obj = User.query.get(teacher_id)
        if t_obj and is_faculty_in_hod_scope(t_obj, current_user):
            teacher = t_obj

    try:
        created_names = []
        for cls in target_classes:
            new_subj = Subject(
                name=name,
                code=code,
                class_id=cls.id,
                credits=credits_val,
                subject_type=subject_type,
                teacher_id=teacher.id if teacher else None
            )
            db.session.add(new_subj)
            db.session.flush()

            if teacher:
                sta = SubjectTeacherAssignment(
                    subject_id=new_subj.id,
                    teacher_id=teacher.id,
                    class_id=cls.id,
                    academic_year=str(cls.year) if cls.year else '1',
                    is_active=True,
                    assigned_at=datetime.utcnow(),
                    assigned_by_id=current_user.id
                )
                db.session.add(sta)
            created_names.append(cls.full_name)

        log_audit_event(
            action='create_subject',
            description=f"Created {subject_type} subject '{name}' ({code or 'N/A'}) for {len(target_classes)} class(es): {', '.join(created_names)}."
        )
        db.session.commit()
        if len(target_classes) == 1:
            flash(f"{subject_type} subject '{name}' created successfully for {created_names[0]}.", "success")
        else:
            flash(f"{subject_type} subject '{name}' created for {len(target_classes)} classes ({', '.join(created_names)}).", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to create subject: {str(e)}", "error")

    return redirect(url_for('hod.subjects', year=request.form.get('redirect_year', ''), class_id=request.form.get('redirect_class_id', '')))

@hod_bp.route('/subjects/edit/<int:subject_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def edit_subject(subject_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.subjects'))

    subj = Subject.query.get_or_404(subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        flash("Unauthorized: Subject does not belong to your department.", "error")
        return redirect(url_for('hod.subjects'))

    name = request.form.get('name', '').strip()
    code = request.form.get('code', '').strip().upper()
    credits_val = request.form.get('credits', subj.credits or 4, type=int)
    subject_type = request.form.get('subject_type', subj.subject_type or 'Theory').strip().title()
    if subject_type not in ('Theory', 'Practical', 'Elective'):
        subject_type = 'Theory'
    target_class_id = request.form.get('class_id', type=int) or subj.class_id

    if not name:
        flash("Subject name is required.", "error")
        return redirect(url_for('hod.subjects', year=request.form.get('redirect_year', ''), class_id=request.form.get('redirect_class_id', '')))

    cls = Class.query.get(target_class_id)
    if not cls or not is_class_in_hod_scope(cls, current_user):
        flash("Unauthorized: Selected class does not belong to your department.", "error")
        return redirect(url_for('hod.subjects'))

    try:
        subj.name = name
        subj.code = code
        subj.credits = credits_val
        subj.subject_type = subject_type
        subj.class_id = cls.id
        log_audit_event(
            action='edit_subject',
            description=f"Updated {subject_type} subject '{name}' ({code or 'N/A'}) in class '{cls.full_name}'."
        )
        db.session.commit()
        flash(f"Subject '{name}' updated successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to update subject: {str(e)}", "error")

    return redirect(url_for('hod.subjects', year=request.form.get('redirect_year', ''), class_id=request.form.get('redirect_class_id', '')))

@hod_bp.route('/subjects/delete/<int:subject_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def delete_subject(subject_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.subjects'))

    subj = Subject.query.get_or_404(subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        flash("Unauthorized: Subject does not belong to your department.", "error")
        return redirect(url_for('hod.subjects'))

    subj_name = subj.name
    subj_code = subj.code or 'N/A'
    cls_name = subj.class_ref.full_name if subj.class_ref else 'N/A'

    try:
        ApprovalRequest.query.filter_by(subject_id=subj.id).delete(synchronize_session=False)
        TimetableEntry.query.filter_by(subject_id=subj.id).delete(synchronize_session=False)
        StudentDetentionStatus.query.filter_by(subject_id=subj.id).delete(synchronize_session=False)
        SubjectTeacherAssignment.query.filter_by(subject_id=subj.id).delete(synchronize_session=False)
        AttendanceRecord.query.filter_by(subject_id=subj.id).delete(synchronize_session=False)

        db.session.delete(subj)
        log_audit_event(
            action='delete_subject',
            description=f"Deleted subject '{subj_name}' ({subj_code}) from class '{cls_name}'."
        )
        db.session.commit()
        flash(f"Subject '{subj_name}' deleted successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to delete subject: {str(e)}", "error")

    return redirect(url_for('hod.subjects', year=request.args.get('year', ''), class_id=request.args.get('class_id', '')))

# ==========================================
# 6. STUDENTS DIRECTORY & GLOBAL SEARCH
# ==========================================
@hod_bp.route('/students')
@login_required
@role_required('hod', 'admin')
def students():
    dept = get_hod_department(current_user)
    if not dept:
        flash("No department assigned to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    page = request.args.get('page', 1, type=int)
    search_query = request.args.get('q', '').strip()
    branch_filter = request.args.get('branch', '').strip()
    year_filter = request.args.get('year', type=int)
    class_id_filter = request.args.get('class_id', type=int)
    training_status = request.args.get('status', '').strip()

    pagination, total_count = search_students_scoped(
        dept_id=None,
        query_str=search_query,
        academic_year=year_filter,
        class_id=class_id_filter,
        branch=branch_filter,
        training_status=training_status,
        page=page,
        per_page=20
    )

    departments = Department.query.order_by(func.lower(Department.name).asc()).all()

    # Compute per-branch student counts across all departments
    branch_counts = {}
    for d in departments:
        aliases = [d.code.lower(), d.name.lower()]
        if d.code.lower() in ('coe', 'cse', 'comp'):
            aliases.extend(['coe', 'cse', 'comp', 'computer', 'computer engineering', 'computer science'])
        cnt = Student.query.join(Class, Student.class_id == Class.id).filter(
            or_(
                Student.department_id == d.id,
                Class.department_id == d.id,
                func.lower(Student.branch).in_(aliases)
            )
        ).count()
        branch_counts[d.code] = cnt
    all_students_total = Student.query.count()

    # Filter dropdown options for classes (scoped to selected branch if any, else all)
    classes_q = Class.query
    if branch_filter:
        sel_dept = Department.query.filter(
            or_(
                func.lower(Department.code) == branch_filter.lower(),
                func.lower(Department.name) == branch_filter.lower()
            )
        ).first()
        if sel_dept:
            classes_q = classes_q.filter_by(department_id=sel_dept.id)
    classes = classes_q.order_by(func.lower(Class.name).asc(), Class.year.asc(), func.lower(Class.section).asc()).all()
    available_years = sorted(list({c.year for c in Class.query.all() if c.year is not None}))

    return render_template(
        'hod/students.html',
        dept=dept,
        departments=departments,
        branch_counts=branch_counts,
        all_students_total=all_students_total,
        students=pagination.items if pagination else [],
        pagination=pagination,
        total_count=total_count,
        classes=classes,
        available_years=available_years,
        search_query=search_query,
        selected_branch=branch_filter,
        selected_year=year_filter,
        selected_class_id=class_id_filter,
        selected_status=training_status
    )

@hod_bp.route('/students/search')
@login_required
@role_required('hod', 'admin')
def student_search():
    """Explicit endpoint for global student search within HOD's department scope."""
    return redirect(url_for('hod.students', **request.args))

# ==========================================
# 7. STUDENT VERIFICATION WORKFLOW
# ==========================================
@hod_bp.route('/student-verification')
@login_required
@role_required('hod', 'admin')
def student_verification():
    dept = get_hod_department(current_user)
    if not dept:
        flash("No department assigned to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    status_filter = request.args.get('status', 'pending')
    classes = Class.query.filter_by(department_id=dept.id).all()
    class_ids = [c.id for c in classes]

    q = PendingStudent.query.filter(
        or_(
            PendingStudent.class_id.in_(class_ids or [0]),
            func.lower(PendingStudent.branch) == dept.code.lower(),
            func.lower(PendingStudent.branch) == dept.name.lower()
        )
    )

    if status_filter:
        q = q.filter(PendingStudent.status == status_filter)

    pending_list = q.order_by(func.lower(PendingStudent.name).asc()).all()

    return render_template(
        'hod/student_verification.html',
        dept=dept,
        pending_students=pending_list,
        classes=classes,
        status_filter=status_filter,
        total_count=len(pending_list)
    )

@hod_bp.route('/student-verification/verify/<int:pending_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def verify_student(pending_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.student_verification'))

    pending = PendingStudent.query.get_or_404(pending_id)
    if pending.status != 'pending':
        flash('This student application has already been processed.', 'warning')
        return redirect(url_for('hod.student_verification'))

    dept = get_hod_department(current_user)
    target_class_id = request.form.get('class_id', type=int) or pending.class_id

    # Validate class scope
    target_class = Class.query.get(target_class_id) if target_class_id else None
    if not target_class or not is_class_in_hod_scope(target_class, current_user):
        flash("Invalid or unauthorized class selection for student verification.", "error")
        return redirect(url_for('hod.student_verification'))

    # Duplicate pre-checks
    email_clean = (pending.email or '').strip().lower()
    phone_raw = (pending.phone or '').strip()
    phone_clean = phone_raw if phone_raw else None

    if email_clean and Student.query.filter_by(email=email_clean).first():
        flash(f'Cannot verify student "{pending.name}": Email "{email_clean}" is already assigned to an existing active student.', 'error')
        return redirect(url_for('hod.student_verification'))

    if phone_clean and Student.query.filter_by(phone=phone_clean).first():
        flash(f'Cannot verify student "{pending.name}": Phone number "{phone_clean}" is already assigned to an existing active student.', 'error')
        return redirect(url_for('hod.student_verification'))

    # Generate Registration & Roll Number
    reg_number, roll_number = generate_registration_and_roll_number(pending.branch, target_class.id)

    if User.query.filter_by(username=reg_number).first():
        flash(f'Cannot verify student "{pending.name}": Generated Reg No "{reg_number}" conflicts with an existing account.', 'error')
        return redirect(url_for('hod.student_verification'))

    try:
        # Create active Student record
        student = Student(
            student_id=reg_number,
            registration_number=reg_number,
            roll_number=roll_number,
            name=pending.name,
            branch=pending.branch,
            class_id=target_class.id,
            department_id=target_class.department_id,
            email=email_clean,
            phone=phone_clean,
            address=pending.address
        )
        db.session.add(student)
        db.session.flush()

        # Create user account for student login
        student_user = User(
            username=reg_number,
            name=pending.name,
            email=email_clean,
            role='student',
            student_id=student.id,
            is_active_account=True
        )
        student_user.set_password('password123')
        db.session.add(student_user)

        # Update pending record
        pending.status = 'verified'
        pending.verified_at = datetime.utcnow()
        pending.verified_by_id = current_user.id
        pending.generated_reg_number = reg_number
        pending.generated_roll_number = roll_number

        log_audit_event(
            action='verify_student',
            description=f"HOD verified student '{pending.name}' into class '{target_class.full_name}' with Reg No {reg_number}."
        )
        db.session.commit()
        flash(f"✅ Verified student {pending.name}! Reg No: {reg_number} | Roll No: {roll_number} | Class: {target_class.full_name}", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Verification failed: {str(e)}", "error")

    return redirect(url_for('hod.student_verification'))

@hod_bp.route('/student-verification/reject/<int:pending_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def reject_student(pending_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.student_verification'))

    pending = PendingStudent.query.get_or_404(pending_id)
    reason = request.form.get('reason', 'Application details did not meet requirements').strip()

    try:
        pending.status = 'rejected'
        pending.rejection_reason = reason
        pending.verified_at = datetime.utcnow()
        pending.verified_by_id = current_user.id

        log_audit_event(
            action='reject_student',
            description=f"HOD rejected student '{pending.name}'. Reason: {reason}"
        )
        db.session.commit()
        flash(f"Application for '{pending.name}' rejected.", "info")
    except Exception as e:
        db.session.rollback()
        flash(f"Action failed: {str(e)}", "error")

    return redirect(url_for('hod.student_verification'))

# ==========================================
# 8. CLASS & TEACHER ACCESS APPROVALS
# ==========================================
@hod_bp.route('/approvals')
@login_required
@role_required('hod', 'admin')
def approvals():
    dept = get_hod_department(current_user)
    if not dept:
        flash("No department assigned to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    classes = Class.query.filter_by(department_id=dept.id).all()
    class_ids = [c.id for c in classes]

    status_filter = request.args.get('status', 'pending')

    q = ApprovalRequest.query.filter(ApprovalRequest.class_id.in_(class_ids or [0]))
    if status_filter:
        q = q.filter(ApprovalRequest.status == status_filter)

    requests_list = q.order_by(ApprovalRequest.created_at.desc()).all()

    return render_template(
        'hod/approvals.html',
        dept=dept,
        requests=requests_list,
        status_filter=status_filter,
        total_count=len(requests_list)
    )

@hod_bp.route('/approve-teacher/<int:req_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def approve_teacher(req_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.approvals'))

    req = ApprovalRequest.query.get_or_404(req_id)
    if not is_class_in_hod_scope(req.class_ref, current_user):
        flash("Unauthorized: This approval request belongs to another department.", "error")
        return redirect(url_for('hod.approvals'))

    try:
        req.status = 'approved'
        req.reviewed_by = current_user.id
        req.reviewed_at = datetime.utcnow()

        # Synchronize legacy subject.teacher_id
        if req.subject:
            req.subject.teacher_id = req.teacher_id

        # Also create SubjectTeacherAssignment record
        if req.subject and req.class_ref:
            existing = SubjectTeacherAssignment.query.filter_by(
                subject_id=req.subject_id,
                teacher_id=req.teacher_id,
                class_id=req.class_id,
                is_active=True
            ).first()
            if not existing:
                sta = SubjectTeacherAssignment(
                    subject_id=req.subject_id,
                    teacher_id=req.teacher_id,
                    class_id=req.class_id,
                    academic_year=str(req.class_ref.year) if req.class_ref.year else '1',
                    is_active=True,
                    assigned_at=datetime.utcnow(),
                    assigned_by_id=current_user.id
                )
                db.session.add(sta)

        log_audit_event(
            action='approve_teacher_request',
            description=f"Approved access request for {req.teacher.name} on {req.subject.name} ({req.class_ref.full_name})."
        )
        db.session.commit()
        flash(f"Approved access request for {req.teacher.name}.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Approval failed: {str(e)}", "error")

    return redirect(url_for('hod.approvals'))

@hod_bp.route('/reject-teacher/<int:req_id>', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def reject_teacher(req_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.approvals'))

    req = ApprovalRequest.query.get_or_404(req_id)
    if not is_class_in_hod_scope(req.class_ref, current_user):
        flash("Unauthorized: This request belongs to another department.", "error")
        return redirect(url_for('hod.approvals'))

    try:
        req.status = 'rejected'
        req.reviewed_by = current_user.id
        req.reviewed_at = datetime.utcnow()

        log_audit_event(
            action='reject_teacher_request',
            description=f"Rejected access request for {req.teacher.name} on {req.subject.name}."
        )
        db.session.commit()
        flash(f"Request for {req.teacher.name} rejected.", "info")
    except Exception as e:
        db.session.rollback()
        flash(f"Action failed: {str(e)}", "error")

    return redirect(url_for('hod.approvals'))

# ==========================================
# 9. AI TRAINING STATUS (READ-ONLY)
# ==========================================
@hod_bp.route('/training-status')
@login_required
@role_required('hod', 'admin')
def training_status():
    dept = get_hod_department(current_user)
    if not dept:
        flash("No department assigned to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    class_id_filter = request.args.get('class_id', type=int)
    status_filter = request.args.get('status', '').strip()
    page = request.args.get('page', 1, type=int)

    classes = Class.query.filter_by(department_id=dept.id).order_by(func.lower(Class.name).asc(), Class.year.asc(), func.lower(Class.section).asc()).all()
    class_ids = [c.id for c in classes]

    q = Student.query.filter(Student.class_id.in_(class_ids or [0]))
    if class_id_filter:
        q = q.filter(Student.class_id == class_id_filter)

    all_dept_students = q.order_by(func.lower(Student.name).asc()).all()

    # Calculate status counts for the selected scope
    trained_count = sum(1 for s in all_dept_students if s.status_label == 'Trained')
    training_count = sum(1 for s in all_dept_students if s.status_label == 'Training')
    not_trained_count = sum(1 for s in all_dept_students if s.status_label == 'Not Trained')
    total_students = len(all_dept_students)
    pct = round((trained_count / total_students * 100), 1) if total_students else 0.0

    # Filter by status if requested
    filtered_students = all_dept_students
    if status_filter:
        filtered_students = [s for s in all_dept_students if s.status_label == status_filter]

    # Paginate
    per_page = 20
    start = (page - 1) * per_page
    end = start + per_page
    paginated_items = filtered_students[start:end]

    class FakePagination:
        def __init__(self, items, page, per_page, total):
            self.items = items
            self.page = page
            self.per_page = per_page
            self.total = total
            self.pages = (total + per_page - 1) // per_page if per_page else 1
            self.has_prev = page > 1
            self.has_next = page < self.pages
            self.prev_num = page - 1
            self.next_num = page + 1

    pagination = FakePagination(paginated_items, page, per_page, len(filtered_students))

    return render_template(
        'hod/training_status.html',
        dept=dept,
        classes=classes,
        students=paginated_items,
        pagination=pagination,
        selected_class_id=class_id_filter,
        selected_status=status_filter,
        trained_count=trained_count,
        training_count=training_count,
        not_trained_count=not_trained_count,
        total_students=total_students,
        training_pct=pct
    )

# ==========================================
# 10. AUDIT HISTORY
# ==========================================
@hod_bp.route('/audit-history')
@login_required
@role_required('hod', 'admin')
def audit_history():
    dept = get_hod_department(current_user)
    if not dept:
        flash("No department assigned to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    page = request.args.get('page', 1, type=int)

    # Department teachers IDs
    teachers = User.query.filter(
        User.role == 'teacher',
        or_(
            func.lower(User.department) == dept.name.lower(),
            func.lower(User.department) == dept.code.lower()
        )
    ).all()
    dept_user_ids = [t.id for t in teachers] + [current_user.id]

    logs = AuditLog.query.filter(
        or_(
            AuditLog.user_id.in_(dept_user_ids),
            AuditLog.description.ilike(f"%{dept.name}%"),
            AuditLog.description.ilike(f"%{dept.code}%")
        )
    ).order_by(AuditLog.timestamp.desc()).paginate(page=page, per_page=25, error_out=False)

    return render_template(
        'hod/audit_history.html',
        dept=dept,
        logs=logs
    )

# ==========================================
# 11. DYNAMIC JSON APIs (SCOPED)
# ==========================================
@hod_bp.route('/api/divisions')
@login_required
@role_required('hod', 'admin')
def api_divisions():
    dept = get_hod_department(current_user)
    if not dept:
        return jsonify({'divisions': []})

    year_val = request.args.get('year', type=int)
    q = Class.query.filter_by(department_id=dept.id, is_active=True)
    if year_val:
        q = q.filter_by(year=year_val)

    classes = q.order_by(Class.section.asc()).all()
    data = [{
        'id': c.id,
        'name': c.name,
        'section': c.section,
        'full_name': c.full_name,
        'year': c.year
    } for c in classes]
    return jsonify({'divisions': data})

@hod_bp.route('/api/subjects/<int:class_id>')
@login_required
@role_required('hod', 'admin')
def api_subjects(class_id):
    cls = Class.query.get(class_id)
    if not cls or not is_class_in_hod_scope(cls, current_user):
        return jsonify({'error': 'Unauthorized or not found'}), 403

    subjects = Subject.query.filter_by(class_id=cls.id).all()
    data = [{
        'id': s.id,
        'name': s.name,
        'code': s.code or '',
        'credits': s.credits,
        'active_teachers': [t.name for t in s.active_teachers]
    } for s in subjects]
    return jsonify({'subjects': data})

@hod_bp.route('/api/faculty')
@login_required
@role_required('hod', 'admin')
def api_faculty():
    dept = get_hod_department(current_user)
    if not dept:
        return jsonify({'faculty': []})

    teachers = User.query.filter(
        User.role == 'teacher',
        User.is_active_account == True,
        or_(
            func.lower(User.department) == dept.name.lower(),
            func.lower(User.department) == dept.code.lower()
        )
    ).order_by(User.name.asc()).all()

    data = [{
        'id': t.id,
        'name': t.name,
        'employee_id': t.employee_id or 'N/A',
        'designation': t.display_designation,
        'email': t.email or ''
    } for t in teachers]
    return jsonify({'faculty': data})

@hod_bp.route('/api/class-teacher/<int:class_id>')
@login_required
@role_required('hod', 'admin')
def api_class_teacher(class_id):
    cls = Class.query.get(class_id)
    if not cls or not is_class_in_hod_scope(cls, current_user):
        return jsonify({'error': 'Unauthorized or not found'}), 403

    ct = cls.current_class_teacher
    assignment = cls.current_class_teacher_assignment

    if not ct:
        return jsonify({'assigned': False, 'teacher': None})

    return jsonify({
        'assigned': True,
        'assignment_id': assignment.id if assignment else None,
        'teacher': {
            'id': ct.id,
            'name': ct.name,
            'employee_id': ct.employee_id or 'N/A',
            'designation': ct.display_designation
        },
        'assigned_at': assignment.assigned_at.strftime('%Y-%m-%d %H:%M') if assignment else None
    })

@hod_bp.route('/api/stats')
@login_required
@role_required('hod', 'admin')
def api_stats():
    dept = get_hod_department(current_user)
    if not dept:
        return jsonify({'error': 'No authorized department'}), 403
    stats = get_department_stats(dept, current_user)
    return jsonify(stats)


# =====================================================================
# HOD OFFICIAL DETENTION MANAGEMENT CONSOLE (FINAL DETENTION AUTHORITY)
# =====================================================================
@hod_bp.route('/detention-list', methods=['GET', 'POST'])
@login_required
@role_required('hod', 'admin')
def detention_list():
    """
    Official Departmental Detention Console:
    - Scoped strictly to HOD's department.
    - Gathers all department students below the 75% threshold and drafts from faculty.
    - HOD has final authority to Detain (bar from university exams), Exempt (medical/grace), or Freeze & Publish.
    - Exports official detention notice CSV for Exam Cell.
    """
    dept = get_hod_department(current_user)
    if not dept:
        flash('No authorized department linked to your profile.', 'error')
        return redirect(url_for('hod.dashboard'))

    # Retrieve all classes in department
    classes = Class.query.filter_by(department_id=dept.id).order_by(func.lower(Class.name).asc(), Class.year.asc(), func.lower(Class.section).asc()).all()
    class_ids = [c.id for c in classes]

    # Retrieve all students in department or in department classes
    students = Student.query.filter(
        or_(
            Student.department_id == dept.id,
            Student.class_id.in_(class_ids or [0])
        )
    ).order_by(Student.roll_number.asc()).all()

    # Handle HOD Actions
    if request.method == 'POST':
        action = request.form.get('action')
        record_id = request.form.get('record_id', type=int)
        student_id = request.form.get('student_id', type=int)
        remark = request.form.get('remark', '').strip()

        if action in ('detain', 'exempt'):
            det_rec = None
            if record_id:
                det_rec = StudentDetentionStatus.query.get(record_id)
            elif student_id:
                det_rec = StudentDetentionStatus.query.filter_by(student_id=student_id, department_id=dept.id).first()

            if not det_rec and student_id:
                st = Student.query.get(student_id)
                if st:
                    stats = st.calculate_attendance_stats()
                    det_rec = StudentDetentionStatus(
                        student_id=st.id,
                        department_id=dept.id,
                        class_id=st.class_id,
                        total_lectures=stats['total'],
                        attended_lectures=stats['attended'],
                        attendance_percentage=stats['percentage']
                    )
                    db.session.add(det_rec)

            if det_rec:
                det_rec.hod_status = 'DETAINED' if action == 'detain' else 'EXEMPTED'
                if remark:
                    det_rec.hod_remark = remark
                det_rec.reviewed_by_hod_id = current_user.id
                det_rec.hod_reviewed_at = datetime.utcnow()
                db.session.commit()
                flash(f"Student detention status updated to {det_rec.hod_status}.", 'success')

        elif action == 'lock_all':
            # Freeze and publish official list
            recs = StudentDetentionStatus.query.filter_by(department_id=dept.id).all()
            for r in recs:
                r.is_locked = True
                if r.hod_status == 'PENDING_HOD':
                    r.hod_status = 'DETAINED' if r.attendance_percentage < 75.0 else 'EXEMPTED'
                r.reviewed_by_hod_id = current_user.id
                r.hod_reviewed_at = datetime.utcnow()

            db.session.commit()
            log_audit_event(current_user.id, 'HOD_DETENTION_LIST_LOCKED', 'StudentDetentionStatus', f"Official detention list locked for department {dept.name}")
            flash('Official Department Detention List has been LOCKED and published to Exam Cell.', 'success')

        return redirect(url_for('hod.detention_list'))

    # Compile defaulters and existing detention records
    detention_records = []
    total_defaulters = 0
    total_detained = 0
    total_exempted = 0

    for st in students:
        stats = st.calculate_attendance_stats()
        existing_rec = StudentDetentionStatus.query.filter_by(student_id=st.id, department_id=dept.id).first()

        # If student is < 75% or has an explicit detention record, include in review console
        if stats['is_defaulter'] or existing_rec:
            if stats['is_defaulter']:
                total_defaulters += 1
            if existing_rec:
                if existing_rec.hod_status == 'DETAINED':
                    total_detained += 1
                elif existing_rec.hod_status == 'EXEMPTED':
                    total_exempted += 1

            detention_records.append({
                'student': st,
                'stats': stats,
                'record': existing_rec,
                'status': existing_rec.hod_status if existing_rec else 'PENDING_HOD'
            })

    # CSV Export for Exam Cell
    if request.args.get('export') == 'csv':
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(['GH Raisoni College of Engineering and Management'])
        writer.writerow([f"OFFICIAL DEPARTMENT DETENTION LIST - {dept.name.upper()}"])
        writer.writerow([f"Generated On: {datetime.now().strftime('%Y-%m-%d %H:%M')}", f"Authorized HOD: {current_user.name}"])
        writer.writerow([])
        writer.writerow(['Roll No', 'Registration No', 'Student Name', 'Class/Div', 'Attendance %', 'Total Conducted', 'Attended', 'Detention Status', 'Faculty Remark', 'HOD Decision Remark'])
        for item in detention_records:
            st = item['student']
            rec = item['record']
            writer.writerow([
                st.roll_number or 'N/A',
                st.student_id or 'N/A',
                st.name,
                st.class_ref.full_name if st.class_ref else 'Unassigned',
                f"{item['stats']['percentage']}%",
                item['stats']['total'],
                item['stats']['attended'],
                item['status'],
                rec.teacher_remark if (rec and rec.teacher_remark) else 'N/A',
                rec.hod_remark if (rec and rec.hod_remark) else 'None'
            ])
        resp = make_response(output.getvalue())
        resp.headers['Content-Disposition'] = f"attachment; filename=Detention_List_{dept.code}_{date.today().strftime('%Y%m%d')}.csv"
        resp.headers['Content-Type'] = 'text/csv'
        return resp

    return render_template(
        'hod/detention_list.html',
        dept=dept,
        detention_records=detention_records,
        total_defaulters=total_defaulters,
        total_detained=total_detained,
        total_exempted=total_exempted
    )


# =====================================================================
# BULK TIMETABLE CSV UPLOADER WITH CONFLICT DETECTION
# =====================================================================
@hod_bp.route('/upload-timetable-csv', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def upload_timetable_csv():
    """
    Drag-and-drop / file upload for full semester timetable CSV.
    Detects faculty, class, and room schedule clashes before saving.
    """
    dept = get_hod_department(current_user)
    if 'timetable_csv' not in request.files:
        flash('No CSV file uploaded.', 'error')
        return redirect(url_for('hod.dashboard'))

    f = request.files['timetable_csv']
    if not f or not f.filename.endswith('.csv'):
        flash('Invalid file. Please upload a standard .csv file.', 'error')
        return redirect(url_for('hod.dashboard'))

    stream = io.StringIO(f.stream.read().decode('UTF-8'), newline=None)
    reader = csv.DictReader(stream)

    success_count = 0
    conflict_reports = []
    line_num = 1

    for row in reader:
        line_num += 1
        day = (row.get('day') or row.get('day_of_week') or '').strip().capitalize()
        period_str = (row.get('period') or row.get('period_number') or '').strip()
        start_time = (row.get('start_time') or '09:00').strip()
        end_time = (row.get('end_time') or '10:00').strip()
        class_name = (row.get('class') or row.get('class_name') or '').strip()
        subj_code = (row.get('subject_code') or row.get('subject') or '').strip()
        teacher_uname = (row.get('teacher') or row.get('teacher_username') or '').strip()
        room = (row.get('room') or row.get('room_number') or '').strip()

        if not day or not period_str:
            continue

        try:
            period = int(period_str)
        except ValueError:
            continue

        # Entity Lookups
        cls_obj = Class.query.filter(or_(Class.name == class_name, Class.section == class_name)).first()
        subj_obj = Subject.query.filter(or_(Subject.code == subj_code, Subject.name == subj_code)).first()
        teacher_obj = User.query.filter(or_(User.username == teacher_uname, User.name == teacher_uname)).first()

        teacher_id = teacher_obj.id if teacher_obj else None
        class_id = cls_obj.id if cls_obj else (subj_obj.class_id if subj_obj else None)
        subject_id = subj_obj.id if subj_obj else None

        # Clash Detection
        clashes = TimetableEntry.check_conflicts(
            teacher_id=teacher_id,
            class_id=class_id,
            day_of_week=day,
            period_number=period,
            room_number=room
        )

        if clashes:
            conflict_reports.append(f"Row {line_num} ({day} P{period}): {'; '.join(clashes)}")
            continue

        entry = TimetableEntry(
            department_id=dept.id if dept else (cls_obj.department_id if cls_obj else None),
            class_id=class_id,
            subject_id=subject_id,
            teacher_id=teacher_id,
            day_of_week=day,
            period_number=period,
            start_time=start_time,
            end_time=end_time,
            room_number=room or 'TBD',
            is_active=True
        )
        db.session.add(entry)
        success_count += 1

    db.session.commit()
    msg = f"Timetable CSV processed: Successfully added {success_count} schedule slot(s)."
    if conflict_reports:
        msg += f" (Note {len(conflict_reports)} conflict(s) skipped: {conflict_reports[0]})"
    flash(msg, 'success' if not conflict_reports else 'warning')
    return redirect(url_for('hod.dashboard'))


# ==========================================
# 10. ACADEMIC CURRICULUM MANAGEMENT (HOD & ADMIN)
# ==========================================

def _authorize_curriculum_scope(curriculum):
    """Ensures HOD can only access/manage curricula in their own department; Admin has full access."""
    if current_user.role == 'admin':
        return True
    dept = get_hod_department(current_user)
    return bool(dept and curriculum.department_id == dept.id)


@hod_bp.route('/curriculum')
@login_required
@role_required('hod', 'admin')
def curriculum():
    dept = get_hod_department(current_user)
    if current_user.role == 'admin' and request.args.get('department_id', type=int):
        dept = Department.query.get(request.args.get('department_id', type=int)) or dept
    if not dept:
        flash("No department assigned to your account.", "error")
        return redirect(url_for('hod.dashboard'))

    all_departments = Department.query.order_by(func.lower(Department.name).asc()).all() if current_user.role == 'admin' else [dept]
    academic_years = AcademicYear.query.filter_by(is_active=True).order_by(AcademicYear.name.desc()).all()
    programs = Program.query.filter_by(department_id=dept.id, is_active=True).order_by(func.lower(Program.name).asc()).all()

    selected_ay = request.args.get('academic_year', '').strip()
    selected_program_id = request.args.get('program_id', type=int)
    selected_semester = request.args.get('semester', type=int)
    show_archived = request.args.get('show_archived', '0') == '1'
    selected_curriculum_id = request.args.get('curriculum_id', type=int)

    q = Curriculum.query.filter_by(department_id=dept.id)
    if not show_archived:
        q = q.filter_by(is_archived=False)
    if selected_ay:
        q = q.filter(Curriculum.academic_year_label == selected_ay)
    if selected_program_id:
        q = q.filter(Curriculum.program_id == selected_program_id)

    # Default to active semester when no explicit semester filter is chosen
    if not selected_semester and selected_program_id:
        ay_obj = AcademicYear.query.filter_by(name=selected_ay).first() if selected_ay else AcademicYear.query.filter_by(is_current=True).first()
        if ay_obj:
            act_sem = CohortSemesterActivation.query.filter_by(
                program_id=selected_program_id,
                academic_year_id=ay_obj.id,
                is_active=True
            ).first()
            if act_sem:
                selected_semester = act_sem.semester_number

    if selected_semester:
        q = q.filter(Curriculum.semester == selected_semester)

    curricula_list = q.order_by(Curriculum.semester.asc(), Curriculum.version.desc(), Curriculum.created_at.desc()).all()

    active_curriculum = None
    if selected_curriculum_id:
        cand = Curriculum.query.get(selected_curriculum_id)
        if cand and _authorize_curriculum_scope(cand):
            active_curriculum = cand
    if not active_curriculum and curricula_list:
        active_curriculum = curricula_list[0]

    active_courses = active_curriculum.active_courses if active_curriculum else []
    archived_courses = [c for c in active_curriculum.courses if c.is_archived] if active_curriculum else []
    version_logs = active_curriculum.version_logs[:15] if active_curriculum else []

    dept_classes = Class.query.filter_by(department_id=dept.id, is_active=True).order_by(Class.year.asc(), func.lower(Class.section).asc()).all()

    return render_template(
        'hod/curriculum.html',
        dept=dept,
        all_departments=all_departments,
        academic_years=academic_years,
        programs=programs,
        curricula=curricula_list,
        active_curriculum=active_curriculum,
        active_courses=active_courses,
        archived_courses=archived_courses,
        version_logs=version_logs,
        dept_classes=dept_classes,
        valid_categories=VALID_CATEGORIES,
        valid_subject_types=VALID_SUBJECT_TYPES,
        template_columns=TEMPLATE_COLUMNS,
        selected_ay=selected_ay,
        selected_program_id=selected_program_id,
        selected_semester=selected_semester,
        show_archived=show_archived
    )


@hod_bp.route('/curriculum/create', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def create_curriculum():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.curriculum'))

    dept = get_hod_department(current_user)
    if current_user.role == 'admin' and request.form.get('department_id', type=int):
        dept = Department.query.get(request.form.get('department_id', type=int)) or dept
    if not dept:
        flash("No department assigned.", "error")
        return redirect(url_for('hod.curriculum'))

    institution = request.form.get('institution', 'GH Raisoni College of Engineering & Management').strip()
    title = request.form.get('title', '').strip()
    program_id = request.form.get('program_id', type=int)
    academic_year_id = request.form.get('academic_year_id', type=int)
    academic_year_label = request.form.get('academic_year_label', '').strip()
    year_level = request.form.get('year_level', 1, type=int)
    semester = request.form.get('semester', 1, type=int)
    section = request.form.get('section', 'All').strip() or 'All'
    status = request.form.get('status', 'Active').strip()
    notes = request.form.get('notes', '').strip()

    if academic_year_id and not academic_year_label:
        ay_obj = AcademicYear.query.get(academic_year_id)
        academic_year_label = ay_obj.name if ay_obj else '2026-2027'
    if not academic_year_label:
        academic_year_label = '2026-2027'

    if not title:
        title = f"{dept.code} Sem {semester} ({academic_year_label})"

    if semester < 1 or semester > 8:
        flash("Semester must be between 1 and 8.", "error")
        return redirect(url_for('hod.curriculum'))

    if year_level < 1 or year_level > 4:
        year_level = max(1, min(4, (semester + 1) // 2))

    if program_id:
        prog = Program.query.get(program_id)
        if not prog or prog.department_id != dept.id:
            flash("Invalid program selected for this department.", "error")
            return redirect(url_for('hod.curriculum'))

    try:
        curr = Curriculum(
            institution=institution,
            department_id=dept.id,
            program_id=program_id,
            academic_year_id=academic_year_id,
            academic_year_label=academic_year_label,
            year_level=year_level,
            semester=semester,
            section=section,
            version=1,
            title=title,
            status=status if status in ('Draft', 'Active', 'Archived') else 'Active',
            is_archived=(status == 'Archived'),
            notes=notes,
            created_by_id=current_user.id
        )
        db.session.add(curr)
        db.session.flush()
        record_curriculum_version(curr, f"Created curriculum '{title}' (Sem {semester}, {academic_year_label}).", current_user.id, increment=False)
        log_audit_event(action='create_curriculum', description=f"Created curriculum '{title}' for {dept.code} Sem {semester}.")
        db.session.commit()
        flash(f"Curriculum '{title}' created successfully.", "success")
        return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=dept.id))
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to create curriculum: {str(e)}", "error")
        return redirect(url_for('hod.curriculum'))


@hod_bp.route('/curriculum/<int:curriculum_id>/edit', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def edit_curriculum(curriculum_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.curriculum', curriculum_id=curriculum_id))

    curr = Curriculum.query.get_or_404(curriculum_id)
    if not _authorize_curriculum_scope(curr):
        abort(403)

    title = request.form.get('title', '').strip()
    if not title:
        flash("Curriculum title is required.", "error")
        return redirect(url_for('hod.curriculum', curriculum_id=curr.id))

    curr.institution = request.form.get('institution', curr.institution).strip() or curr.institution
    curr.title = title
    curr.program_id = request.form.get('program_id', type=int) or curr.program_id
    curr.academic_year_id = request.form.get('academic_year_id', type=int) or curr.academic_year_id
    if curr.academic_year_id:
        ay_obj = AcademicYear.query.get(curr.academic_year_id)
        if ay_obj:
            curr.academic_year_label = ay_obj.name
    curr.year_level = request.form.get('year_level', curr.year_level, type=int)
    curr.semester = request.form.get('semester', curr.semester, type=int)
    curr.section = request.form.get('section', curr.section).strip() or 'All'
    status = request.form.get('status', curr.status).strip()
    if status in ('Draft', 'Active', 'Archived'):
        curr.status = status
        curr.is_archived = (status == 'Archived')
    curr.notes = request.form.get('notes', '').strip()

    try:
        record_curriculum_version(curr, f"Updated curriculum metadata (v{curr.version + 1}).", current_user.id, increment=True)
        log_audit_event(action='edit_curriculum', description=f"Updated curriculum '{curr.title}' to v{curr.version}.")
        db.session.commit()
        flash(f"Curriculum '{curr.title}' updated (v{curr.version}).", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to update curriculum: {str(e)}", "error")

    return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id))


@hod_bp.route('/curriculum/<int:curriculum_id>/archive', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def archive_curriculum(curriculum_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.curriculum', curriculum_id=curriculum_id))

    curr = Curriculum.query.get_or_404(curriculum_id)
    if not _authorize_curriculum_scope(curr):
        abort(403)

    curr.is_archived = not curr.is_archived
    curr.status = 'Archived' if curr.is_archived else 'Active'
    action_word = 'Archived' if curr.is_archived else 'Restored'

    try:
        record_curriculum_version(curr, f"{action_word} curriculum '{curr.title}'.", current_user.id, increment=True)
        log_audit_event(action='archive_curriculum', description=f"{action_word} curriculum '{curr.title}'.")
        db.session.commit()
        flash(f"Curriculum '{curr.title}' {action_word.lower()} successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Operation failed: {str(e)}", "error")

    return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id, show_archived='1' if curr.is_archived else '0'))


@hod_bp.route('/curriculum/<int:curriculum_id>/courses/add', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def add_curriculum_course(curriculum_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.curriculum', curriculum_id=curriculum_id))

    curr = Curriculum.query.get_or_404(curriculum_id)
    if not _authorize_curriculum_scope(curr):
        abort(403)

    cleaned, errors = validate_course_payload(request.form, curr.id)
    if errors:
        flash("Validation error: " + " ".join(errors), "error")
        return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id))

    try:
        cc = CurriculumCourse(
            curriculum_id=curr.id,
            **cleaned
        )
        db.session.add(cc)
        db.session.flush()
        record_curriculum_version(curr, f"Added course {cleaned['course_code']} - {cleaned['course_name']}.", current_user.id, increment=True)
        log_audit_event(action='add_curriculum_course', description=f"Added {cleaned['course_code']} to curriculum '{curr.title}'.")
        db.session.commit()
        flash(f"Course '{cleaned['course_code']} - {cleaned['course_name']}' added (Weekly Hrs: {cleaned['total_weekly_hours']}, Total Marks: {cleaned['total_marks']}).", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to add course: {str(e)}", "error")

    return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id))


@hod_bp.route('/curriculum/courses/<int:course_id>/edit', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def edit_curriculum_course(course_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.curriculum'))

    cc = CurriculumCourse.query.get_or_404(course_id)
    curr = cc.curriculum
    if not _authorize_curriculum_scope(curr):
        abort(403)

    cleaned, errors = validate_course_payload(request.form, curr.id, exclude_course_id=cc.id)
    if errors:
        flash("Validation error: " + " ".join(errors), "error")
        return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id))

    try:
        for k, v in cleaned.items():
            setattr(cc, k, v)
        # Update linked Subject metadata without touching historical AttendanceRecords
        if cc.linked_subject:
            cc.linked_subject.name = cc.course_name
            cc.linked_subject.code = cc.course_code
            cc.linked_subject.credits = int(round(cc.credits or 0))
            cc.linked_subject.subject_type = cc.subject_type
        record_curriculum_version(curr, f"Edited course {cc.course_code} - {cc.course_name}.", current_user.id, increment=True)
        log_audit_event(action='edit_curriculum_course', description=f"Updated {cc.course_code} in curriculum '{curr.title}'.")
        db.session.commit()
        flash(f"Course '{cc.course_code}' updated successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to update course: {str(e)}", "error")

    return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id))


@hod_bp.route('/curriculum/courses/<int:course_id>/remove', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def remove_or_archive_curriculum_course(course_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.curriculum'))

    cc = CurriculumCourse.query.get_or_404(course_id)
    curr = cc.curriculum
    if not _authorize_curriculum_scope(curr):
        abort(403)

    mode = request.form.get('action_mode', 'archive').strip().lower()
    code = cc.course_code

    if mode == 'delete':
        if cc.has_attendance_records:
            flash(f"Cannot delete '{code}': it is already referenced by historical attendance records. Please archive it instead.", "error")
            return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id))
        try:
            db.session.delete(cc)
            record_curriculum_version(curr, f"Removed unused course {code}.", current_user.id, increment=True)
            log_audit_event(action='delete_curriculum_course', description=f"Deleted course {code} from '{curr.title}'.")
            db.session.commit()
            flash(f"Course '{code}' removed permanently.", "success")
        except Exception as e:
            db.session.rollback()
            flash(f"Failed to remove course: {str(e)}", "error")
    else:
        try:
            cc.is_archived = not cc.is_archived
            word = "Archived" if cc.is_archived else "Restored"
            record_curriculum_version(curr, f"{word} course {code} (historical records preserved).", current_user.id, increment=True)
            log_audit_event(action='archive_curriculum_course', description=f"{word} course {code} in '{curr.title}'.")
            db.session.commit()
            flash(f"Course '{code}' {word.lower()} successfully.", "success")
        except Exception as e:
            db.session.rollback()
            flash(f"Failed to archive course: {str(e)}", "error")

    return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id))


@hod_bp.route('/curriculum/<int:curriculum_id>/sync', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def sync_curriculum(curriculum_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.curriculum', curriculum_id=curriculum_id))

    curr = Curriculum.query.get_or_404(curriculum_id)
    if not _authorize_curriculum_scope(curr):
        abort(403)

    class_ids = request.form.getlist('class_ids', type=int)
    try:
        created_cnt, updated_cnt, class_names = sync_curriculum_to_classes(curr, class_ids=class_ids or None)
        if not class_names:
            flash("No active classes matched this curriculum's year/section in your department.", "warning")
            return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id))
        log_audit_event(action='sync_curriculum', description=f"Synced '{curr.title}' to classes ({', '.join(class_names)}): {created_cnt} created, {updated_cnt} updated.")
        db.session.commit()
        flash(f"Synced to {len(class_names)} class(es) ({', '.join(class_names)}): {created_cnt} subject(s) created, {updated_cnt} updated.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Sync failed: {str(e)}", "error")

    return redirect(url_for('hod.curriculum', curriculum_id=curr.id, department_id=curr.department_id))


@hod_bp.route('/curriculum/template')
@login_required
@role_required('hod', 'admin')
def download_curriculum_template():
    fmt = request.args.get('format', 'csv').strip().lower()
    buf, mimetype, filename = generate_curriculum_template(fmt)
    return send_file(buf, mimetype=mimetype, as_attachment=True, download_name=filename)


@hod_bp.route('/curriculum/<int:curriculum_id>/export')
@login_required
@role_required('hod', 'admin')
def export_curriculum(curriculum_id):
    curr = Curriculum.query.get_or_404(curriculum_id)
    if not _authorize_curriculum_scope(curr):
        abort(403)
    fmt = request.args.get('format', 'csv').strip().lower()
    buf, mimetype, filename = export_curriculum_data(curr, fmt)
    return send_file(buf, mimetype=mimetype, as_attachment=True, download_name=filename)


@hod_bp.route('/curriculum/<int:curriculum_id>/import-preview', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def import_curriculum_preview(curriculum_id):
    ok, err = verify_csrf()
    if not ok:
        return jsonify({'success': False, 'error': err}), 400

    curr = Curriculum.query.get_or_404(curriculum_id)
    if not _authorize_curriculum_scope(curr):
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403

    file = request.files.get('file')
    if not file or not file.filename:
        return jsonify({'success': False, 'error': 'Please upload a CSV or Excel (.xlsx) file.'}), 400

    mapping_raw = request.form.get('column_mapping', '').strip()
    column_mapping = None
    if mapping_raw:
        try:
            column_mapping = json.loads(mapping_raw)
        except Exception:
            column_mapping = None

    try:
        valid_rows, errors, detected_columns = parse_and_validate_import(file, curr.id, column_mapping=column_mapping)
        return jsonify({
            'success': True,
            'valid_rows': valid_rows,
            'errors': errors,
            'detected_columns': detected_columns,
            'valid_count': len(valid_rows),
            'error_count': len(errors)
        })
    except Exception as e:
        return jsonify({'success': False, 'error': f"Failed to parse file: {str(e)}"}), 400


@hod_bp.route('/curriculum/<int:curriculum_id>/import-commit', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def import_curriculum_commit(curriculum_id):
    ok, err = verify_csrf()
    if not ok:
        return jsonify({'success': False, 'error': err}), 400

    curr = Curriculum.query.get_or_404(curriculum_id)
    if not _authorize_curriculum_scope(curr):
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403

    payload = request.get_json(silent=True) or {}
    rows = payload.get('rows', [])
    if not rows:
        return jsonify({'success': False, 'error': 'No valid rows provided for import.'}), 400

    seen_codes = set()
    validated = []
    row_errors = []
    for i, r in enumerate(rows, start=1):
        cleaned, errs = validate_course_payload(r, curr.id, seen_codes=seen_codes)
        if errs:
            row_errors.append({'row': i, 'course_code': r.get('course_code', ''), 'errors': errs})
        else:
            validated.append(cleaned)

    if row_errors:
        return jsonify({'success': False, 'error': 'Validation failed during transactional commit.', 'errors': row_errors}), 400

    try:
        for item in validated:
            db.session.add(CurriculumCourse(curriculum_id=curr.id, **item))
        db.session.flush()
        record_curriculum_version(curr, f"Imported {len(validated)} course(s) via bulk import.", current_user.id, increment=True)
        log_audit_event(action='import_curriculum', description=f"Imported {len(validated)} courses into '{curr.title}'.")
        db.session.commit()
        return jsonify({'success': True, 'imported_count': len(validated)})
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': f"Transactional import failed: {str(e)}"}), 500


# ==========================================
# 11. DYNAMIC PRACTICAL BATCH MANAGEMENT (HOD & ADMIN)
# ==========================================

@hod_bp.route('/practical-batches/<int:subject_id>')
@login_required
@role_required('hod', 'admin')
def practical_batches(subject_id):
    subj = Subject.query.get_or_404(subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        abort(403)

    cls = subj.class_ref
    dept = cls.department if cls else get_hod_department(current_user)
    is_eligible = is_subject_practical_eligible(subj)
    config = PracticalBatchConfig.query.filter_by(subject_id=subj.id, class_id=cls.id).first() if cls else None

    eligible_students = get_eligible_students_for_division(cls.id) if cls else []
    active_batches = config.active_batches if config else []
    drift = detect_enrollment_drift(config) if config else {'has_drift': False, 'newly_enrolled': [], 'departed': []}
    version_logs = config.versions[:10] if config else []
    audit_logs = config.audit_logs[:20] if config else []

    eligible_teachers = []
    if dept:
        eligible_teachers = User.query.filter(
            User.role == 'teacher',
            User.is_active_account == True,
            or_(
                func.lower(User.department) == dept.name.lower(),
                func.lower(User.department) == dept.code.lower()
            )
        ).order_by(func.lower(User.name).asc()).all()

    batch_timetable = {}
    if active_batches:
        b_ids = [b.id for b in active_batches]
        tt_entries = TimetableEntry.query.filter(
            TimetableEntry.subject_id == subj.id,
            TimetableEntry.batch_id.in_(b_ids),
            TimetableEntry.is_active == True
        ).order_by(TimetableEntry.day_of_week.asc(), TimetableEntry.period_number.asc()).all()
        for e in tt_entries:
            batch_timetable.setdefault(e.batch_id, []).append(e)

    return render_template(
        'hod/practical_batches.html',
        dept=dept,
        subject=subj,
        cls=cls,
        is_eligible=is_eligible,
        config=config,
        eligible_students=eligible_students,
        active_batches=active_batches,
        drift=drift,
        version_logs=version_logs,
        audit_logs=audit_logs,
        eligible_teachers=eligible_teachers,
        batch_timetable=batch_timetable
    )


@hod_bp.route('/practical-batches/<int:subject_id>/preview', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def preview_practical_batches(subject_id):
    ok, err = verify_csrf()
    if not ok:
        return jsonify({'ok': False, 'error': err}), 400

    subj = Subject.query.get_or_404(subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 403

    payload = request.get_json(silent=True) or request.form
    batch_count = payload.get('batch_count')
    naming_prefix = payload.get('naming_prefix', 'B')
    allow_empty = str(payload.get('allow_empty_batches', 'false')).lower() in ('1', 'true', 'yes', 'on')

    res = preview_batch_allocation(
        subject_id=subj.id,
        class_id=subj.class_id,
        batch_count=batch_count,
        naming_prefix=naming_prefix,
        allow_empty_batches=allow_empty
    )
    return jsonify(res), (200 if res.get('ok') else 400)


@hod_bp.route('/practical-batches/<int:subject_id>/confirm', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def confirm_practical_batches(subject_id):
    ok, err = verify_csrf()
    if not ok:
        if request.is_json:
            return jsonify({'ok': False, 'error': err}), 400
        flash(err, 'error')
        return redirect(url_for('hod.practical_batches', subject_id=subject_id))

    subj = Subject.query.get_or_404(subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        if request.is_json:
            return jsonify({'ok': False, 'error': 'Unauthorized'}), 403
        abort(403)

    payload = request.get_json(silent=True) or request.form
    batch_count = payload.get('batch_count')
    naming_prefix = payload.get('naming_prefix', 'B')
    allow_empty = str(payload.get('allow_empty_batches', 'false')).lower() in ('1', 'true', 'yes', 'on')
    allow_ct_reassign = str(payload.get('allow_class_teacher_reassign', 'false')).lower() in ('1', 'true', 'yes', 'on')

    success, msg, config = confirm_batch_allocation(
        subject_id=subj.id,
        class_id=subj.class_id,
        batch_count=batch_count,
        naming_prefix=naming_prefix,
        allow_empty_batches=allow_empty,
        allow_ct_reassign=allow_ct_reassign,
        actor_id=current_user.id
    )
    if request.is_json:
        return jsonify({'ok': success, 'message': msg, 'config_id': config.id if config else None}), (200 if success else 400)

    flash(msg, 'success' if success else 'error')
    return redirect(url_for('hod.practical_batches', subject_id=subj.id))


@hod_bp.route('/practical-batches/<int:subject_id>/reconcile', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def reconcile_practical_batches(subject_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.practical_batches', subject_id=subject_id))

    subj = Subject.query.get_or_404(subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        abort(403)

    config = PracticalBatchConfig.query.filter_by(subject_id=subj.id, class_id=subj.class_id).first()
    success, msg = reconcile_enrollment_changes(config, actor_id=current_user.id)
    flash(msg, 'success' if success else 'error')
    return redirect(url_for('hod.practical_batches', subject_id=subj.id))


@hod_bp.route('/practical-batches/<int:subject_id>/transfer', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def transfer_practical_student(subject_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.practical_batches', subject_id=subject_id))

    subj = Subject.query.get_or_404(subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        abort(403)

    config = PracticalBatchConfig.query.filter_by(subject_id=subj.id, class_id=subj.class_id).first_or_404()
    student_id = request.form.get('student_id', type=int)
    target_batch_id = request.form.get('target_batch_id', type=int)
    success, msg = transfer_student_between_batches(config, student_id, target_batch_id, actor_id=current_user.id)
    flash(msg, 'success' if success else 'error')
    return redirect(url_for('hod.practical_batches', subject_id=subj.id))


@hod_bp.route('/practical-batches/batch/<int:batch_id>/rename', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def rename_practical_batch(batch_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.subjects'))

    batch = PracticalBatch.query.get_or_404(batch_id)
    subj = Subject.query.get_or_404(batch.subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        abort(403)

    new_label = request.form.get('batch_label', '').strip()
    if not new_label:
        flash("Batch label cannot be empty.", "error")
        return redirect(url_for('hod.practical_batches', subject_id=subj.id))

    dup = PracticalBatch.query.filter(
        PracticalBatch.subject_id == subj.id,
        PracticalBatch.class_id == batch.class_id,
        PracticalBatch.is_archived == False,
        PracticalBatch.id != batch.id,
        func.lower(PracticalBatch.batch_label) == new_label.lower()
    ).first()
    if dup:
        flash(f"Batch label '{new_label}' already exists for this subject and class.", "error")
        return redirect(url_for('hod.practical_batches', subject_id=subj.id))

    old_label = batch.batch_label
    batch.batch_label = new_label
    db.session.add(AllocationAuditLog(
        config_id=batch.config_id,
        action='RENAME_BATCH',
        details=f"Renamed batch '{old_label}' to '{new_label}'.",
        actor_id=current_user.id
    ))
    db.session.commit()
    flash(f"Batch renamed from '{old_label}' to '{new_label}'.", "success")
    return redirect(url_for('hod.practical_batches', subject_id=subj.id))


@hod_bp.route('/practical-batches/batch/<int:batch_id>/assign-faculty', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def assign_practical_batch_faculty(batch_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.subjects'))

    batch = PracticalBatch.query.get_or_404(batch_id)
    subj = Subject.query.get_or_404(batch.subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        abort(403)

    teacher_id = request.form.get('faculty_id', type=int)
    teacher = User.query.get(teacher_id) if teacher_id else None
    if teacher_id and (not teacher or not is_faculty_in_hod_scope(teacher, current_user)):
        flash("Unauthorized: Selected faculty does not belong to your department.", "error")
        return redirect(url_for('hod.practical_batches', subject_id=subj.id))

    batch.faculty_id = teacher.id if teacher else None
    db.session.add(AllocationAuditLog(
        config_id=batch.config_id,
        action='ASSIGN_FACULTY',
        details=f"Assigned {teacher.name if teacher else 'Unassigned'} as instructor for batch {batch.batch_label}.",
        actor_id=current_user.id
    ))
    db.session.commit()
    flash(f"Updated instructor for batch {batch.batch_label}.", "success")
    return redirect(url_for('hod.practical_batches', subject_id=subj.id))


@hod_bp.route('/practical-batches/batch/<int:batch_id>/archive', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def archive_practical_batch(batch_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.subjects'))

    batch = PracticalBatch.query.get_or_404(batch_id)
    subj = Subject.query.get_or_404(batch.subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        abort(403)

    batch.is_archived = True
    batch.allocation_status = 'Archived'
    PracticalBatchStudent.query.filter_by(batch_id=batch.id, is_active=True).update({'is_active': False}, synchronize_session=False)
    batch.student_count = 0
    db.session.add(AllocationAuditLog(
        config_id=batch.config_id,
        action='ARCHIVE_BATCH',
        details=f"Archived batch {batch.batch_label} (historical attendance preserved).",
        actor_id=current_user.id
    ))
    db.session.commit()
    flash(f"Batch {batch.batch_label} archived. Historical attendance preserved.", "success")
    return redirect(url_for('hod.practical_batches', subject_id=subj.id))


@hod_bp.route('/practical-batches/<int:subject_id>/permissions', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def update_practical_batch_permissions(subject_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.practical_batches', subject_id=subject_id))

    subj = Subject.query.get_or_404(subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        abort(403)

    config = PracticalBatchConfig.query.filter_by(subject_id=subj.id, class_id=subj.class_id).first_or_404()
    allow_ct = request.form.get('allow_class_teacher_reassign') in ('1', 'true', 'on', 'yes')
    config.allow_class_teacher_reassign = allow_ct
    db.session.add(AllocationAuditLog(
        config_id=config.id,
        action='PERMISSION_UPDATE',
        details=f"Class Teacher student reassignment permission set to {allow_ct}.",
        actor_id=current_user.id
    ))
    db.session.commit()
    flash(f"Class Teacher reassignment permission {'enabled' if allow_ct else 'disabled'}.", "success")
    return redirect(url_for('hod.practical_batches', subject_id=subj.id))


@hod_bp.route('/practical-batches/batch/<int:batch_id>/schedule', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def schedule_practical_batch_timetable(batch_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.subjects'))

    batch = PracticalBatch.query.get_or_404(batch_id)
    subj = Subject.query.get_or_404(batch.subject_id)
    if not is_subject_in_hod_scope(subj, current_user):
        abort(403)

    day_of_week = request.form.get('day_of_week', 'Monday').strip()
    period_number = request.form.get('period_number', 1, type=int)
    start_time = request.form.get('start_time', '10:00').strip()
    end_time = request.form.get('end_time', '12:00').strip()
    room_number = request.form.get('room_number', '').strip()
    teacher_id = request.form.get('teacher_id', type=int) or batch.faculty_id

    if not teacher_id:
        flash("Please assign a faculty instructor for this practical timetable slot.", "error")
        return redirect(url_for('hod.practical_batches', subject_id=subj.id))

    conflicts = TimetableEntry.check_conflicts(
        teacher_id=teacher_id,
        class_id=batch.class_id,
        day_of_week=day_of_week,
        period_number=period_number,
        room_number=room_number,
        batch_id=batch.id
    )
    if conflicts:
        flash("Schedule conflict: " + " | ".join(conflicts), "error")
        return redirect(url_for('hod.practical_batches', subject_id=subj.id))

    cls = batch.class_ref
    entry = TimetableEntry(
        department_id=cls.department_id,
        class_id=cls.id,
        subject_id=subj.id,
        teacher_id=teacher_id,
        batch_id=batch.id,
        day_of_week=day_of_week,
        period_number=period_number,
        start_time=start_time,
        end_time=end_time,
        room_number=room_number or 'Lab',
        academic_year=batch.config.academic_year_label if batch.config else '2026-2027',
        is_active=True
    )
    db.session.add(entry)
    db.session.add(AllocationAuditLog(
        config_id=batch.config_id,
        action='SCHEDULE_BATCH',
        details=f"Scheduled {batch.batch_label} on {day_of_week} Period {period_number} ({start_time}-{end_time}) in {room_number or 'Lab'}.",
        actor_id=current_user.id
    ))
    db.session.commit()
    flash(f"Scheduled practical timetable slot for {batch.batch_label}.", "success")
    return redirect(url_for('hod.practical_batches', subject_id=subj.id))


# ==========================================
# 12. ACADEMIC HIERARCHY, SEMESTERS, DIVISIONS & STUDENT PROGRESSION
# ==========================================

@hod_bp.route('/academic-structure')
@login_required
@role_required('hod', 'admin')
def academic_structure():
    dept = get_hod_department(current_user)
    if current_user.role == 'admin' and request.args.get('department_id', type=int):
        dept = Department.query.get(request.args.get('department_id', type=int)) or dept
    if not dept:
        flash("No department assigned.", "error")
        return redirect(url_for('hod.dashboard'))

    all_departments = Department.query.order_by(func.lower(Department.name).asc()).all() if current_user.role == 'admin' else [dept]
    academic_years = AcademicYear.query.filter_by(is_active=True).order_by(AcademicYear.name.desc()).all()
    programs = Program.query.filter_by(department_id=dept.id, is_active=True).order_by(func.lower(Program.name).asc()).all()

    selected_ay_id = request.args.get('academic_year_id', type=int) or (academic_years[0].id if academic_years else None)
    selected_program_id = request.args.get('program_id', type=int) or (programs[0].id if programs else None)
    selected_year_study = request.args.get('year_of_study', type=int)
    selected_semester = request.args.get('semester_number', type=int)

    selected_program = Program.query.get(selected_program_id) if selected_program_id else None
    if selected_program and current_user.role != 'admin' and selected_program.department_id != dept.id:
        abort(403)

    cohorts = AdmissionCohort.query.filter_by(program_id=selected_program.id).order_by(AdmissionCohort.admission_year.desc()).all() if selected_program else []
    sem_q = ProgramSemester.query.filter_by(program_id=selected_program.id) if selected_program else None
    program_semesters = []
    if sem_q is not None:
        if selected_ay_id:
            sem_q = sem_q.filter_by(academic_year_id=selected_ay_id)
        program_semesters = sem_q.order_by(ProgramSemester.semester_number.asc()).all()

    div_q = Class.query.filter_by(department_id=dept.id, is_active=True)
    if selected_program_id:
        div_q = div_q.filter(or_(Class.program_id == selected_program_id, Class.program_id.is_(None)))
    if selected_ay_id:
        div_q = div_q.filter(or_(Class.academic_year_id == selected_ay_id, Class.academic_year_id.is_(None)))
    if selected_year_study:
        div_q = div_q.filter(Class.year == selected_year_study)
    if selected_semester:
        div_q = div_q.filter(Class.semester_number == selected_semester)
    divisions = div_q.order_by(Class.year.asc(), func.lower(Class.section).asc()).all()

    enr_q = StudentAcademicEnrollment.query.filter_by(is_current=True)
    if selected_program_id:
        enr_q = enr_q.filter_by(program_id=selected_program_id)
    if selected_ay_id:
        enr_q = enr_q.filter_by(academic_year_id=selected_ay_id)
    if selected_year_study:
        enr_q = enr_q.filter_by(year_of_study=selected_year_study)
    if selected_semester:
        enr_q = enr_q.filter_by(semester_number=selected_semester)
    enrollments = enr_q.all()

    active_semesters = CohortSemesterActivation.query.filter_by(
        program_id=selected_program.id,
        academic_year_id=selected_ay_id,
        is_active=True
    ).order_by(CohortSemesterActivation.year_of_study.asc()).all() if (selected_program and selected_ay_id) else []

    transition_logs = CohortSemesterTransitionLog.query.filter_by(
        program_id=selected_program.id
    ).order_by(CohortSemesterTransitionLog.created_at.desc()).limit(10).all() if selected_program else []

    return render_template(
        'hod/academic_structure.html',
        dept=dept,
        all_departments=all_departments,
        academic_years=academic_years,
        programs=programs,
        selected_ay_id=selected_ay_id,
        selected_program=selected_program,
        selected_year_study=selected_year_study,
        selected_semester=selected_semester,
        cohorts=cohorts,
        program_semesters=program_semesters,
        divisions=divisions,
        enrollments=enrollments,
        active_semesters=active_semesters,
        transition_logs=transition_logs
    )


@hod_bp.route('/academic-structure/semester/activate', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def activate_semester_route():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.academic_structure'))

    program_id = request.form.get('program_id', type=int)
    cohort_id = request.form.get('cohort_id', type=int)
    academic_year_id = request.form.get('academic_year_id', type=int)
    year_of_study = request.form.get('year_of_study', type=int)
    target_semester_number = request.form.get('target_semester_number', type=int)
    reason = request.form.get('reason', '').strip()
    enforce_dates = request.form.get('enforce_dates') in ('1', 'true', 'on')

    prog = Program.query.get_or_404(program_id)
    dept = get_hod_department(current_user)
    if current_user.role != 'admin' and (not dept or prog.department_id != dept.id):
        abort(403)

    success, msg = activate_or_transition_semester(
        program_id=prog.id,
        cohort_id=cohort_id,
        academic_year_id=academic_year_id,
        year_of_study=year_of_study,
        target_semester_number=target_semester_number,
        actor_id=current_user.id,
        reason=reason,
        enforce_dates=enforce_dates
    )
    flash(msg, 'success' if success else 'error')
    return redirect(url_for('hod.academic_structure', department_id=prog.department_id, program_id=prog.id, academic_year_id=academic_year_id))


@hod_bp.route('/academic-structure/program/configure', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def configure_program_semesters_route():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.academic_structure'))

    program_id = request.form.get('program_id', type=int)
    academic_year_id = request.form.get('academic_year_id', type=int)
    prog = Program.query.get_or_404(program_id)
    dept = get_hod_department(current_user)
    if current_user.role != 'admin' and (not dept or prog.department_id != dept.id):
        abort(403)

    duration_years = request.form.get('duration_years', 4, type=int)
    total_semesters = request.form.get('total_semesters', 8, type=int)
    semesters_per_year = request.form.get('semesters_per_year', 2, type=int)
    progression_rule = request.form.get('progression_rule', 'CREDIT_BASED').strip()
    max_backlogs = request.form.get('max_backlogs_for_promotion', 4, type=int)

    success, msg = configure_program_structure(
        prog, duration_years, total_semesters, semesters_per_year,
        progression_rule=progression_rule, max_backlogs=max_backlogs,
        academic_year_id=academic_year_id
    )
    flash(msg, 'success' if success else 'error')
    return redirect(url_for('hod.academic_structure', department_id=prog.department_id, program_id=prog.id, academic_year_id=academic_year_id))


@hod_bp.route('/academic-structure/cohort/create', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def create_cohort_route():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.academic_structure'))

    program_id = request.form.get('program_id', type=int)
    prog = Program.query.get_or_404(program_id)
    dept = get_hod_department(current_user)
    if current_user.role != 'admin' and (not dept or prog.department_id != dept.id):
        abort(403)

    code = request.form.get('code', '').strip().upper()
    name = request.form.get('name', '').strip()
    admission_year = request.form.get('admission_year', 2026, type=int)
    if not code or not name:
        flash("Cohort code and name are required.", "error")
        return redirect(url_for('hod.academic_structure', program_id=prog.id))

    if AdmissionCohort.query.filter_by(program_id=prog.id, code=code).first():
        flash(f"Cohort '{code}' already exists for {prog.code}.", "error")
        return redirect(url_for('hod.academic_structure', program_id=prog.id))

    db.session.add(AdmissionCohort(
        program_id=prog.id,
        code=code,
        name=name,
        admission_year=admission_year,
        expected_graduation_year=admission_year + (prog.duration_years or 4),
        is_active=True
    ))
    db.session.commit()
    flash(f"Admission cohort '{name}' created.", "success")
    return redirect(url_for('hod.academic_structure', department_id=prog.department_id, program_id=prog.id))


@hod_bp.route('/academic-structure/division/create', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def create_division_route():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.academic_structure'))

    program_id = request.form.get('program_id', type=int)
    prog = Program.query.get_or_404(program_id)
    dept = get_hod_department(current_user)
    if current_user.role != 'admin' and (not dept or prog.department_id != dept.id):
        abort(403)

    cohort_id = request.form.get('cohort_id', type=int)
    academic_year_id = request.form.get('academic_year_id', type=int)
    semester_number = request.form.get('semester_number', 1, type=int)
    section_label = request.form.get('section', '').strip()
    division_name = request.form.get('division_name', '').strip()

    success, msg, _ = create_dynamic_division(
        program_id=prog.id, cohort_id=cohort_id, academic_year_id=academic_year_id,
        semester_number=semester_number, section_label=section_label, division_name=division_name
    )
    flash(msg, 'success' if success else 'error')
    return redirect(url_for('hod.academic_structure', department_id=prog.department_id, program_id=prog.id, academic_year_id=academic_year_id))


@hod_bp.route('/academic-structure/students/promote', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def promote_students_route():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.academic_structure'))

    student_ids = request.form.getlist('student_ids', type=int)
    target_ay_id = request.form.get('target_academic_year_id', type=int)
    target_sem = request.form.get('target_semester_number', type=int)
    target_class_id = request.form.get('target_class_id', type=int)
    reason = request.form.get('reason', 'Authorized semester promotion').strip()

    if not student_ids or not target_ay_id or not target_sem:
        flash("Select students, target academic session, and target semester.", "error")
        return redirect(url_for('hod.academic_structure'))

    # Scope check for HOD
    if current_user.role != 'admin':
        for sid in student_ids:
            st = Student.query.get(sid)
            if not st or not is_student_in_hod_scope(st, current_user):
                abort(403)

    res = promote_students_authorized(
        student_ids=student_ids,
        target_academic_year_id=target_ay_id,
        target_semester_number=target_sem,
        target_class_id=target_class_id,
        authorized_by_id=current_user.id,
        reason=reason
    )
    if not res.get('ok'):
        flash(res.get('error', 'Promotion failed.'), 'error')
    else:
        p_cnt = len(res['promoted'])
        b_cnt = len(res['blocked'])
        msg = f"Promoted {p_cnt} student(s)."
        if b_cnt:
            msg += f" Blocked {b_cnt}: {res['blocked'][0]['name']} ({res['blocked'][0]['reason']})"
        flash(msg, 'success' if p_cnt > 0 else 'warning')
    return redirect(url_for('hod.academic_structure', academic_year_id=target_ay_id))


@hod_bp.route('/academic-structure/students/<int:student_id>/state', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def update_student_progression_route(student_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.academic_structure'))

    st = Student.query.get_or_404(student_id)
    if current_user.role != 'admin' and not is_student_in_hod_scope(st, current_user):
        abort(403)

    action = request.form.get('action', '').strip()
    backlogs_raw = request.form.get('backlogs', '')
    backlogs = [b.strip() for b in backlogs_raw.split(',') if b.strip()] if backlogs_raw else []
    reason = request.form.get('reason', 'Authorized manual update').strip()

    success, msg = update_student_progression_state(
        student_id=st.id,
        action=action,
        backlogs=backlogs,
        target_year=request.form.get('target_year', type=int),
        target_semester=request.form.get('target_semester', type=int),
        target_class_id=request.form.get('target_class_id', type=int),
        reason=reason,
        authorized_by_id=current_user.id
    )
    flash(msg, 'success' if success else 'error')
    return redirect(url_for('hod.academic_structure'))


# =====================================================================
# AUTOMATIC SEMESTER PROGRESSION DASHBOARD
# =====================================================================

def _check_program_hod_scope(program):
    if current_user.role == 'admin':
        return True
    dept = get_hod_department(current_user)
    return bool(dept and program and program.department_id == dept.id)


@hod_bp.route('/progression-dashboard')
@login_required
@role_required('hod', 'admin')
def progression_dashboard():
    dept = get_hod_department(current_user)
    if current_user.role == 'admin':
        programs = Program.query.filter_by(is_active=True).order_by(Program.name.asc()).all()
        classes = Class.query.filter_by(is_active=True).order_by(Class.name.asc()).all()
    else:
        programs = Program.query.filter_by(department_id=dept.id, is_active=True).order_by(Program.name.asc()).all() if dept else []
        classes = Class.query.filter_by(department_id=dept.id, is_active=True).order_by(Class.name.asc()).all() if dept else []

    prog_ids = [p.id for p in programs] or [0]
    cohorts = AdmissionCohort.query.filter(AdmissionCohort.program_id.in_(prog_ids)).order_by(AdmissionCohort.admission_year.desc()).all()
    academic_years = AcademicYear.query.order_by(AcademicYear.name.desc()).all()

    schedules = SemesterTransitionSchedule.query.filter(
        SemesterTransitionSchedule.program_id.in_(prog_ids)
    ).order_by(SemesterTransitionSchedule.scheduled_date.asc(), SemesterTransitionSchedule.id.desc()).all()

    scheduled_list = [s for s in schedules if s.status in ('SCHEDULED', 'PAUSED', 'FAILED')]
    completed_list = [s for s in schedules if s.status == 'COMPLETED']
    pending_approvals = [s for s in schedules if s.status == 'SCHEDULED' and s.requires_approval and not s.is_approved]

    previews = {s.id: preview_scheduled_transition(s) for s in scheduled_list}

    sched_ids = [s.id for s in schedules] or [0]
    exceptions = ProgressionException.query.filter(
        ProgressionException.schedule_id.in_(sched_ids)
    ).order_by(ProgressionException.created_at.desc()).all()
    pending_exceptions = [e for e in exceptions if e.status == 'PENDING_REVIEW']

    job_runs = SchedulerJobRun.query.order_by(SchedulerJobRun.started_at.desc()).limit(15).all()

    return render_template(
        'hod/progression_dashboard.html',
        dept=dept,
        programs=programs,
        cohorts=cohorts,
        academic_years=academic_years,
        classes=classes,
        scheduled_list=scheduled_list,
        completed_list=completed_list,
        pending_approvals=pending_approvals,
        previews=previews,
        exceptions=exceptions,
        pending_exceptions=pending_exceptions,
        job_runs=job_runs,
    )


@hod_bp.route('/progression-dashboard/schedule', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def create_transition_schedule_route():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.progression_dashboard'))

    program_id = request.form.get('program_id', type=int)
    program = Program.query.get_or_404(program_id)
    if not _check_program_hod_scope(program):
        abort(403)

    sched_date_str = request.form.get('scheduled_date', '').strip()
    sched_date = None
    if sched_date_str:
        try:
            sched_date = datetime.strptime(sched_date_str, '%Y-%m-%d').date()
        except ValueError:
            flash('Invalid scheduled date format (expected YYYY-MM-DD).', 'error')
            return redirect(url_for('hod.progression_dashboard'))

    ok, msg, _ = schedule_semester_transition(
        program_id=program_id,
        cohort_id=request.form.get('cohort_id', type=int),
        from_academic_year_id=request.form.get('from_academic_year_id', type=int),
        from_year_of_study=request.form.get('from_year_of_study', type=int),
        from_semester_number=request.form.get('from_semester_number', type=int),
        to_academic_year_id=request.form.get('to_academic_year_id', type=int),
        to_year_of_study=request.form.get('to_year_of_study', type=int),
        to_semester_number=request.form.get('to_semester_number', type=int),
        scheduled_date=sched_date,
        target_class_id=request.form.get('target_class_id', type=int),
        auto_execute=request.form.get('auto_execute') == 'on',
        requires_approval=request.form.get('requires_approval') == 'on',
        created_by_id=current_user.id,
    )
    flash(msg, 'success' if ok else 'error')
    return redirect(url_for('hod.progression_dashboard'))


@hod_bp.route('/progression-dashboard/<int:schedule_id>/preview')
@login_required
@role_required('hod', 'admin')
def preview_transition_route(schedule_id):
    sched = SemesterTransitionSchedule.query.get_or_404(schedule_id)
    if not _check_program_hod_scope(sched.program):
        abort(403)
    return jsonify(preview_scheduled_transition(sched))


@hod_bp.route('/progression-dashboard/<int:schedule_id>/approve', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def approve_transition_route(schedule_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.progression_dashboard'))

    sched = SemesterTransitionSchedule.query.get_or_404(schedule_id)
    if not _check_program_hod_scope(sched.program):
        abort(403)

    sched.is_approved = True
    sched.approved_by_id = current_user.id
    sched.approved_at = datetime.utcnow()
    if sched.status == 'PAUSED':
        sched.status = 'SCHEDULED'
    db.session.commit()
    flash(f'Transition schedule #{sched.id} approved.', 'success')
    return redirect(url_for('hod.progression_dashboard'))


@hod_bp.route('/progression-dashboard/<int:schedule_id>/pause', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def pause_transition_route(schedule_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.progression_dashboard'))

    sched = SemesterTransitionSchedule.query.get_or_404(schedule_id)
    if not _check_program_hod_scope(sched.program):
        abort(403)

    if sched.status == 'COMPLETED':
        flash('Completed transitions cannot be paused.', 'warning')
    elif sched.status == 'PAUSED':
        sched.status = 'SCHEDULED'
        db.session.commit()
        flash(f'Transition schedule #{sched.id} resumed.', 'success')
    else:
        sched.status = 'PAUSED'
        db.session.commit()
        flash(f'Transition schedule #{sched.id} paused.', 'info')
    return redirect(url_for('hod.progression_dashboard'))


@hod_bp.route('/progression-dashboard/<int:schedule_id>/execute', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def execute_transition_route(schedule_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.progression_dashboard'))

    sched = SemesterTransitionSchedule.query.get_or_404(schedule_id)
    if not _check_program_hod_scope(sched.program):
        abort(403)

    success, msg, _ = execute_semester_transition(sched.id, actor_id=current_user.id, force_manual=True)
    flash(msg, 'success' if success else 'error')
    return redirect(url_for('hod.progression_dashboard'))


@hod_bp.route('/progression-dashboard/exceptions/<int:exc_id>/resolve', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def resolve_exception_route(exc_id):
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.progression_dashboard'))

    exc = ProgressionException.query.get_or_404(exc_id)
    if not _check_program_hod_scope(exc.schedule.program):
        abort(403)

    decision = request.form.get('decision', '').strip()
    notes = request.form.get('notes', '').strip()
    target_class_id = request.form.get('target_class_id', type=int)

    success, msg = resolve_progression_exception(
        exception_id=exc.id,
        decision=decision,
        actor_id=current_user.id,
        target_class_id=target_class_id,
        notes=notes,
    )
    flash(msg, 'success' if success else 'error')
    return redirect(url_for('hod.progression_dashboard'))


@hod_bp.route('/progression-dashboard/run-scheduler-now', methods=['POST'])
@login_required
@role_required('hod', 'admin')
def run_scheduler_now_route():
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('hod.progression_dashboard'))

    job_id = run_due_semester_transitions(current_app._get_current_object())
    flash(f'Scheduler run #{job_id} completed.', 'success')
    return redirect(url_for('hod.progression_dashboard'))






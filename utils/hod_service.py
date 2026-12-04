"""
HOD Command Center Service Layer.
Enforces strict departmental scoping, transactional faculty assignments,
dynamic metrics derivation, and server-side parameterized student searching.
"""

from extensions import db
from models import (
    Department, Class, Subject, Student, User, AttendanceRecord,
    ApprovalRequest, PendingStudent, AuditLog, Notification,
    ClassTeacherAssignment, SubjectTeacherAssignment
)
from datetime import datetime
from sqlalchemy import or_, and_, func

def get_hod_department(user):
    """
    Returns the single Department entity authorized for the given HOD/admin.
    Enforces strict scoping without cross-department fallback for HODs.
    """
    if not user or not user.is_authenticated:
        return None

    user_role = (user.role or '').lower()
    dept_name = (user.department or '').strip()

    if user_role == 'admin':
        # Admin can view any department; default to department matching user or first available
        if dept_name:
            dept = Department.query.filter(
                or_(
                    func.lower(Department.name) == dept_name.lower(),
                    func.lower(Department.code) == dept_name.lower()
                )
            ).first()
            if dept:
                return dept
        return Department.query.order_by(Department.id.asc()).first()

    if user_role == 'hod':
        if not dept_name:
            return None
        return Department.query.filter(
            or_(
                func.lower(Department.name) == dept_name.lower(),
                func.lower(Department.code) == dept_name.lower()
            )
        ).first()

    return None

def get_hod_dept_ids(user):
    """Returns list of department IDs authorized for this user."""
    dept = get_hod_department(user)
    return [dept.id] if dept else []

def is_class_in_hod_scope(target_class, user):
    """Verifies that a class belongs to the user's authorized department."""
    if not target_class:
        return False
    class_obj = Class.query.get(target_class) if isinstance(target_class, int) else target_class
    if not class_obj:
        return False
    authorized_ids = get_hod_dept_ids(user)
    return class_obj.department_id in authorized_ids

def is_subject_in_hod_scope(target_subject, user):
    """Verifies that a subject belongs to a class in the user's authorized department."""
    if not target_subject:
        return False
    subj_obj = Subject.query.get(target_subject) if isinstance(target_subject, int) else target_subject
    if not subj_obj or not subj_obj.class_ref:
        return False
    return is_class_in_hod_scope(subj_obj.class_ref, user)

def is_faculty_in_hod_scope(target_faculty, user):
    """Verifies that a faculty member belongs to the HOD's department."""
    if not target_faculty:
        return False
    faculty_obj = User.query.get(target_faculty) if isinstance(target_faculty, int) else target_faculty
    if not faculty_obj or faculty_obj.role != 'teacher':
        return False
    hod_dept = get_hod_department(user)
    if not hod_dept:
        return False
    fac_dept = (faculty_obj.department or '').strip().lower()
    return fac_dept == hod_dept.name.lower() or fac_dept == hod_dept.code.lower()

def is_student_in_hod_scope(target_student, user):
    """Verifies that a student belongs to the HOD's authorized department."""
    if not target_student:
        return False
    st_obj = Student.query.get(target_student) if isinstance(target_student, int) else target_student
    if not st_obj:
        return False
    hod_dept = get_hod_department(user)
    if not hod_dept:
        return False
    if getattr(st_obj, 'department_id', None) and st_obj.department_id == hod_dept.id:
        return True
    if st_obj.class_ref:
        return is_class_in_hod_scope(st_obj.class_ref, user)
    # If unassigned to a class, check branch against department code/name
    br = (st_obj.branch or '').strip().lower()
    return br in hod_dept.code.lower() or br in hod_dept.name.lower()

def get_department_stats(dept, user=None):
    """
    Computes comprehensive, dynamic metrics strictly scoped to the given department.
    All data is derived from actual persisted records in the database.
    """
    if not dept:
        return {
            'total_classes': 0,
            'active_classes': 0,
            'distinct_academic_years': [],
            'academic_years_count': 0,
            'divisions_count': 0,
            'enrolled_students': 0,
            'total_faculty': 0,
            'assigned_faculty_count': 0,
            'unassigned_faculty_count': 0,
            'classes_missing_class_teacher': 0,
            'classes_with_class_teacher': 0,
            'total_subjects': 0,
            'assigned_subjects_count': 0,
            'unassigned_subjects_count': 0,
            'subject_coverage_pct': 0.0,
            'pending_student_verifications': 0,
            'pending_approvals_count': 0,
            'trained_students': 0,
            'training_students': 0,
            'not_trained_students': 0,
            'training_pct': 0.0
        }

    dept_id = dept.id
    dept_name = dept.name

    # Classes in department
    classes = Class.query.filter_by(department_id=dept_id).all()
    class_ids = [c.id for c in classes]
    active_classes = [c for c in classes if getattr(c, 'is_active', True)]
    active_class_ids = [c.id for c in active_classes]

    # Academic years & divisions
    years_set = sorted(list({c.year for c in classes if c.year is not None}))
    divisions_count = len(classes)

    # Students
    enrolled_students = Student.query.filter(Student.class_id.in_(class_ids or [0])).count()

    # Faculty in department
    teachers = User.query.filter(
        User.role == 'teacher',
        or_(
            func.lower(User.department) == dept_name.lower(),
            func.lower(User.department) == dept.code.lower()
        )
    ).all()
    total_faculty = len(teachers)
    teacher_ids = [t.id for t in teachers]

    # Active class teacher assignments
    active_cta = ClassTeacherAssignment.query.filter(
        ClassTeacherAssignment.class_id.in_(active_class_ids or [0]),
        ClassTeacherAssignment.is_active == True
    ).all()
    classes_with_ct_ids = {a.class_id for a in active_cta}
    classes_with_class_teacher = len(classes_with_ct_ids)
    classes_missing_class_teacher = max(0, len(active_classes) - classes_with_class_teacher)

    # Active subject teacher assignments
    subjects = Subject.query.filter(Subject.class_id.in_(class_ids or [0])).all()
    total_subjects = len(subjects)
    subj_ids = [s.id for s in subjects]

    active_sta = SubjectTeacherAssignment.query.filter(
        SubjectTeacherAssignment.subject_id.in_(subj_ids or [0]),
        SubjectTeacherAssignment.is_active == True
    ).all()
    assigned_subj_ids = {a.subject_id for a in active_sta}
    # Include legacy subjects where subject.teacher_id is populated
    for s in subjects:
        if s.teacher_id:
            assigned_subj_ids.add(s.id)

    assigned_subjects_count = len(assigned_subj_ids)
    unassigned_subjects_count = max(0, total_subjects - assigned_subjects_count)
    subject_coverage_pct = round((assigned_subjects_count / total_subjects * 100), 1) if total_subjects else 0.0

    # Assigned faculty count (faculty with at least one active assignment)
    assigned_faculty_ids = {a.teacher_id for a in active_cta} | {a.teacher_id for a in active_sta}
    for s in subjects:
        if s.teacher_id:
            assigned_faculty_ids.add(s.teacher_id)
    dept_assigned_faculty = [tid for tid in assigned_faculty_ids if tid in teacher_ids]
    assigned_faculty_count = len(dept_assigned_faculty)
    unassigned_faculty_count = max(0, total_faculty - assigned_faculty_count)

    # Pending student verification count for this department
    pending_students_count = PendingStudent.query.filter(
        PendingStudent.status == 'pending',
        or_(
            PendingStudent.class_id.in_(class_ids or [0]),
            func.lower(PendingStudent.branch) == dept.code.lower(),
            func.lower(PendingStudent.branch) == dept.name.lower()
        )
    ).count()

    # Pending class/subject approval requests
    pending_approvals_count = ApprovalRequest.query.filter(
        ApprovalRequest.class_id.in_(class_ids or [0]),
        ApprovalRequest.status == 'pending'
    ).count()

    # Biometric Training Status
    trained_count = 0
    training_count = 0
    not_trained_count = 0

    dept_students = Student.query.filter(Student.class_id.in_(class_ids or [0])).all()
    for st in dept_students:
        status = st.status_label
        if status == 'Trained':
            trained_count += 1
        elif status == 'Training':
            training_count += 1
        else:
            not_trained_count += 1

    training_pct = round((trained_count / enrolled_students * 100), 1) if enrolled_students else 0.0

    return {
        'total_classes': len(classes),
        'active_classes': len(active_classes),
        'distinct_academic_years': years_set,
        'academic_years_count': len(years_set),
        'divisions_count': divisions_count,
        'enrolled_students': enrolled_students,
        'total_faculty': total_faculty,
        'assigned_faculty_count': assigned_faculty_count,
        'unassigned_faculty_count': unassigned_faculty_count,
        'classes_missing_class_teacher': classes_missing_class_teacher,
        'classes_with_class_teacher': classes_with_class_teacher,
        'total_subjects': total_subjects,
        'assigned_subjects_count': assigned_subjects_count,
        'unassigned_subjects_count': unassigned_subjects_count,
        'subject_coverage_pct': subject_coverage_pct,
        'pending_student_verifications': pending_students_count,
        'pending_approvals_count': pending_approvals_count,
        'trained_students': trained_count,
        'training_students': training_count,
        'not_trained_students': not_trained_count,
        'training_pct': training_pct
    }

def assign_class_teacher_transaction(class_id, teacher_id, user, academic_year=None):
    """
    Enforces exactly ONE active class teacher per class transactionally.
    Reassignment deactivates prior assignment, retains full history, and writes an audit log.
    """
    cls = Class.query.get(class_id)
    if not cls:
        return False, "Target class was not found in the database."

    if not is_class_in_hod_scope(cls, user):
        return False, "Unauthorized: This class does not belong to your authorized department."

    teacher = User.query.get(teacher_id)
    if not teacher or teacher.role != 'teacher':
        return False, "Selected faculty account is invalid or does not have teacher role."

    if not teacher.is_active_account:
        return False, f"Cannot assign {teacher.name}: Faculty account is currently inactive."

    if not is_faculty_in_hod_scope(teacher, user):
        return False, "Unauthorized: Selected faculty is not a member of your department."

    # Look for existing active assignment
    active_assignment = ClassTeacherAssignment.query.filter_by(
        class_id=cls.id,
        is_active=True
    ).first()

    year_str = academic_year or (str(cls.year) if cls.year else '1')
    prev_teacher_name = None

    try:
        if active_assignment:
            if active_assignment.teacher_id == teacher.id:
                return True, f"{teacher.name} is already the active Class Teacher for {cls.full_name}."
            prev_teacher_name = active_assignment.teacher.name if active_assignment.teacher else f"ID {active_assignment.teacher_id}"
            active_assignment.is_active = False
            active_assignment.ended_at = datetime.utcnow()

        new_assignment = ClassTeacherAssignment(
            class_id=cls.id,
            teacher_id=teacher.id,
            academic_year=year_str,
            is_active=True,
            assigned_at=datetime.utcnow(),
            assigned_by_id=user.id
        )
        db.session.add(new_assignment)

        # Audit log
        desc = (
            f"Reassigned Class Teacher for {cls.full_name} from {prev_teacher_name} to {teacher.name} ({teacher.employee_id or 'N/A'})."
            if prev_teacher_name else
            f"Assigned {teacher.name} ({teacher.employee_id or 'N/A'}) as Class Teacher for {cls.full_name}."
        )
        log = AuditLog(
            user_id=user.id,
            username=user.username,
            action='assign_class_teacher',
            description=desc
        )
        db.session.add(log)

        # Notify the assigned faculty member of their Class Teacher appointment
        notif = Notification(
            user_id=teacher.id,
            title="Class Teacher Appointment",
            message=f"You have been appointed as Class Teacher for {cls.full_name} by HOD {user.name}. You are now empowered to allot subject-wise faculty to this class.",
            category="success",
            link_url=f"/teacher/class-allotments/{cls.id}"
        )
        db.session.add(notif)
        db.session.commit()

        msg = f"Successfully assigned {teacher.name} as Class Teacher for {cls.full_name}."
        if prev_teacher_name:
            msg += f" (Replaced prior assignment for {prev_teacher_name})."
        return True, msg

    except Exception as e:
        db.session.rollback()
        return False, f"Database transaction failed: {str(e)}"

def deactivate_class_teacher_transaction(assignment_id, user):
    """Safely deactivates an active class teacher assignment."""
    assignment = ClassTeacherAssignment.query.get(assignment_id)
    if not assignment:
        return False, "Assignment record not found."

    if not is_class_in_hod_scope(assignment.class_ref, user):
        return False, "Unauthorized: You do not have permission to modify this class."

    if not assignment.is_active:
        return True, "Assignment is already deactivated."

    try:
        assignment.is_active = False
        assignment.ended_at = datetime.utcnow()

        teacher_name = assignment.teacher.name if assignment.teacher else 'Faculty'
        cls_name = assignment.class_ref.full_name if assignment.class_ref else 'Class'

        log = AuditLog(
            user_id=user.id,
            username=user.username,
            action='deactivate_class_teacher',
            description=f"Deactivated {teacher_name} as Class Teacher for {cls_name}."
        )
        db.session.add(log)
        db.session.commit()
        return True, f"Deactivated Class Teacher assignment for {teacher_name}."
    except Exception as e:
        db.session.rollback()
        return False, f"Database transaction failed: {str(e)}"

def assign_subject_teacher_transaction(subject_id, teacher_id, user, academic_year=None):
    """
    Assigns an eligible faculty member as a subject teacher for a class and subject.
    Supports multiple teachers per subject while preventing duplicate active assignments.
    """
    subject = Subject.query.get(subject_id)
    if not subject:
        return False, "Subject not found in database."

    if not is_subject_in_hod_scope(subject, user):
        return False, "Unauthorized: Subject does not belong to your authorized department."

    teacher = User.query.get(teacher_id)
    if not teacher or teacher.role != 'teacher':
        return False, "Selected faculty account is invalid or does not have teacher role."

    if not teacher.is_active_account:
        return False, f"Cannot assign {teacher.name}: Faculty account is currently inactive."

    if not is_faculty_in_hod_scope(teacher, user):
        return False, "Unauthorized: Selected faculty is not a member of your department."

    # Duplicate active assignment check
    existing = SubjectTeacherAssignment.query.filter_by(
        subject_id=subject.id,
        teacher_id=teacher.id,
        class_id=subject.class_id,
        is_active=True
    ).first()

    if existing:
        return False, f"{teacher.name} is already actively assigned to {subject.name} for this division."

    year_str = academic_year or (str(subject.class_ref.year) if subject.class_ref and subject.class_ref.year else '1')

    try:
        new_assignment = SubjectTeacherAssignment(
            subject_id=subject.id,
            teacher_id=teacher.id,
            class_id=subject.class_id,
            academic_year=year_str,
            is_active=True,
            assigned_at=datetime.utcnow(),
            assigned_by_id=user.id
        )
        db.session.add(new_assignment)

        # Synchronize legacy subject.teacher_id if unset or prior is inactive
        if not subject.teacher_id:
            subject.teacher_id = teacher.id

        cls_name = subject.class_ref.full_name if subject.class_ref else 'Class'
        log = AuditLog(
            user_id=user.id,
            username=user.username,
            action='assign_subject_teacher',
            description=f"Assigned {teacher.name} to teach {subject.name} ({subject.code or 'N/A'}) for {cls_name}."
        )
        db.session.add(log)
        db.session.commit()
        return True, f"Successfully assigned {teacher.name} to {subject.name} for {cls_name}."
    except Exception as e:
        db.session.rollback()
        return False, f"Database transaction failed: {str(e)}"

def deactivate_subject_teacher_transaction(assignment_id, user):
    """Safely deactivates a subject teacher assignment."""
    assignment = SubjectTeacherAssignment.query.get(assignment_id)
    if not assignment:
        return False, "Assignment record not found."

    if not is_subject_in_hod_scope(assignment.subject, user):
        return False, "Unauthorized: You do not have permission to modify this subject assignment."

    if not assignment.is_active:
        return True, "Assignment is already deactivated."

    try:
        assignment.is_active = False
        assignment.ended_at = datetime.utcnow()

        # Update legacy subject.teacher_id if needed
        subj = assignment.subject
        if subj and subj.teacher_id == assignment.teacher_id:
            remaining_active = SubjectTeacherAssignment.query.filter(
                SubjectTeacherAssignment.subject_id == subj.id,
                SubjectTeacherAssignment.is_active == True,
                SubjectTeacherAssignment.id != assignment.id
            ).first()
            subj.teacher_id = remaining_active.teacher_id if remaining_active else None

        teacher_name = assignment.teacher.name if assignment.teacher else 'Faculty'
        subj_name = assignment.subject.name if assignment.subject else 'Subject'
        cls_name = assignment.class_ref.full_name if assignment.class_ref else 'Class'

        log = AuditLog(
            user_id=user.id,
            username=user.username,
            action='deactivate_subject_teacher',
            description=f"Deactivated {teacher_name} from {subj_name} for {cls_name}."
        )
        db.session.add(log)
        db.session.commit()
        return True, f"Deactivated assignment of {teacher_name} for {subj_name}."
    except Exception as e:
        db.session.rollback()
        return False, f"Database transaction failed: {str(e)}"

def search_students_scoped(dept_id=None, query_str=None, academic_year=None, class_id=None, branch=None, training_status=None, page=1, per_page=20):
    """
    Performs server-side parameterized student search.
    If dept_id is provided, scopes strictly to that department.
    If dept_id is None, searches across all departments/branches and supports branch filtering.
    Returns (pagination_obj, total_count).
    """
    q = Student.query.join(Class, Student.class_id == Class.id)

    if dept_id:
        classes = Class.query.filter_by(department_id=dept_id).all()
        class_ids = [c.id for c in classes]
        if not class_ids:
            return None, 0
        q = q.filter(
            or_(
                Student.department_id == dept_id,
                Student.class_id.in_(class_ids)
            )
        )

    if query_str and query_str.strip():
        term = f"%{query_str.strip().lower()}%"
        q = q.filter(
            or_(
                func.lower(Student.name).like(term),
                func.lower(Student.roll_number).like(term),
                func.lower(Student.student_id).like(term),
                func.lower(Student.registration_number).like(term),
                func.lower(Student.email).like(term)
            )
        )

    if academic_year:
        try:
            yr = int(academic_year)
            q = q.filter(Class.year == yr)
        except ValueError:
            pass

    if class_id:
        try:
            cid = int(class_id)
            q = q.filter(Student.class_id == cid)
        except ValueError:
            pass

    if branch and branch.strip():
        b_raw = branch.strip()
        b_low = b_raw.lower()
        dept_obj = Department.query.filter(
            or_(
                func.lower(Department.code) == b_low,
                func.lower(Department.name) == b_low
            )
        ).first()
        if dept_obj:
            branch_aliases = [dept_obj.code.lower(), dept_obj.name.lower()]
            if dept_obj.code.lower() in ('coe', 'cse', 'comp'):
                branch_aliases.extend(['coe', 'cse', 'comp', 'computer', 'computer engineering', 'computer science'])
            q = q.filter(
                or_(
                    Student.department_id == dept_obj.id,
                    Class.department_id == dept_obj.id,
                    func.lower(Student.branch).in_(branch_aliases)
                )
            )
        else:
            q = q.filter(func.lower(Student.branch) == b_low)

    if training_status and training_status.strip():
        ts = training_status.strip()
        if ts == 'Trained':
            q = q.filter(
                or_(
                    Student.training_status == 'Trained',
                    Student.face_encoding.isnot(None)
                )
            )
        elif ts == 'Training':
            q = q.filter(Student.training_status == 'Training')
        elif ts == 'Not Trained':
            q = q.filter(
                or_(
                    Student.training_status == 'Not Trained',
                    Student.training_status.is_(None)
                ),
                or_(
                    Student.face_encoding.is_(None),
                    Student.face_encoding == '',
                    Student.face_encoding == '[]'
                )
            )

    # Order alphabetically by Name then Roll Number
    q = q.order_by(func.lower(Student.name).asc(), Student.roll_number.asc())

    total_count = q.count()
    pagination = q.paginate(page=page, per_page=per_page, error_out=False)
    return pagination, total_count


# =====================================================================
# CLASS TEACHER SUBJECT FACULTY ALLOTMENT SERVICE
# =====================================================================

def assign_subject_faculty_by_class_teacher(subject_id, teacher_id, class_teacher_user, academic_year=None):
    """
    Enforces Class Teacher authority to allot subject-wise faculty to their designated class.
    Validates that class_teacher_user is the active Class Teacher for subject.class_id (or admin).
    Deactivates prior active assignment for the subject in that class, assigns the new faculty,
    records an audit log, and notifies the allotted faculty member.
    """
    subject = Subject.query.get(subject_id)
    if not subject:
        return False, "Target subject was not found."

    cls = subject.class_ref
    if not cls:
        return False, "Subject is not associated with any valid class."

    # Authorization check: must be active Class Teacher for this class (or admin/hod)
    is_authorized = False
    if class_teacher_user.role in ('admin', 'hod'):
        is_authorized = True
    else:
        active_cta = ClassTeacherAssignment.query.filter_by(
            class_id=cls.id,
            teacher_id=class_teacher_user.id,
            is_active=True
        ).first()
        if active_cta:
            is_authorized = True

    if not is_authorized:
        return False, f"Unauthorized: Only the designated Class Teacher for {cls.full_name} can allot faculty to its subjects."

    target_teacher = User.query.get(teacher_id)
    if not target_teacher or target_teacher.role != 'teacher':
        return False, "Selected faculty member is invalid or does not have teacher role."

    if not target_teacher.is_active_account:
        return False, f"Cannot allot {target_teacher.name}: Faculty account is currently inactive."

    # Check if target_teacher is already actively assigned to this subject
    existing_same = SubjectTeacherAssignment.query.filter_by(
        subject_id=subject.id,
        teacher_id=target_teacher.id,
        class_id=cls.id,
        is_active=True
    ).first()
    if existing_same:
        return False, f"{target_teacher.name} is already actively allotted to teach {subject.name} for {cls.full_name}."

    year_str = academic_year or (str(cls.year) if cls.year else '1')
    prev_teacher_name = None

    try:
        # Deactivate prior active assignments for this subject
        prior_assignments = SubjectTeacherAssignment.query.filter_by(
            subject_id=subject.id,
            class_id=cls.id,
            is_active=True
        ).all()
        for pa in prior_assignments:
            prev_teacher_name = pa.teacher.name if pa.teacher else f"Faculty ID {pa.teacher_id}"
            pa.is_active = False
            pa.ended_at = datetime.utcnow()

        new_assignment = SubjectTeacherAssignment(
            subject_id=subject.id,
            teacher_id=target_teacher.id,
            class_id=cls.id,
            academic_year=year_str,
            is_active=True,
            assigned_at=datetime.utcnow(),
            assigned_by_id=class_teacher_user.id
        )
        db.session.add(new_assignment)

        # Synchronize subject.teacher_id
        subject.teacher_id = target_teacher.id

        # Audit log
        desc = (
            f"Class Teacher {class_teacher_user.name} reallotted {subject.name} ({subject.code or 'N/A'}) for {cls.full_name} from {prev_teacher_name} to {target_teacher.name} ({target_teacher.employee_id or 'N/A'})."
            if prev_teacher_name else
            f"Class Teacher {class_teacher_user.name} allotted {target_teacher.name} ({target_teacher.employee_id or 'N/A'}) to teach {subject.name} ({subject.code or 'N/A'}) for {cls.full_name}."
        )
        log = AuditLog(
            user_id=class_teacher_user.id,
            username=class_teacher_user.username,
            action='class_teacher_allot_faculty',
            description=desc
        )
        db.session.add(log)

        # In-app notification for the newly allotted faculty
        notif = Notification(
            user_id=target_teacher.id,
            title="Subject Teaching Allotment",
            message=f"You have been allotted to teach {subject.name} for {cls.full_name} by Class Teacher {class_teacher_user.name}.",
            category="info",
            link_url=f"/teacher/classes/{subject.id}"
        )
        db.session.add(notif)

        db.session.commit()

        msg = f"Successfully allotted {target_teacher.name} to teach {subject.name} for {cls.full_name}."
        if prev_teacher_name:
            msg += f" (Replaced prior assignment for {prev_teacher_name})."
        return True, msg

    except Exception as e:
        db.session.rollback()
        return False, f"Database transaction failed: {str(e)}"


def deactivate_subject_faculty_by_class_teacher(assignment_id, class_teacher_user):
    """
    Allows a designated Class Teacher to deactivate a subject faculty allotment for their class.
    """
    assignment = SubjectTeacherAssignment.query.get(assignment_id)
    if not assignment:
        return False, "Subject allotment record not found."

    cls = assignment.class_ref
    if not cls:
        return False, "Associated class not found."

    # Authorization check
    is_authorized = False
    if class_teacher_user.role in ('admin', 'hod'):
        is_authorized = True
    else:
        active_cta = ClassTeacherAssignment.query.filter_by(
            class_id=cls.id,
            teacher_id=class_teacher_user.id,
            is_active=True
        ).first()
        if active_cta:
            is_authorized = True

    if not is_authorized:
        return False, f"Unauthorized: You are not the active Class Teacher for {cls.full_name}."

    if not assignment.is_active:
        return True, "Allotment is already deactivated."

    try:
        assignment.is_active = False
        assignment.ended_at = datetime.utcnow()

        # Update subject.teacher_id if matching
        if assignment.subject and assignment.subject.teacher_id == assignment.teacher_id:
            other_active = SubjectTeacherAssignment.query.filter_by(
                subject_id=assignment.subject_id,
                class_id=cls.id,
                is_active=True
            ).first()
            assignment.subject.teacher_id = other_active.teacher_id if other_active else None

        teacher_name = assignment.teacher.name if assignment.teacher else 'Faculty'
        subj_name = assignment.subject.name if assignment.subject else 'Subject'

        log = AuditLog(
            user_id=class_teacher_user.id,
            username=class_teacher_user.username,
            action='class_teacher_deactivate_faculty',
            description=f"Class Teacher {class_teacher_user.name} removed allotment of {teacher_name} for {subj_name} in {cls.full_name}."
        )
        db.session.add(log)
        db.session.commit()
        return True, f"Deactivated allotment of {teacher_name} for {subj_name}."

    except Exception as e:
        db.session.rollback()
        return False, f"Database transaction failed: {str(e)}"

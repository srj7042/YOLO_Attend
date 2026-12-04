from extensions import db
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime
import json

class User(UserMixin, db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # 'admin', 'director', 'hod', 'teacher', 'student'
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True)
    department = db.Column(db.String(100))
    employee_id = db.Column(db.String(50), unique=True)
    designation = db.Column(db.String(100), default='Faculty')
    avatar_initials = db.Column(db.String(4))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    is_active_account = db.Column(db.Boolean, default=True)

    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=True)
    student_profile = db.relationship('Student', backref='user_account', foreign_keys=[student_id])
    approval_requests = db.relationship('ApprovalRequest', backref='teacher', lazy=True, cascade="all, delete-orphan", foreign_keys='ApprovalRequest.teacher_id')
    custom_permissions = db.relationship('UserPermission', backref='user', lazy=True, cascade="all, delete-orphan")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password, method='pbkdf2:sha256')

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def get_initials(self):
        parts = self.name.split()
        return ''.join(p[0].upper() for p in parts[:2])

    @property
    def display_designation(self):
        if self.designation and self.designation.strip():
            return self.designation.strip()
        if self.role == 'hod':
            return 'Head of Department'
        elif self.role == 'director':
            return 'Director'
        elif self.role == 'admin':
            return 'Administrator'
        elif self.role == 'student':
            return 'Student'
        return 'Assistant Professor'

    @property
    def workload_summary(self):
        """Derives workload statistics strictly from persisted assignments and attendance."""
        active_cta = [a for a in getattr(self, 'class_teacher_assignments', []) if a.is_active]
        active_sta = [a for a in getattr(self, 'subject_teacher_assignments', []) if a.is_active]

        # In case legacy subject.teacher_id is set but not yet in STA
        sta_subjs = {a.subject_id for a in active_sta}
        legacy_subjs = [s for s in getattr(self, 'subjects', []) if s.id not in sta_subjs]

        total_subjects = len(active_sta) + len(legacy_subjs)
        class_ids = {a.class_id for a in active_sta} | {s.class_id for s in legacy_subjs} | {a.class_id for a in active_cta}

        ct_classes = [a.class_ref.full_name for a in active_cta if a.class_ref]
        subj_names = [a.subject.name for a in active_sta if a.subject] + [s.name for s in legacy_subjs]

        # Attendance count
        from models import AttendanceRecord
        total_sessions = AttendanceRecord.query.filter_by(marked_by=self.id).count() if self.id else 0

        return {
            'is_class_teacher': len(active_cta) > 0,
            'class_teacher_count': len(active_cta),
            'class_teacher_classes': ct_classes,
            'active_subjects_count': total_subjects,
            'active_subject_names': list(dict.fromkeys(subj_names)),
            'distinct_classes_count': len(class_ids),
            'attendance_sessions_count': total_sessions
        }

    @property
    def is_class_teacher(self):
        active_cta = [a for a in getattr(self, 'class_teacher_assignments', []) if a.is_active]
        return len(active_cta) > 0

    @property
    def active_class_teacher_classes(self):
        return [a.class_ref for a in getattr(self, 'class_teacher_assignments', []) if a.is_active and a.class_ref]

    def get_personal_timetable(self, day=None):
        """Returns the teacher's active personal timetable entries ordered by period."""
        from models import TimetableEntry
        q = TimetableEntry.query.filter_by(teacher_id=self.id, is_active=True)
        if day:
            q = q.filter_by(day_of_week=day)
        return q.order_by(TimetableEntry.period_number.asc(), TimetableEntry.start_time.asc()).all()

    def get_today_timetable(self):
        """Returns the teacher's scheduled timetable entries for the current weekday."""
        day_name = datetime.utcnow().strftime('%A')
        return self.get_personal_timetable(day=day_name)


class Role(db.Model):
    __tablename__ = 'roles'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True, nullable=False)  # 'admin', 'director', 'hod', 'teacher', 'student'
    description = db.Column(db.String(255))
    role_permissions = db.relationship('RolePermission', backref='role', lazy=True, cascade="all, delete-orphan")


class Permission(db.Model):
    __tablename__ = 'permissions'
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(100), unique=True, nullable=False)  # e.g. 'view_dashboard'
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.String(255))


class RolePermission(db.Model):
    __tablename__ = 'role_permissions'
    id = db.Column(db.Integer, primary_key=True)
    role_id = db.Column(db.Integer, db.ForeignKey('roles.id'), nullable=False)
    permission_id = db.Column(db.Integer, db.ForeignKey('permissions.id'), nullable=False)
    permission = db.relationship('Permission', backref=db.backref('role_permissions', cascade="all, delete-orphan"))


class UserPermission(db.Model):
    __tablename__ = 'user_permissions'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    permission_id = db.Column(db.Integer, db.ForeignKey('permissions.id'), nullable=False)
    is_granted = db.Column(db.Boolean, default=True)
    permission = db.relationship('Permission')


class AuditLog(db.Model):
    __tablename__ = 'audit_logs'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    username = db.Column(db.String(80))
    action = db.Column(db.String(100), nullable=False)
    ip_address = db.Column(db.String(45))
    description = db.Column(db.Text)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', foreign_keys=[user_id])



class Institution(db.Model):
    __tablename__ = 'institutions'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), unique=True, nullable=False)
    code = db.Column(db.String(30), unique=True, nullable=False)
    address = db.Column(db.String(255), nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Department(db.Model):
    __tablename__ = 'departments'
    id = db.Column(db.Integer, primary_key=True)
    institution_id = db.Column(db.Integer, db.ForeignKey('institutions.id', ondelete='SET NULL'), nullable=True, index=True)
    name = db.Column(db.String(100), nullable=False)
    code = db.Column(db.String(20), unique=True, nullable=False)
    year = db.Column(db.Integer, default=1)  # Legacy default year
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    institution = db.relationship('Institution', backref=db.backref('departments', lazy=True))
    classes = db.relationship('Class', backref='department', lazy=True, cascade="all, delete-orphan")


class Class(db.Model):
    __tablename__ = 'classes'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    section = db.Column(db.String(10))
    year = db.Column(db.Integer)  # Year of Study (1, 2, 3, 4...)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=False)
    program_id = db.Column(db.Integer, db.ForeignKey('programs.id', ondelete='SET NULL'), nullable=True, index=True)
    cohort_id = db.Column(db.Integer, db.ForeignKey('admission_cohorts.id', ondelete='SET NULL'), nullable=True, index=True)
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='SET NULL'), nullable=True, index=True)
    program_semester_id = db.Column(db.Integer, db.ForeignKey('program_semesters.id', ondelete='SET NULL'), nullable=True, index=True)
    semester_number = db.Column(db.Integer, nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    program = db.relationship('Program', foreign_keys=[program_id])
    cohort = db.relationship('AdmissionCohort', foreign_keys=[cohort_id])
    academic_year_ref = db.relationship('AcademicYear', foreign_keys=[academic_year_id])
    program_semester = db.relationship('ProgramSemester', foreign_keys=[program_semester_id])

    students = db.relationship('Student', backref='class_ref', lazy=True, cascade="all, delete-orphan")
    subjects = db.relationship('Subject', backref='class_ref', lazy=True, cascade="all, delete-orphan")
    teacher_assignments = db.relationship('ClassTeacherAssignment', backref='class_ref', lazy=True, cascade="all, delete-orphan")
    subject_assignments = db.relationship('SubjectTeacherAssignment', backref='class_ref', lazy=True, cascade="all, delete-orphan")

    @property
    def full_name(self):
        return f"{self.name} - {self.section}" if self.section else self.name

    @property
    def current_class_teacher(self):
        assignment = ClassTeacherAssignment.query.filter_by(class_id=self.id, is_active=True).first()
        return assignment.teacher if assignment else None

    @property
    def current_class_teacher_assignment(self):
        return ClassTeacherAssignment.query.filter_by(class_id=self.id, is_active=True).first()

    @property
    def active_subject_teachers(self):
        assignments = SubjectTeacherAssignment.query.filter_by(class_id=self.id, is_active=True).all()
        teachers = []
        seen = set()
        for a in assignments:
            if a.teacher and a.teacher.id not in seen:
                seen.add(a.teacher.id)
                teachers.append(a.teacher)
        for s in self.subjects:
            if s.teacher and s.teacher.id not in seen:
                seen.add(s.teacher.id)
                teachers.append(s.teacher)
        return teachers

    @property
    def active_subject_assignments(self):
        return SubjectTeacherAssignment.query.filter_by(class_id=self.id, is_active=True).all()


class Subject(db.Model):
    __tablename__ = 'subjects'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    code = db.Column(db.String(30))
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    credits = db.Column(db.Integer, default=4)
    subject_type = db.Column(db.String(30), default='Theory')  # 'Theory', 'Practical', 'Elective'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    teacher = db.relationship('User', backref='subjects', foreign_keys=[teacher_id])
    attendance_records = db.relationship('AttendanceRecord', backref='subject', lazy=True, cascade="all, delete-orphan")
    teacher_assignments = db.relationship('SubjectTeacherAssignment', backref='subject', lazy=True, cascade="all, delete-orphan")

    @property
    def active_teachers(self):
        assignments = SubjectTeacherAssignment.query.filter_by(subject_id=self.id, is_active=True).all()
        teachers = [a.teacher for a in assignments if a.teacher]
        if not teachers and self.teacher:
            teachers = [self.teacher]
        return teachers

    @property
    def is_assigned(self):
        return len(self.active_teachers) > 0

    @property
    def active_assignment(self):
        return SubjectTeacherAssignment.query.filter_by(subject_id=self.id, is_active=True).first()


class ClassTeacherAssignment(db.Model):
    __tablename__ = 'class_teacher_assignments'
    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='CASCADE'), nullable=False, index=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    academic_year = db.Column(db.String(20), nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    assigned_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    assigned_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    ended_at = db.Column(db.DateTime, nullable=True)

    teacher = db.relationship('User', foreign_keys=[teacher_id], backref='class_teacher_assignments')
    assigned_by = db.relationship('User', foreign_keys=[assigned_by_id])

    __table_args__ = (
        db.Index('idx_cta_class_active', 'class_id', 'is_active'),
        db.Index('idx_cta_teacher_active', 'teacher_id', 'is_active'),
    )


class SubjectTeacherAssignment(db.Model):
    __tablename__ = 'subject_teacher_assignments'
    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='CASCADE'), nullable=False, index=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='CASCADE'), nullable=False, index=True)
    academic_year = db.Column(db.String(20), nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    assigned_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    assigned_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    ended_at = db.Column(db.DateTime, nullable=True)

    teacher = db.relationship('User', foreign_keys=[teacher_id], backref='subject_teacher_assignments')
    assigned_by = db.relationship('User', foreign_keys=[assigned_by_id])

    __table_args__ = (
        db.Index('idx_sta_subject_active', 'subject_id', 'is_active'),
        db.Index('idx_sta_teacher_active', 'teacher_id', 'is_active'),
        db.Index('idx_sta_class_active', 'class_id', 'is_active'),
    )


class Student(db.Model):
    __tablename__ = 'students'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.String(30), unique=True, nullable=False) # Registration Number (e.g. ACSE00001)
    registration_number = db.Column(db.String(30), unique=True)
    roll_number = db.Column(db.String(20))
    name = db.Column(db.String(120), nullable=False)
    branch = db.Column(db.String(50)) # 'AIML', 'Computer', 'IT'
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id'), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id', ondelete='SET NULL'), nullable=True, index=True)
    cohort_id = db.Column(db.Integer, db.ForeignKey('admission_cohorts.id', ondelete='SET NULL'), nullable=True, index=True)
    email = db.Column(db.String(120), unique=True)
    phone = db.Column(db.String(20), unique=True)
    address = db.Column(db.String(250))  # Full address field (City, State)
    face_encoding = db.Column(db.Text)  # JSON list of embeddings
    photo_count = db.Column(db.Integer, default=0)
    training_status = db.Column(db.String(30), default='Not Trained')  # 'Not Trained', 'Training', 'Trained'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    department = db.relationship('Department', foreign_keys=[department_id], backref=db.backref('students', lazy=True))
    attendance_records = db.relationship('AttendanceRecord', backref='student', lazy=True, cascade="all, delete-orphan")
    training_images = db.relationship('StudentTrainingImage', backref='student', lazy=True, cascade="all, delete-orphan")

    @property
    def effective_department(self):
        if self.department:
            return self.department
        if self.class_ref and self.class_ref.department:
            return self.class_ref.department
        return None

    @property
    def effective_department_name(self):
        dept = self.effective_department
        return dept.name if dept else (self.branch or 'General')

    @property
    def department_code(self):
        dept = self.effective_department
        return dept.code if dept else (self.branch or 'GEN')

    def set_encoding(self, encodings_list):
        """Cleanly serialize a list of biometric embedding vectors into JSON string."""
        if not encodings_list:
            self.face_encoding = None
            return

        clean_list = []
        for vec in encodings_list:
            if hasattr(vec, 'tolist'):
                clean_list.append([float(x) for x in vec.tolist()])
            elif isinstance(vec, (list, tuple)):
                clean_list.append([float(x) for x in vec])
            else:
                clean_list.append(vec)
        self.face_encoding = json.dumps(clean_list)

    def get_encoding(self):
        """Safely deserialize face encodings JSON from database into Python list."""
        if not self.face_encoding:
            return []
        try:
            data = json.loads(self.face_encoding)
            if isinstance(data, list):
                return data
            return []
        except Exception as e:
            print(f"[WARN] Error decoding face_encoding for student {self.id}: {e}")
            return []

    @property
    def has_embeddings(self):
        """Check if student actually has valid biometric face vectors stored."""
        enc = self.get_encoding()
        return bool(enc and len(enc) > 0)

    @property
    def has_face_data(self):
        """Alias for has_embeddings to ensure backward compatibility."""
        return self.has_embeddings

    @property
    def status_label(self):
        """Return canonical training status based on actual stored embeddings."""
        if self.has_embeddings:
            return 'Trained'
        if self.training_status == 'Training':
            return 'Training'
        return 'Not Trained'

    @property
    def department_name(self):
        if self.class_ref and self.class_ref.department:
            return self.class_ref.department.name
        return self.branch or 'General'

    @property
    def class_name(self):
        if self.class_ref:
            return self.class_ref.full_name
        return 'Unassigned'

    @property
    def image_count(self):
        if self.training_images:
            return len(self.training_images)
        return self.photo_count or 0

    @property
    def latest_photo_submission(self):
        from models import PhotoVerificationRequest
        return PhotoVerificationRequest.query.filter_by(student_id=self.id).order_by(PhotoVerificationRequest.id.desc()).first()

    @property
    def photo_verification_status(self):
        sub = self.latest_photo_submission
        return sub.status if sub else 'NOT_SUBMITTED'

    def calculate_attendance_stats(self, subject_id=None):
        """Computes total conducted, attended, percentage, and 75% defaulter flag."""
        from models import AttendanceRecord
        q = AttendanceRecord.query.filter_by(student_id=self.id)
        if subject_id:
            q = q.filter_by(subject_id=subject_id)
        total = q.count()
        if total == 0:
            return {'total': 0, 'attended': 0, 'percentage': 100.0, 'is_defaulter': False}
        attended = q.filter(
            db.or_(
                AttendanceRecord.status == 'present',
                AttendanceRecord.method == 'approved',
                db.and_(AttendanceRecord.remark.isnot(None), AttendanceRecord.status != 'absent')
            )
        ).count()
        pct = round((attended / total) * 100, 1)
        return {
            'total': total,
            'attended': attended,
            'percentage': pct,
            'is_defaulter': pct < 75.0
        }

    @property
    def latest_detention_status(self):
        from models import StudentDetentionStatus
        return StudentDetentionStatus.query.filter_by(student_id=self.id).order_by(StudentDetentionStatus.id.desc()).first()


class StudentTrainingImage(db.Model):
    __tablename__ = 'student_training_images'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    filepath = db.Column(db.String(500), nullable=False)
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow)



class PendingStudent(db.Model):
    __tablename__ = 'pending_students'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(20), unique=True)
    branch = db.Column(db.String(50), nullable=False) # 'AIML', 'Computer', 'IT'
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id'), nullable=True)
    address = db.Column(db.String(250))
    status = db.Column(db.String(20), default='pending') # 'pending', 'verified', 'rejected'
    rejection_reason = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    verified_at = db.Column(db.DateTime)
    verified_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    generated_reg_number = db.Column(db.String(30))
    generated_roll_number = db.Column(db.String(20))

    class_ref = db.relationship('Class', backref='pending_students', lazy=True)
    verifier = db.relationship('User', foreign_keys=[verified_by_id])


def get_branch_prefix(branch_name):
    branch_clean = (branch_name or '').strip().upper()
    if 'AIML' in branch_clean or 'AI' in branch_clean or 'MACHINE' in branch_clean:
        return 'ACSE'
    elif 'COMP' in branch_clean or 'CSE' in branch_clean or 'COE' in branch_clean:
        return 'ACOE'
    elif 'IT' in branch_clean or 'INFO' in branch_clean:
        return 'AIFT'
    return 'ACSE'

def generate_registration_and_roll_number(branch_name, class_id=None):
    """
    Generates branch Registration Number (ACSEXXXXX, ACOEXXXXX, AIFTXXXXX)
    and class sequential Roll Number.
    """
    prefix = get_branch_prefix(branch_name)
    
    # Find existing registration numbers with this prefix across Student & PendingStudent tables
    existing_reg_nums = set()
    
    # From active students
    st_regs = Student.query.filter(
        (Student.registration_number.like(f"{prefix}%")) | (Student.student_id.like(f"{prefix}%"))
    ).all()
    for s in st_regs:
        reg = s.registration_number or s.student_id
        if reg and reg.startswith(prefix):
            existing_reg_nums.add(reg)

    # From pending students
    p_regs = PendingStudent.query.filter(PendingStudent.generated_reg_number.like(f"{prefix}%")).all()
    for p in p_regs:
        if p.generated_reg_number:
            existing_reg_nums.add(p.generated_reg_number)

    # Find highest sequence
    max_seq = 0
    for reg in existing_reg_nums:
        seq_str = reg[len(prefix):]
        if seq_str.isdigit():
            max_seq = max(max_seq, int(seq_str))
            
    next_seq = max_seq + 1
    reg_number = f"{prefix}{next_seq:05d}"
    
    # Roll number generation
    if class_id:
        st_count = Student.query.filter_by(class_id=class_id).count()
        p_count = PendingStudent.query.filter_by(class_id=class_id, status='verified').count()
        roll_number = str(st_count + p_count + 101)
    else:
        tot_count = Student.query.count()
        roll_number = str(tot_count + 101)

    return reg_number, roll_number


class AttendanceRecord(db.Model):
    __tablename__ = 'attendance_records'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    date = db.Column(db.Date, nullable=False)
    time_slot = db.Column(db.String(20))  # e.g. "10:00-11:00"
    status = db.Column(db.String(10), nullable=False)  # 'present' or 'absent'
    marked_by = db.Column(db.Integer, db.ForeignKey('users.id'))
    ai_confidence = db.Column(db.Float)  # confidence score from AI
    method = db.Column(db.String(20)) # 'yolo', 'manual', etc.
    is_manual_override = db.Column(db.Boolean, default=False)
    is_finalized = db.Column(db.Boolean, default=False)
    remark = db.Column(db.String(255), nullable=True)  # Approval reason e.g. 'In hackathon and all', 'OD', etc.
    topic_covered = db.Column(db.String(255), nullable=True)  # CyberVidya lecture topic recorded
    batch_id = db.Column(db.Integer, db.ForeignKey('practical_batches.id', ondelete='SET NULL'), nullable=True, index=True)
    allocation_version = db.Column(db.Integer, nullable=True)
    enrollment_id = db.Column(db.Integer, db.ForeignKey('student_academic_enrollments.id', ondelete='SET NULL'), nullable=True, index=True)
    course_offering_id = db.Column(db.Integer, db.ForeignKey('course_offerings.id', ondelete='SET NULL'), nullable=True, index=True)
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='SET NULL'), nullable=True, index=True)
    semester_number = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    discrepancy_reports = db.relationship('DiscrepancyReport', backref='attendance', lazy=True, cascade="all, delete-orphan")


class PhotoVerificationRequest(db.Model):
    __tablename__ = 'photo_verification_requests'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='CASCADE'), nullable=False, index=True)
    assigned_teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    status = db.Column(db.String(30), default='DRAFT', nullable=False, index=True)
    # Valid statuses: 'DRAFT', 'PENDING_TEACHER', 'RESUBMISSION_REQUIRED', 'TEACHER_APPROVED', 'REJECTED'
    version = db.Column(db.Integer, default=1, nullable=False)
    submitted_at = db.Column(db.DateTime, nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    student = db.relationship('Student', backref=db.backref('photo_verification_requests', cascade="all, delete-orphan", lazy=True))
    class_ref = db.relationship('Class')
    assigned_teacher = db.relationship('User', foreign_keys=[assigned_teacher_id])
    reviewer = db.relationship('User', foreign_keys=[reviewed_by_id])
    images = db.relationship('StudentPhotoSubmissionImage', backref='submission', cascade="all, delete-orphan", lazy='joined', order_by='StudentPhotoSubmissionImage.id.asc()')
    review_history = db.relationship('PhotoReviewHistory', backref='submission', cascade="all, delete-orphan", order_by="desc(PhotoReviewHistory.created_at)")

    @property
    def is_assigned(self):
        return bool(self.assigned_teacher_id or (self.class_ref and self.class_ref.current_class_teacher))

    @property
    def current_teacher(self):
        if self.assigned_teacher:
            return self.assigned_teacher
        if self.class_ref and self.class_ref.current_class_teacher:
            return self.class_ref.current_class_teacher
        return None

    @property
    def latest_feedback(self):
        return self.review_history[0] if self.review_history else None

    @property
    def pending_assignment(self):
        return self.status == 'PENDING_TEACHER' and self.current_teacher is None


class StudentPhotoSubmissionImage(db.Model):
    __tablename__ = 'student_photo_submission_images'
    id = db.Column(db.Integer, primary_key=True)
    submission_id = db.Column(db.Integer, db.ForeignKey('photo_verification_requests.id', ondelete='CASCADE'), nullable=False, index=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    filepath = db.Column(db.String(500), nullable=False)
    thumb_path = db.Column(db.String(500), nullable=True)
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow)
    is_flagged_for_resubmission = db.Column(db.Boolean, default=False)
    flag_reason = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(30), default='PENDING', nullable=False) # 'PENDING', 'APPROVED', 'REJECTED', 'NEEDS_RESUBMISSION'

    student = db.relationship('Student', foreign_keys=[student_id])


class PhotoReviewHistory(db.Model):
    __tablename__ = 'photo_review_histories'
    id = db.Column(db.Integer, primary_key=True)
    submission_id = db.Column(db.Integer, db.ForeignKey('photo_verification_requests.id', ondelete='CASCADE'), nullable=False, index=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False, index=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    action = db.Column(db.String(30), nullable=False) # 'APPROVE', 'REJECT', 'REQUEST_RESUBMISSION'
    comments = db.Column(db.Text, nullable=False)
    affected_images_json = db.Column(db.Text, nullable=True) # JSON list of image IDs flagged
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    teacher = db.relationship('User', foreign_keys=[teacher_id])
    student = db.relationship('Student', foreign_keys=[student_id])

    @property
    def affected_image_ids(self):
        if not self.affected_images_json:
            return []
        try:
            return json.loads(self.affected_images_json)
        except Exception:
            return []


class Notification(db.Model):
    __tablename__ = 'notifications'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.Text, nullable=False)
    category = db.Column(db.String(30), default='info') # 'info', 'success', 'warning', 'danger'
    link_url = db.Column(db.String(255), nullable=True)
    is_read = db.Column(db.Boolean, default=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('notifications', cascade="all, delete-orphan", lazy='dynamic'))



class ApprovalRequest(db.Model):
    __tablename__ = 'approval_requests'
    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id'), nullable=False)
    status = db.Column(db.String(20), default='pending')  # pending/approved/rejected
    note = db.Column(db.Text)
    reviewed_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    reviewed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    subject = db.relationship('Subject', backref=db.backref('approval_requests', cascade="all, delete-orphan"))
    class_ref = db.relationship('Class', backref=db.backref('approval_requests', cascade="all, delete-orphan"))
    reviewer = db.relationship('User', foreign_keys=[reviewed_by])


class DiscrepancyReport(db.Model):
    __tablename__ = 'discrepancy_reports'
    id = db.Column(db.Integer, primary_key=True)
    attendance_id = db.Column(db.Integer, db.ForeignKey('attendance_records.id'), nullable=False)
    raised_by = db.Column(db.String(120))
    reason = db.Column(db.Text)
    status = db.Column(db.String(20), default='open')  # open/resolved
    resolved_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    resolved_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class TimetableEntry(db.Model):
    __tablename__ = 'timetable_entries'
    id = db.Column(db.Integer, primary_key=True)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id', ondelete='CASCADE'), nullable=False, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='CASCADE'), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='CASCADE'), nullable=False, index=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    day_of_week = db.Column(db.String(20), nullable=False, index=True)  # 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'
    period_number = db.Column(db.Integer, nullable=False)  # 1 to 8
    start_time = db.Column(db.String(10), nullable=False)  # '09:00', '10:00', etc.
    end_time = db.Column(db.String(10), nullable=False)    # '10:00', '11:00', etc.
    room_number = db.Column(db.String(50), nullable=True)  # e.g. 'Room 304', 'Lab 2'
    batch_id = db.Column(db.Integer, db.ForeignKey('practical_batches.id', ondelete='SET NULL'), nullable=True, index=True)
    academic_year = db.Column(db.String(20), default='2026-2027', nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    department = db.relationship('Department', backref=db.backref('timetable_entries', lazy=True, cascade='all, delete-orphan'))
    class_ref = db.relationship('Class', backref=db.backref('timetable_entries', lazy=True, cascade='all, delete-orphan'))
    subject = db.relationship('Subject', backref=db.backref('timetable_entries', lazy=True, cascade='all, delete-orphan'))
    teacher = db.relationship('User', foreign_keys=[teacher_id], backref=db.backref('timetable_entries', lazy=True, cascade='all, delete-orphan'))

    __table_args__ = (
        db.Index('idx_tte_teacher_day', 'teacher_id', 'day_of_week', 'is_active'),
        db.Index('idx_tte_class_day', 'class_id', 'day_of_week', 'period_number'),
    )

    @property
    def time_range(self):
        return f"{self.start_time} - {self.end_time}"

    @property
    def slot_label(self):
        return f"Period {self.period_number} ({self.start_time} - {self.end_time})"

    def to_dict(self):
        return {
            'id': self.id,
            'department_id': self.department_id,
            'department_name': self.department.name if self.department else '',
            'class_id': self.class_id,
            'class_name': self.class_ref.full_name if self.class_ref else '',
            'subject_id': self.subject_id,
            'subject_name': self.subject.name if self.subject else '',
            'subject_code': self.subject.code if self.subject else '',
            'teacher_id': self.teacher_id,
            'teacher_name': self.teacher.name if self.teacher else '',
            'day_of_week': self.day_of_week,
            'period_number': self.period_number,
            'start_time': self.start_time,
            'end_time': self.end_time,
            'time_range': self.time_range,
            'slot_label': self.slot_label,
            'room_number': self.room_number or 'TBD',
            'academic_year': self.academic_year,
            'is_active': self.is_active
        }

    @classmethod
    def check_conflicts(cls, teacher_id, class_id, day_of_week, period_number, room_number=None, exclude_id=None, batch_id=None):
        """
        Detects schedule clashes before saving:
        1. Faculty clash: Teacher already assigned to another slot at this day and period.
        2. Class/Batch clash: Class (for theory) or specific batch (for practical) already scheduled at this day and period.
        3. Room clash: Room already occupied at this day and period.
        Returns list of human-readable conflict error strings.
        """
        conflicts = []
        q = cls.query.filter_by(day_of_week=day_of_week, period_number=period_number, is_active=True)
        if exclude_id:
            q = q.filter(cls.id != exclude_id)

        existing_entries = q.all()
        for e in existing_entries:
            if teacher_id and e.teacher_id == teacher_id:
                t_name = e.teacher.name if e.teacher else f"Teacher #{teacher_id}"
                c_name = e.class_ref.full_name if e.class_ref else f"Class #{e.class_id}"
                conflicts.append(f"Faculty Conflict: {t_name} is already scheduled for {c_name} on {day_of_week} Period {period_number}.")
            if class_id and e.class_id == class_id:
                if batch_id and e.batch_id and e.batch_id != batch_id:
                    # Different practical batches of the same class can run concurrently in different labs/teachers
                    pass
                else:
                    sub_name = e.subject.name if e.subject else f"Subject #{e.subject_id}"
                    prefix = "Batch Conflict" if batch_id else "Class Conflict"
                    conflicts.append(f"{prefix}: Already has '{sub_name}' scheduled on {day_of_week} Period {period_number}.")
            if room_number and e.room_number and e.room_number.strip().lower() == room_number.strip().lower():
                c_name = e.class_ref.full_name if e.class_ref else f"Class #{e.class_id}"
                conflicts.append(f"Room Conflict: Room '{room_number}' is already occupied by {c_name} on {day_of_week} Period {period_number}.")
        return conflicts


class StudentDetentionStatus(db.Model):
    """
    Official Institutional Detention & Defaulter List Model:
    - Subject/Class Teachers flag students < 75% attendance and submit draft recommendations.
    - HODs have authoritative power to review, grant medical/grace exemptions, or officially detain students from exams.
    """
    __tablename__ = 'student_detention_statuses'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False, index=True)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id', ondelete='CASCADE'), nullable=False, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='CASCADE'), nullable=True, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='CASCADE'), nullable=True, index=True)
    academic_year = db.Column(db.String(20), default='2026-2027')
    total_lectures = db.Column(db.Integer, default=0)
    attended_lectures = db.Column(db.Integer, default=0)
    attendance_percentage = db.Column(db.Float, default=0.0)

    # Teacher Draft Recommendation
    teacher_recommended = db.Column(db.Boolean, default=True)  # True = Teacher flags for detention
    teacher_remark = db.Column(db.String(255), nullable=True)  # e.g., "Critical shortage - absent in labs"
    teacher_submitted_at = db.Column(db.DateTime, default=datetime.utcnow)

    # HOD Final Detention Authority
    hod_status = db.Column(db.String(30), default='PENDING_HOD')  # 'PENDING_HOD', 'DETAINED', 'EXEMPTED'
    hod_remark = db.Column(db.String(255), nullable=True)  # e.g., "Medical exemption approved by HOD"
    hod_reviewed_at = db.Column(db.DateTime, nullable=True)
    reviewed_by_hod_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    is_locked = db.Column(db.Boolean, default=False)  # When HOD locks and freezes the official list

    student = db.relationship('Student', backref=db.backref('detention_records', lazy=True, cascade='all, delete-orphan'))
    department = db.relationship('Department', backref=db.backref('detention_records', lazy=True, cascade='all, delete-orphan'))
    class_ref = db.relationship('Class', backref=db.backref('detention_records', lazy=True, cascade='all, delete-orphan'))
    subject = db.relationship('Subject', backref=db.backref('detention_records', lazy=True, cascade='all, delete-orphan'))
    reviewed_by_hod = db.relationship('User', foreign_keys=[reviewed_by_hod_id])

    __table_args__ = (
        db.Index('idx_sds_dept_status', 'department_id', 'hod_status'),
        db.Index('idx_sds_student_subject', 'student_id', 'subject_id'),
    )

    @property
    def status_badge_class(self):
        if self.hod_status == 'DETAINED':
            return 'bg-danger text-white'
        elif self.hod_status == 'EXEMPTED':
            return 'bg-success text-white'
        return 'bg-warning text-dark'


# =====================================================================
# ACADEMIC CURRICULUM MANAGEMENT MODELS
# =====================================================================

class AcademicYear(db.Model):
    __tablename__ = 'academic_years'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(30), unique=True, nullable=False)  # e.g., '2026-2027'
    is_current = db.Column(db.Boolean, default=False, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Program(db.Model):
    __tablename__ = 'programs'
    id = db.Column(db.Integer, primary_key=True)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id', ondelete='CASCADE'), nullable=False, index=True)
    code = db.Column(db.String(30), nullable=False)  # e.g., 'BTECH-AIML'
    name = db.Column(db.String(150), nullable=False)  # e.g., 'B.Tech in AI & Machine Learning'
    degree_type = db.Column(db.String(40), default='B.Tech')
    duration_years = db.Column(db.Integer, default=4, nullable=False)
    total_semesters = db.Column(db.Integer, default=8, nullable=False)
    semesters_per_year = db.Column(db.Integer, default=2, nullable=False)
    progression_rule = db.Column(db.String(40), default='CREDIT_BASED', nullable=False)  # 'ALL_CLEAR', 'CREDIT_BASED', 'FLEXIBLE'
    max_backlogs_for_promotion = db.Column(db.Integer, default=4, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    department = db.relationship('Department', backref=db.backref('programs', lazy=True, cascade='all, delete-orphan'))

    __table_args__ = (
        db.UniqueConstraint('department_id', 'code', name='uq_program_dept_code'),
    )


class AdmissionCohort(db.Model):
    __tablename__ = 'admission_cohorts'
    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.Integer, db.ForeignKey('programs.id', ondelete='CASCADE'), nullable=False, index=True)
    code = db.Column(db.String(30), nullable=False)  # e.g., 'COHORT-2026'
    name = db.Column(db.String(120), nullable=False)  # e.g., '2026 Admission Batch'
    admission_year = db.Column(db.Integer, nullable=False)
    expected_graduation_year = db.Column(db.Integer, nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    program = db.relationship('Program', backref=db.backref('cohorts', lazy=True, cascade='all, delete-orphan'))

    __table_args__ = (
        db.UniqueConstraint('program_id', 'code', name='uq_cohort_prog_code'),
    )


class ProgramSemester(db.Model):
    __tablename__ = 'program_semesters'
    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.Integer, db.ForeignKey('programs.id', ondelete='CASCADE'), nullable=False, index=True)
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='SET NULL'), nullable=True, index=True)
    year_of_study = db.Column(db.Integer, nullable=False, default=1)
    year_label = db.Column(db.String(50), nullable=False, default='First Year')
    semester_number = db.Column(db.Integer, nullable=False, default=1)
    semester_name = db.Column(db.String(60), nullable=False, default='Semester 1')
    duration_weeks = db.Column(db.Integer, nullable=False, default=16)
    start_date = db.Column(db.Date, nullable=True)
    end_date = db.Column(db.Date, nullable=True)
    next_semester_number = db.Column(db.Integer, nullable=True)
    next_academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='SET NULL'), nullable=True)
    auto_transition_enabled = db.Column(db.Boolean, default=True, nullable=False)
    requires_approval = db.Column(db.Boolean, default=True, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    program = db.relationship('Program', backref=db.backref('semesters', lazy=True, cascade='all, delete-orphan', order_by='ProgramSemester.semester_number.asc()'))
    academic_year_ref = db.relationship('AcademicYear', foreign_keys=[academic_year_id], backref=db.backref('program_semesters', lazy=True))

    __table_args__ = (
        db.UniqueConstraint('program_id', 'academic_year_id', 'semester_number', name='uq_prog_ay_sem'),
    )


class Curriculum(db.Model):
    __tablename__ = 'curricula'
    id = db.Column(db.Integer, primary_key=True)
    institution = db.Column(db.String(200), default='GH Raisoni College of Engineering & Management', nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id', ondelete='CASCADE'), nullable=False, index=True)
    program_id = db.Column(db.Integer, db.ForeignKey('programs.id', ondelete='SET NULL'), nullable=True, index=True)
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='SET NULL'), nullable=True, index=True)
    academic_year_label = db.Column(db.String(30), nullable=False, default='2026-2027')
    year_level = db.Column(db.Integer, nullable=False, default=1)  # 1=FY, 2=SY, 3=TY, 4=Final
    semester = db.Column(db.Integer, nullable=False, default=1)    # 1..8
    section = db.Column(db.String(20), nullable=True, default='All')  # 'All', 'A', 'B', etc.
    version = db.Column(db.Integer, nullable=False, default=1)
    regulation = db.Column(db.String(60), nullable=False, default='R2024')
    title = db.Column(db.String(180), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='Active', index=True)  # 'Draft', 'Active', 'Archived'
    is_archived = db.Column(db.Boolean, default=False, nullable=False, index=True)
    notes = db.Column(db.Text, nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    department = db.relationship('Department', backref=db.backref('curricula', lazy=True, cascade='all, delete-orphan'))
    program = db.relationship('Program', backref=db.backref('curricula', lazy=True))
    academic_year_ref = db.relationship('AcademicYear', backref=db.backref('curricula', lazy=True))
    created_by = db.relationship('User', foreign_keys=[created_by_id])
    courses = db.relationship('CurriculumCourse', backref='curriculum', lazy=True, cascade='all, delete-orphan', order_by='CurriculumCourse.course_code.asc()')
    version_logs = db.relationship('CurriculumVersionLog', backref='curriculum', lazy=True, cascade='all, delete-orphan', order_by='CurriculumVersionLog.version_number.desc(), CurriculumVersionLog.created_at.desc()')

    __table_args__ = (
        db.Index('idx_curr_dept_sem_status', 'department_id', 'semester', 'is_archived'),
    )

    @property
    def active_courses(self):
        return [c for c in self.courses if not c.is_archived]

    @property
    def total_credits(self):
        return round(sum(c.credits or 0 for c in self.active_courses), 2)

    @property
    def total_weekly_hours(self):
        return sum(c.total_weekly_hours or 0 for c in self.active_courses)

    @property
    def total_marks_sum(self):
        return sum(c.total_marks or 0 for c in self.active_courses)


class CurriculumCourse(db.Model):
    __tablename__ = 'curriculum_courses'
    id = db.Column(db.Integer, primary_key=True)
    curriculum_id = db.Column(db.Integer, db.ForeignKey('curricula.id', ondelete='CASCADE'), nullable=False, index=True)
    course_code = db.Column(db.String(30), nullable=False)
    course_name = db.Column(db.String(150), nullable=False)
    course_category = db.Column(db.String(60), nullable=False, default='Core')  # Core, Professional Elective, Open Elective, Laboratory, Project, Audit
    subject_type = db.Column(db.String(30), nullable=False, default='Theory')  # Theory, Practical, Theory + Practical, Elective

    # Teaching Scheme (Weekly Hours)
    l_hours = db.Column(db.Integer, nullable=False, default=3)
    t_hours = db.Column(db.Integer, nullable=False, default=0)
    p_hours = db.Column(db.Integer, nullable=False, default=0)
    total_weekly_hours = db.Column(db.Integer, nullable=False, default=3)
    credits = db.Column(db.Float, nullable=False, default=4.0)

    # Evaluation / Assessment Scheme (Marks)
    tae_marks = db.Column(db.Integer, nullable=False, default=20)
    cae_marks = db.Column(db.Integer, nullable=False, default=20)
    ese_marks = db.Column(db.Integer, nullable=False, default=60)
    int_marks = db.Column(db.Integer, nullable=False, default=0)
    ext_marks = db.Column(db.Integer, nullable=False, default=0)
    total_marks = db.Column(db.Integer, nullable=False, default=100)
    assessment_config_json = db.Column(db.Text, nullable=True)  # Optional custom/configurable assessment components

    # Integration link to operational Subject
    linked_subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='SET NULL'), nullable=True, index=True)
    is_archived = db.Column(db.Boolean, default=False, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    linked_subject = db.relationship('Subject', foreign_keys=[linked_subject_id])

    __table_args__ = (
        db.Index('idx_cc_curr_code', 'curriculum_id', 'course_code'),
    )

    @property
    def assessment_components(self):
        if self.assessment_config_json:
            try:
                data = json.loads(self.assessment_config_json)
                if isinstance(data, dict) and data:
                    return data
            except Exception:
                pass
        return {
            'TAE': self.tae_marks or 0,
            'CAE': self.cae_marks or 0,
            'ESE': self.ese_marks or 0,
            'INT': self.int_marks or 0,
            'EXT': self.ext_marks or 0
        }

    @property
    def has_attendance_records(self):
        """Returns True if linked operational subjects have attendance records."""
        if self.linked_subject_id:
            if AttendanceRecord.query.filter_by(subject_id=self.linked_subject_id).first():
                return True
        # Also check matching subjects in the same department/year/code
        curr = self.curriculum
        if curr:
            cls_q = Class.query.filter_by(department_id=curr.department_id)
            if curr.year_level:
                cls_q = cls_q.filter_by(year=curr.year_level)
            cids = [c.id for c in cls_q.all()]
            if cids:
                subjs = Subject.query.filter(
                    Subject.class_id.in_(cids),
                    db.func.lower(Subject.code) == (self.course_code or '').lower()
                ).all()
                sids = [s.id for s in subjs]
                if sids and AttendanceRecord.query.filter(AttendanceRecord.subject_id.in_(sids)).first():
                    return True
        return False


class CurriculumVersionLog(db.Model):
    __tablename__ = 'curriculum_version_logs'
    id = db.Column(db.Integer, primary_key=True)
    curriculum_id = db.Column(db.Integer, db.ForeignKey('curricula.id', ondelete='CASCADE'), nullable=False, index=True)
    version_number = db.Column(db.Integer, nullable=False, default=1)
    change_summary = db.Column(db.String(300), nullable=False)
    snapshot_json = db.Column(db.Text, nullable=True)
    changed_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    changed_by = db.relationship('User', foreign_keys=[changed_by_id])


# =====================================================================
# DYNAMIC PRACTICAL BATCH MANAGEMENT MODELS
# =====================================================================

class PracticalBatchConfig(db.Model):
    __tablename__ = 'practical_batch_configurations'
    id = db.Column(db.Integer, primary_key=True)
    institution = db.Column(db.String(200), default='GH Raisoni College of Engineering & Management', nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id', ondelete='CASCADE'), nullable=False, index=True)
    program_id = db.Column(db.Integer, db.ForeignKey('programs.id', ondelete='SET NULL'), nullable=True)
    academic_year_label = db.Column(db.String(30), nullable=False, default='2026-2027')
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='SET NULL'), nullable=True, index=True)
    program_semester_id = db.Column(db.Integer, db.ForeignKey('program_semesters.id', ondelete='SET NULL'), nullable=True, index=True)
    course_offering_id = db.Column(db.Integer, db.ForeignKey('course_offerings.id', ondelete='SET NULL'), nullable=True, index=True)
    semester = db.Column(db.Integer, nullable=False, default=1)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='CASCADE'), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='CASCADE'), nullable=False, index=True)
    curriculum_course_id = db.Column(db.Integer, db.ForeignKey('curriculum_courses.id', ondelete='SET NULL'), nullable=True, index=True)

    batch_count = db.Column(db.Integer, nullable=False)  # Must be explicitly configured by authorized user
    naming_prefix = db.Column(db.String(20), nullable=False, default='B')  # e.g. 'B' -> B1, B2...
    allow_empty_batches = db.Column(db.Boolean, default=False, nullable=False)
    allow_class_teacher_reassign = db.Column(db.Boolean, default=False, nullable=False)
    active_version = db.Column(db.Integer, default=1, nullable=False)
    is_archived = db.Column(db.Boolean, default=False, nullable=False, index=True)

    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    department = db.relationship('Department')
    program = db.relationship('Program')
    class_ref = db.relationship('Class', backref=db.backref('practical_batch_configs', lazy=True, cascade='all, delete-orphan'))
    subject = db.relationship('Subject', backref=db.backref('practical_batch_configs', lazy=True, cascade='all, delete-orphan'))
    curriculum_course = db.relationship('CurriculumCourse')
    created_by = db.relationship('User', foreign_keys=[created_by_id])

    batches = db.relationship('PracticalBatch', backref='config', lazy=True, cascade='all, delete-orphan', order_by='PracticalBatch.batch_index.asc()')
    versions = db.relationship('PracticalBatchAllocationVersion', backref='config', lazy=True, cascade='all, delete-orphan', order_by='PracticalBatchAllocationVersion.version_number.desc()')
    audit_logs = db.relationship('AllocationAuditLog', backref='config', lazy=True, cascade='all, delete-orphan', order_by='AllocationAuditLog.created_at.desc()')

    __table_args__ = (
        db.UniqueConstraint('subject_id', 'class_id', name='uq_pbc_subject_class'),
    )

    @property
    def active_batches(self):
        return [b for b in self.batches if not b.is_archived]


class PracticalBatch(db.Model):
    __tablename__ = 'practical_batches'
    id = db.Column(db.Integer, primary_key=True)
    config_id = db.Column(db.Integer, db.ForeignKey('practical_batch_configurations.id', ondelete='CASCADE'), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='CASCADE'), nullable=False, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='CASCADE'), nullable=False, index=True)
    batch_label = db.Column(db.String(30), nullable=False)  # e.g. 'B1', 'B2'
    batch_index = db.Column(db.Integer, nullable=False, default=1)
    faculty_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True)
    student_count = db.Column(db.Integer, default=0, nullable=False)
    allocation_status = db.Column(db.String(30), default='Allocated', nullable=False)  # 'Allocated', 'Pending', 'Archived'
    is_archived = db.Column(db.Boolean, default=False, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    subject = db.relationship('Subject')
    class_ref = db.relationship('Class')
    faculty = db.relationship('User', foreign_keys=[faculty_id])
    student_assignments = db.relationship('PracticalBatchStudent', backref='batch', lazy=True, cascade='all, delete-orphan')
    timetable_entries = db.relationship('TimetableEntry', backref='batch_ref', lazy=True)

    __table_args__ = (
        db.Index('idx_pb_subj_class_arch', 'subject_id', 'class_id', 'is_archived'),
    )

    @property
    def active_students(self):
        links = [a for a in self.student_assignments if a.is_active and a.student]
        links.sort(key=lambda a: (a.student.roll_number or '', (a.student.name or '').lower()))
        return [a.student for a in links]


class PracticalBatchStudent(db.Model):
    __tablename__ = 'practical_batch_students'
    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.Integer, db.ForeignKey('practical_batches.id', ondelete='CASCADE'), nullable=False, index=True)
    config_id = db.Column(db.Integer, db.ForeignKey('practical_batch_configurations.id', ondelete='CASCADE'), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='CASCADE'), nullable=False, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='CASCADE'), nullable=False, index=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False, index=True)
    allocation_version = db.Column(db.Integer, nullable=False, default=1)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    assigned_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    assigned_at = db.Column(db.DateTime, default=datetime.utcnow)

    student = db.relationship('Student', backref=db.backref('practical_batch_links', lazy=True, cascade='all, delete-orphan'))
    assigned_by = db.relationship('User', foreign_keys=[assigned_by_id])

    __table_args__ = (
        db.Index('idx_pbs_subj_cls_stu_active', 'subject_id', 'class_id', 'student_id', 'is_active'),
    )


class PracticalBatchAllocationVersion(db.Model):
    __tablename__ = 'practical_batch_allocation_versions'
    id = db.Column(db.Integer, primary_key=True)
    config_id = db.Column(db.Integer, db.ForeignKey('practical_batch_configurations.id', ondelete='CASCADE'), nullable=False, index=True)
    version_number = db.Column(db.Integer, nullable=False, default=1)
    total_students = db.Column(db.Integer, nullable=False, default=0)
    batch_count = db.Column(db.Integer, nullable=False, default=1)
    summary = db.Column(db.String(300), nullable=False)
    snapshot_json = db.Column(db.Text, nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    created_by = db.relationship('User', foreign_keys=[created_by_id])


class AllocationAuditLog(db.Model):
    __tablename__ = 'allocation_audit_logs'
    id = db.Column(db.Integer, primary_key=True)
    config_id = db.Column(db.Integer, db.ForeignKey('practical_batch_configurations.id', ondelete='CASCADE'), nullable=False, index=True)
    action = db.Column(db.String(50), nullable=False)
    details = db.Column(db.Text, nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    actor = db.relationship('User', foreign_keys=[actor_id])


# =====================================================================
# COURSE OFFERINGS & STUDENT ACADEMIC PROGRESSION MODELS
# =====================================================================

class CourseOffering(db.Model):
    """
    Maps a reusable CurriculumCourse to a specific Academic Session,
    Program Semester, and Division/Section without duplicating the course definition.
    """
    __tablename__ = 'course_offerings'
    id = db.Column(db.Integer, primary_key=True)
    curriculum_course_id = db.Column(db.Integer, db.ForeignKey('curriculum_courses.id', ondelete='CASCADE'), nullable=False, index=True)
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='CASCADE'), nullable=False, index=True)
    program_semester_id = db.Column(db.Integer, db.ForeignKey('program_semesters.id', ondelete='SET NULL'), nullable=True, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='CASCADE'), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='SET NULL'), nullable=True, index=True)
    semester_number = db.Column(db.Integer, nullable=False, default=1)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    curriculum_course = db.relationship('CurriculumCourse', backref=db.backref('offerings', lazy=True, cascade='all, delete-orphan'))
    academic_year_ref = db.relationship('AcademicYear')
    program_semester = db.relationship('ProgramSemester')
    class_ref = db.relationship('Class', backref=db.backref('course_offerings', lazy=True, cascade='all, delete-orphan'))
    subject = db.relationship('Subject', backref=db.backref('course_offerings', lazy=True))

    __table_args__ = (
        db.UniqueConstraint('curriculum_course_id', 'academic_year_id', 'class_id', 'semester_number', name='uq_offering_cc_ay_cls_sem'),
    )


class StudentAcademicEnrollment(db.Model):
    """
    Tracks a student's academic enrollment per cohort, session, year of study, semester, and division.
    Previous semester rows are preserved (is_current=False, status='PROMOTED') on promotion/rollover.
    """
    __tablename__ = 'student_academic_enrollments'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False, index=True)
    program_id = db.Column(db.Integer, db.ForeignKey('programs.id', ondelete='SET NULL'), nullable=True, index=True)
    cohort_id = db.Column(db.Integer, db.ForeignKey('admission_cohorts.id', ondelete='SET NULL'), nullable=True, index=True)
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='SET NULL'), nullable=True, index=True)
    program_semester_id = db.Column(db.Integer, db.ForeignKey('program_semesters.id', ondelete='SET NULL'), nullable=True, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='SET NULL'), nullable=True, index=True)
    year_of_study = db.Column(db.Integer, nullable=False, default=1)
    semester_number = db.Column(db.Integer, nullable=False, default=1)
    enrollment_status = db.Column(db.String(30), nullable=False, default='ACTIVE', index=True)  # 'ACTIVE', 'PROMOTED', 'HOLD', 'DETAINED', 'COMPLETED'
    backlog_subjects_json = db.Column(db.Text, nullable=True)  # JSON list of failed/backlog course codes
    is_current = db.Column(db.Boolean, default=True, nullable=False, index=True)
    remarks = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    student = db.relationship('Student', backref=db.backref('academic_enrollments', lazy=True, cascade='all, delete-orphan', order_by='StudentAcademicEnrollment.created_at.desc()'))
    program = db.relationship('Program')
    cohort = db.relationship('AdmissionCohort')
    academic_year_ref = db.relationship('AcademicYear')
    program_semester = db.relationship('ProgramSemester')
    class_ref = db.relationship('Class')

    @property
    def backlogs(self):
        if not self.backlog_subjects_json:
            return []
        try:
            val = json.loads(self.backlog_subjects_json)
            return val if isinstance(val, list) else []
        except Exception:
            return []


class StudentProgressionLog(db.Model):
    __tablename__ = 'student_progression_logs'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False, index=True)
    from_enrollment_id = db.Column(db.Integer, db.ForeignKey('student_academic_enrollments.id', ondelete='SET NULL'), nullable=True)
    to_enrollment_id = db.Column(db.Integer, db.ForeignKey('student_academic_enrollments.id', ondelete='SET NULL'), nullable=True)
    action = db.Column(db.String(50), nullable=False)  # 'INITIAL_ENROLL', 'SEMESTER_PROMOTION', 'YEAR_ROLLOVER', 'HOLD', 'RELEASE_HOLD', 'MANUAL_CORRECTION', 'BACKLOG_UPDATE'
    from_year = db.Column(db.Integer, nullable=True)
    from_semester = db.Column(db.Integer, nullable=True)
    to_year = db.Column(db.Integer, nullable=True)
    to_semester = db.Column(db.Integer, nullable=True)
    backlog_subjects_json = db.Column(db.Text, nullable=True)
    reason = db.Column(db.String(300), nullable=True)
    authorized_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    student = db.relationship('Student')
    authorized_by = db.relationship('User', foreign_keys=[authorized_by_id])


class CohortSemesterActivation(db.Model):
    """
    Enforces exactly ONE active semester per (program_id, cohort_id, academic_year_id, year_of_study).
    Backed by a partial unique index WHERE is_active = 1 (supported by SQLite and PostgreSQL).
    """
    __tablename__ = 'cohort_semester_activations'
    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.Integer, db.ForeignKey('programs.id', ondelete='CASCADE'), nullable=False, index=True)
    cohort_id = db.Column(db.Integer, db.ForeignKey('admission_cohorts.id', ondelete='CASCADE'), nullable=False, index=True)
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='CASCADE'), nullable=False, index=True)
    year_of_study = db.Column(db.Integer, nullable=False)
    program_semester_id = db.Column(db.Integer, db.ForeignKey('program_semesters.id', ondelete='SET NULL'), nullable=True, index=True)
    semester_number = db.Column(db.Integer, nullable=False)
    is_active = db.Column(db.Boolean, default=False, nullable=False, index=True)
    activated_at = db.Column(db.DateTime, nullable=True)
    deactivated_at = db.Column(db.DateTime, nullable=True)
    activated_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    transition_notes = db.Column(db.String(300), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    program = db.relationship('Program')
    cohort = db.relationship('AdmissionCohort')
    academic_year_ref = db.relationship('AcademicYear')
    program_semester = db.relationship('ProgramSemester')
    activated_by = db.relationship('User', foreign_keys=[activated_by_id])

    __table_args__ = (
        db.UniqueConstraint('program_id', 'cohort_id', 'academic_year_id', 'year_of_study', 'semester_number', name='uq_csa_scope_sem'),
        db.Index(
            'idx_csa_one_active_per_cohort_year',
            'program_id', 'cohort_id', 'academic_year_id', 'year_of_study',
            unique=True,
            sqlite_where=db.text('is_active = 1'),
            postgresql_where=db.text('is_active IS TRUE')
        ),
    )


class CohortSemesterTransitionLog(db.Model):
    __tablename__ = 'cohort_semester_transition_logs'
    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.Integer, db.ForeignKey('programs.id', ondelete='CASCADE'), nullable=False, index=True)
    cohort_id = db.Column(db.Integer, db.ForeignKey('admission_cohorts.id', ondelete='CASCADE'), nullable=False, index=True)
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='CASCADE'), nullable=False, index=True)
    year_of_study = db.Column(db.Integer, nullable=False)
    from_semester = db.Column(db.Integer, nullable=True)
    to_semester = db.Column(db.Integer, nullable=False)
    reason = db.Column(db.String(300), nullable=True)
    actor_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    actor = db.relationship('User', foreign_keys=[actor_id])


# =====================================================================
# AUTOMATIC SEMESTER PROGRESSION SCHEDULES & EXCEPTIONS
# =====================================================================

class SemesterTransitionSchedule(db.Model):
    __tablename__ = 'semester_transition_schedules'
    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.Integer, db.ForeignKey('programs.id', ondelete='CASCADE'), nullable=False, index=True)
    cohort_id = db.Column(db.Integer, db.ForeignKey('admission_cohorts.id', ondelete='CASCADE'), nullable=False, index=True)
    from_academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='CASCADE'), nullable=False, index=True)
    from_year_of_study = db.Column(db.Integer, nullable=False)
    from_semester_number = db.Column(db.Integer, nullable=False)

    to_academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id', ondelete='CASCADE'), nullable=False, index=True)
    to_year_of_study = db.Column(db.Integer, nullable=False)
    to_semester_number = db.Column(db.Integer, nullable=False)
    target_class_id = db.Column(db.Integer, db.ForeignKey('classes.id', ondelete='SET NULL'), nullable=True)

    scheduled_date = db.Column(db.Date, nullable=False, index=True)
    auto_execute = db.Column(db.Boolean, default=True, nullable=False)
    requires_approval = db.Column(db.Boolean, default=True, nullable=False)
    is_approved = db.Column(db.Boolean, default=False, nullable=False)
    approved_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    approved_at = db.Column(db.DateTime, nullable=True)

    status = db.Column(db.String(30), default='SCHEDULED', nullable=False, index=True)  # 'SCHEDULED', 'PAUSED', 'COMPLETED', 'FAILED'
    pre_notified_at = db.Column(db.DateTime, nullable=True)
    executed_at = db.Column(db.DateTime, nullable=True)
    retry_count = db.Column(db.Integer, default=0, nullable=False)
    max_retries = db.Column(db.Integer, default=3, nullable=False)
    last_error = db.Column(db.Text, nullable=True)
    idempotency_key = db.Column(db.String(120), unique=True, nullable=False)

    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    program = db.relationship('Program')
    cohort = db.relationship('AdmissionCohort')
    from_academic_year = db.relationship('AcademicYear', foreign_keys=[from_academic_year_id])
    to_academic_year = db.relationship('AcademicYear', foreign_keys=[to_academic_year_id])
    target_class = db.relationship('Class', foreign_keys=[target_class_id])
    approved_by = db.relationship('User', foreign_keys=[approved_by_id])
    created_by = db.relationship('User', foreign_keys=[created_by_id])
    exceptions = db.relationship('ProgressionException', backref='schedule', lazy=True, cascade='all, delete-orphan')


class ProgressionException(db.Model):
    __tablename__ = 'progression_exceptions'
    id = db.Column(db.Integer, primary_key=True)
    schedule_id = db.Column(db.Integer, db.ForeignKey('semester_transition_schedules.id', ondelete='CASCADE'), nullable=False, index=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False, index=True)
    enrollment_id = db.Column(db.Integer, db.ForeignKey('student_academic_enrollments.id', ondelete='SET NULL'), nullable=True)
    reason = db.Column(db.String(300), nullable=False)
    backlog_subjects_json = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(30), default='PENDING_REVIEW', nullable=False, index=True)  # 'PENDING_REVIEW', 'APPROVED_OVERRIDE', 'DEFERRED', 'HELD'
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    resolution_notes = db.Column(db.String(300), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    student = db.relationship('Student')
    enrollment = db.relationship('StudentAcademicEnrollment')
    reviewed_by = db.relationship('User', foreign_keys=[reviewed_by_id])


class SchedulerJobRun(db.Model):
    __tablename__ = 'scheduler_job_runs'
    id = db.Column(db.Integer, primary_key=True)
    job_name = db.Column(db.String(80), nullable=False, index=True)
    started_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    finished_at = db.Column(db.DateTime, nullable=True)
    status = db.Column(db.String(20), default='RUNNING', nullable=False)  # 'RUNNING', 'SUCCESS', 'PARTIAL', 'FAILED'
    processed_count = db.Column(db.Integer, default=0, nullable=False)
    failed_count = db.Column(db.Integer, default=0, nullable=False)
    details = db.Column(db.Text, nullable=True)







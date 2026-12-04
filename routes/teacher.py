from flask import Blueprint, render_template, redirect, url_for, request, flash, jsonify, send_file, abort, make_response
from flask_login import login_required, current_user
from functools import wraps
from models import (
    User, Class, Subject, Student, StudentTrainingImage, AttendanceRecord,
    ApprovalRequest, Department, ClassTeacherAssignment, SubjectTeacherAssignment,
    PhotoVerificationRequest, StudentPhotoSubmissionImage, PhotoReviewHistory,
    Notification, AuditLog, TimetableEntry, StudentDetentionStatus,
    Curriculum, CurriculumCourse, CourseOffering, StudentAcademicEnrollment,
    PracticalBatchConfig, PracticalBatch, PracticalBatchStudent,
    CohortSemesterActivation
)
from utils.batch_service import is_subject_practical_eligible, transfer_student_between_batches
from utils.academic_hierarchy_service import get_active_semester_for_scope
from extensions import db
from datetime import datetime, date, timedelta
from sqlalchemy import or_, func
import csv, io, json, os, pandas as pd
from werkzeug.utils import secure_filename
from config import Config
from utils.image_utils import save_and_optimize_student_photo, is_allowed_image, get_or_create_thumbnail
from utils.job_manager import attendance_jobs
from utils.hod_service import (
    assign_subject_faculty_by_class_teacher,
    deactivate_subject_faculty_by_class_teacher
)

teacher_bp = Blueprint('teacher', __name__)

def teacher_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role not in ('teacher', 'admin'):
            flash('Teacher access required.', 'error')
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated

def get_approved_reqs():
    if not hasattr(current_user, 'id') or not current_user.id:
        return []
    return ApprovalRequest.query.filter_by(teacher_id=current_user.id, status='approved').all()

def get_teacher_subjects():
    """Return all subjects available for the current teacher (assigned, approved, department, or system fallback)."""
    approved_requests = get_approved_reqs()
    req_subject_ids = [r.subject_id for r in approved_requests if r.subject_id]
    
    # 1. Direct assignments in Subject table
    assigned_subjects = Subject.query.filter_by(teacher_id=current_user.id).all() if hasattr(current_user, 'id') else []

    # 2. Modern SubjectTeacherAssignment active records (allotted by Class Teacher or HOD)
    active_sta = SubjectTeacherAssignment.query.filter_by(teacher_id=current_user.id, is_active=True).all() if hasattr(current_user, 'id') else []
    sta_subjects = [a.subject for a in active_sta if a.subject]
    
    # 3. Approved requests
    approved_req_subjects = [Subject.query.get(sid) for sid in req_subject_ids if Subject.query.get(sid)]
    
    subj_dict = {}
    for s in assigned_subjects:
        if s: subj_dict[s.id] = s
    for s in sta_subjects:
        if s: subj_dict[s.id] = s
    for s in approved_req_subjects:
        if s: subj_dict[s.id] = s
        
    # 4. Fallback: Check department if no subjects assigned/approved
    if not subj_dict and getattr(current_user, 'department', None):
        dept = Department.query.filter(Department.name.ilike(f"%{current_user.department}%")).first()
        if dept:
            dept_classes = Class.query.filter_by(department_id=dept.id).all()
            dept_class_ids = [c.id for c in dept_classes]
            if dept_class_ids:
                dept_subjs = Subject.query.filter(Subject.class_id.in_(dept_class_ids)).all()
                for s in dept_subjs:
                    subj_dict[s.id] = s

    # 5. Ultimate fallback: Return all subjects if still empty so teacher can select any subject
    if not subj_dict:
        all_subjs = Subject.query.all()
        for s in all_subjs:
            subj_dict[s.id] = s
            
    return sorted(subj_dict.values(), key=lambda s: (s.name or '').lower())

@teacher_bp.route('/dashboard')
@login_required
@teacher_required
def dashboard():
    approved_requests = get_approved_reqs()
    pending_req = ApprovalRequest.query.filter_by(teacher_id=current_user.id, status='pending').count()
    
    # Get subjects from approved requests
    subject_ids = [r.subject_id for r in approved_requests]
    # Also add subjects directly assigned to the teacher in the Subject table
    assigned_subject_ids = [s.id for s in current_user.subjects]
    # Also add subjects allotted via SubjectTeacherAssignment (by Class Teacher or HOD)
    sta_subject_ids = [a.subject_id for a in SubjectTeacherAssignment.query.filter_by(teacher_id=current_user.id, is_active=True).all()]
    
    all_subject_ids = list(set(subject_ids + assigned_subject_ids + sta_subject_ids))
    subjects = Subject.query.filter(Subject.id.in_(all_subject_ids or [0])).order_by(func.lower(Subject.name).asc()).all()
    
    from datetime import timedelta
    today = date.today()
    
    # Weekly data for the chart (Mon - Sun of current week)
    weekly = []
    start_of_week = today - timedelta(days=today.weekday())
    for i in range(7):
        d = start_of_week + timedelta(days=i)
        p = AttendanceRecord.query.filter(AttendanceRecord.subject_id.in_(all_subject_ids or [0]), AttendanceRecord.date == d, AttendanceRecord.status == 'present').count()
        a = AttendanceRecord.query.filter(AttendanceRecord.subject_id.in_(all_subject_ids or [0]), AttendanceRecord.date == d, AttendanceRecord.status == 'absent').count()
        weekly.append({'date': d.strftime('%a'), 'present': p, 'absent': a})
    
    weekly_by_subject = {}
    for s in subjects:
        w_sub = []
        for i in range(7):
            d = start_of_week + timedelta(days=i)
            p = AttendanceRecord.query.filter_by(subject_id=s.id, date=d, status='present').count()
            a = AttendanceRecord.query.filter_by(subject_id=s.id, date=d, status='absent').count()
            w_sub.append({'date': d.strftime('%a'), 'present': p, 'absent': a})
        weekly_by_subject[s.id] = w_sub
    
    subject_stats = []
    for s in subjects:
        total = AttendanceRecord.query.filter_by(subject_id=s.id).count()
        present = AttendanceRecord.query.filter_by(subject_id=s.id, status='present').count()
        pct = round((present / total * 100) if total else 0, 1)
        subject_stats.append({
            'id': s.id,
            'name': s.name,
            'code': s.code,
            'present': present,
            'total': total,
            'pct': pct
        })
    
    today_sessions = AttendanceRecord.query.filter(
        AttendanceRecord.subject_id.in_(all_subject_ids or [0]), 
        AttendanceRecord.date == today
    ).group_by(AttendanceRecord.time_slot, AttendanceRecord.subject_id).count()

    is_approved = current_user.is_active_account
    today_timetable = current_user.get_today_timetable() if hasattr(current_user, 'get_today_timetable') else []

    return render_template('teacher/dashboard.html', 
        subjects=subjects, 
        pending_req=pending_req,
        today_sessions=today_sessions,
        today_timetable=today_timetable,
        weekly=json.dumps(weekly),
        weekly_by_sub=json.dumps(weekly_by_subject),
        subject_stats=json.dumps(subject_stats),
        is_approved=is_approved)


@teacher_bp.route('/timetable')
@login_required
@teacher_required
def timetable():
    """Personal Timetable Console for particular teacher and faculty."""
    days_order = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
    active_entries = current_user.get_personal_timetable() if hasattr(current_user, 'get_personal_timetable') else []

    timetable_by_day = {day: [] for day in days_order}
    for entry in active_entries:
        if entry.day_of_week in timetable_by_day:
            timetable_by_day[entry.day_of_week].append(entry)

    today_name = datetime.utcnow().strftime('%A')
    today_entries = timetable_by_day.get(today_name, [])

    total_weekly_lectures = len(active_entries)
    distinct_classes = len(set(e.class_id for e in active_entries))
    distinct_subjects = len(set(e.subject_id for e in active_entries))

    standard_periods = [
        {'period': 1, 'time': '09:00 - 10:00'},
        {'period': 2, 'time': '10:00 - 11:00'},
        {'period': 3, 'time': '11:15 - 12:15'},
        {'period': 'Lunch', 'time': '12:15 - 01:15', 'is_break': True},
        {'period': 4, 'time': '01:15 - 02:15'},
        {'period': 5, 'time': '02:15 - 03:15'},
        {'period': 6, 'time': '03:15 - 04:15'},
        {'period': 7, 'time': '04:15 - 05:00'},
    ]

    return render_template('teacher/personal_timetable.html',
                           timetable_by_day=timetable_by_day,
                           today_entries=today_entries,
                           today_name=today_name,
                           days_order=days_order,
                           total_weekly_lectures=total_weekly_lectures,
                           distinct_classes=distinct_classes,
                           distinct_subjects=distinct_subjects,
                           standard_periods=standard_periods)


@teacher_bp.route('/api/my-timetable')
@login_required
@teacher_required
def api_my_timetable():
    """API returning active personal timetable entries for the teacher."""
    day = request.args.get('day')
    entries = current_user.get_personal_timetable(day=day) if hasattr(current_user, 'get_personal_timetable') else []
    return jsonify({
        'success': True,
        'day': day or 'all',
        'entries': [e.to_dict() for e in entries]
    })

@teacher_bp.route('/request-access', methods=['GET', 'POST'])
@login_required
@teacher_required
def request_access():
    if request.method == 'POST':
        subject_id = request.form.get('subject_id')
        class_id = request.form.get('class_id')
        message = request.form.get('message', '')
        existing = ApprovalRequest.query.filter_by(teacher_id=current_user.id, subject_id=subject_id, status='pending').first()
        if existing:
            flash('Pending request already exists for this subject.', 'warning')
        else:
            req = ApprovalRequest(teacher_id=current_user.id, subject_id=subject_id, class_id=class_id, message=message)
            db.session.add(req); db.session.commit()
            flash('Access request submitted successfully.', 'success')
        return redirect(url_for('teacher.dashboard'))
    classes = Class.query.all()
    my_requests = ApprovalRequest.query.filter_by(teacher_id=current_user.id).order_by(ApprovalRequest.created_at.desc()).all()
    return render_template('teacher/request_access.html', classes=classes, my_requests=my_requests)

@teacher_bp.route('/classes')
@teacher_bp.route('/classes/<int:subject_id>')
@login_required
@teacher_required
def classes(subject_id=None):
    approved_requests = get_approved_reqs()
    subject_ids = [r.subject_id for r in approved_requests]
    assigned_subject_ids = [s.id for s in current_user.subjects]
    sta_subject_ids = [a.subject_id for a in SubjectTeacherAssignment.query.filter_by(teacher_id=current_user.id, is_active=True).all()]
    all_subject_ids = list(set(subject_ids + assigned_subject_ids + sta_subject_ids))
    subjects = Subject.query.filter(Subject.id.in_(all_subject_ids or [0])).order_by(func.lower(Subject.name).asc()).all()

    if not subject_id and subjects:
        return redirect(url_for('teacher.classes', subject_id=subjects[0].id))

    subject = Subject.query.get_or_404(subject_id) if subject_id else None
    students = Student.query.filter_by(class_id=subject.class_id).order_by(func.lower(Student.name).asc()).all() if subject else []
    
    # Calculate attendance percentages for each student in this subject
    student_data = []
    for s in students:
        total = AttendanceRecord.query.filter_by(student_id=s.id, subject_id=subject_id).count()
        present = AttendanceRecord.query.filter_by(student_id=s.id, subject_id=subject_id, status='present').count()
        pct = round((present / total * 100) if total else 0, 1)
        
        photos_list = []
        folder = os.path.join(Config.UPLOAD_FOLDER, 'training_images', f'student_{s.id}')
        if not os.path.exists(folder):
            folder = os.path.join(Config.UPLOAD_FOLDER, f'student_{s.id}')
        if os.path.exists(folder):
            photos_list = [
                f for f in os.listdir(folder)
                if f.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')) and not f.startswith('thumb_')
            ]
            
        student_data.append({
            'obj': s,
            'pct': pct,
            'photos': photos_list
        })

    is_approved = current_user.is_active_account
    return render_template('teacher/classes.html', subjects=subjects, subject=subject, student_data=student_data, is_approved=is_approved)

@teacher_bp.route('/lectures', methods=['GET', 'POST'])
@login_required
@teacher_required
def lectures():
    if request.method == 'POST':
        payload_str = request.form.get('payload')
        if payload_str:
            import json
            data = json.loads(payload_str)
            
            # Find Department
            dept_name = data.get('dept', 'Unknown Dept')
            dept = Department.query.filter_by(name=dept_name).first()
            if not dept:
                dept = Department(name=dept_name, code=dept_name[:3].upper())
                db.session.add(dept)
                db.session.flush()

            # Find Class
            year_map = {"First Year": 1, "Second Year": 2, "Third Year": 3, "BTech": 4}
            year_val = year_map.get(data.get('year'), 1)
            cls_name = f"{data.get('year')} {dept.code}"
            
            cls = Class.query.filter_by(name=cls_name, section=data.get('division'), department_id=dept.id).first()
            if not cls:
                cls = Class(name=cls_name, section=data.get('division'), year=year_val, department_id=dept.id)
                db.session.add(cls)
                db.session.flush()

            # Find Admin-created Subject (Teachers cannot create new subjects)
            subj_name = data.get('name')
            subj = Subject.query.filter_by(name=subj_name).first()
            if not subj:
                # Fallback to lookup by code or id if name match fails
                subj = Subject.query.filter_by(code=data.get('code')).first()
            
            if not subj:
                flash('Only Admin can create new subjects. Please select a valid subject created by Admin.', 'error')
                return redirect(url_for('teacher.lectures'))

            # Check if pending request already exists
            existing = ApprovalRequest.query.filter_by(teacher_id=current_user.id, subject_id=subj.id, status='pending').first()
            if not existing:
                req = ApprovalRequest(
                    teacher_id=current_user.id,
                    subject_id=subj.id,
                    class_id=cls.id,
                    note=json.dumps(data.get('dates', [])) # Store the lecture schedules requested
                )
                db.session.add(req)
                db.session.commit()
                flash(f'Schedule request for "{subj.name}" sent to Admin for approval.', 'success')
            else:
                flash('You already have a pending request for this subject.', 'warning')
            
            return redirect(url_for('teacher.dashboard'))
            
    all_subjects = Subject.query.order_by(func.lower(Subject.name).asc()).all()
    departments = Department.query.order_by(func.lower(Department.name).asc()).all()
    is_approved = current_user.is_active_account
    return render_template('teacher/lectures.html', all_subjects=all_subjects, departments=departments, is_approved=is_approved)

@teacher_bp.route('/delete_subject/<int:subject_id>', methods=['POST'])
@login_required
@teacher_required
def delete_subject(subject_id):
    subject = Subject.query.get_or_404(subject_id)
    # Due to SQLAlchemy cascade settings, deleting the subject will also delete 
    # its attendance records and approval requests.
    db.session.delete(subject)
    db.session.commit()
    flash(f"Subject '{subject.name}' and all associated data deleted.", "success")
    return redirect(url_for('teacher.classes'))

@teacher_bp.route('/classes/<int:subject_id>/add-student', methods=['POST'])
@login_required
@teacher_required
def add_student(subject_id):
    subject = Subject.query.get_or_404(subject_id)
    class_id = subject.class_id
    student_id = request.form.get('student_id')
    roll_number = request.form.get('roll_number')
    name = request.form.get('name')
    email = request.form.get('email')
    address = request.form.get('address')
    
    if Student.query.filter_by(student_id=student_id, class_id=class_id).first():
        flash('Student ID already exists in this class.', 'error')
    else:
        new_student = Student(
            student_id=student_id, 
            roll_number=roll_number,
            name=name, 
            email=email, 
            address=address,
            class_id=class_id
        )
        db.session.add(new_student)
        db.session.flush()

        # Create user account for student login
        default_pw = roll_number if roll_number else student_id
        student_user = User(
            username=student_id,
            name=name,
            role='student',
            email=email if email else f"{student_id}@student.smartattend.edu",
            student_id=new_student.id,
            is_active_account=True
        )
        student_user.set_password(default_pw)
        db.session.add(student_user)
        db.session.commit()
        flash(f'Student {name} added with student login account created (Password: {default_pw}).', 'success')
    return redirect(url_for('teacher.classes', subject_id=subject_id))

@teacher_bp.route('/classes/edit-student/<int:student_id>', methods=['POST'])
@login_required
@teacher_required
def edit_student(student_id):
    student = Student.query.get_or_404(student_id)
    student.name = request.form.get('name')
    student.student_id = request.form.get('student_id')
    student.roll_number = request.form.get('roll_number')
    student.email = request.form.get('email')
    student.address = request.form.get('address')
    db.session.commit()
    flash(f'Student {student.name} updated.', 'success')
    return redirect(request.referrer or url_for('teacher.classes'))

@teacher_bp.route('/classes/<int:subject_id>/import-csv', methods=['POST'])
@login_required
@teacher_required
def import_students_csv(subject_id):
    subject = Subject.query.get_or_404(subject_id)
    class_id = subject.class_id
    file = request.files.get('csv_file')
    if not file: flash('No file provided.', 'error'); return redirect(url_for('teacher.classes', subject_id=subject_id))
    
    filename = secure_filename(file.filename)
    try:
        if filename.endswith('.xlsx') or filename.endswith('.xls'):
            df = pd.read_excel(file)
        else:
            # Try utf-8 first, fallback to latin-1 for CSVs with special characters
            try:
                # We need to read the data to pass it to pandas if we want to seek back
                data = file.stream.read()
                df = pd.read_csv(io.BytesIO(data), encoding='utf-8')
            except Exception:
                df = pd.read_csv(io.BytesIO(data), encoding='latin-1')
        
        new_ids = []; count = 0
        df.columns = [str(c).strip() for c in df.columns]
        for _, row in df.iterrows():
            # Robust mapping for various possible header names
            def get_val(keys):
                for k in keys:
                    if k in row and pd.notna(row[k]): return str(row[k]).strip()
                return ''

            sid = get_val(['Student_id', 'student_id', 'ID', 'Id'])
            name = get_val(['Name', 'name', 'Student Name', 'Full Name'])
            roll = get_val(['Roll Number', 'roll_number', 'Roll No', 'Roll'])
            email = get_val(['Email', 'email', 'E-mail'])
            address = get_val(['Address', 'address', 'Location'])
            
            if sid and name:
                existing = Student.query.filter_by(student_id=sid, class_id=class_id).first()
                if not existing:
                    new_student = Student(
                        student_id=sid, 
                        name=name, 
                        roll_number=roll,
                        email=email, 
                        address=address,
                        class_id=class_id
                    )
                    db.session.add(new_student)
                    db.session.flush() # Get the ID

                    # Create user login account for student
                    default_pw = roll if roll else sid
                    if not User.query.filter_by(username=sid).first():
                        st_user = User(
                            username=sid,
                            name=name,
                            role='student',
                            email=email if email else f"{sid}@student.smartattend.edu",
                            student_id=new_student.id,
                            is_active_account=True
                        )
                        st_user.set_password(default_pw)
                        db.session.add(st_user)

                    new_ids.append(str(new_student.id))
                    count += 1
        db.session.commit()
        if count > 0:
            flash(f'{count} new students imported successfully.', 'success')
            return redirect(url_for('teacher.classes', subject_id=subject_id, highlight=','.join(new_ids)))
        else:
            flash('Import complete. No new students were found (all records already existed).', 'info')
    except Exception as e:
        flash(f'Error importing file: {str(e)}', 'error')
        
    return redirect(url_for('teacher.classes', subject_id=subject_id))

@teacher_bp.route('/classes/upload-photo/<int:student_id>', methods=['POST'])
@login_required
@teacher_required
def upload_student_photo(student_id):
    from ai.detector import validate_image_quality
    student = Student.query.get_or_404(student_id)
    photos = request.files.getlist('photos')
    folder = os.path.join(Config.UPLOAD_FOLDER, 'training_images', f'student_{student_id}')
    saved_paths = []
    rejected_reasons = []

    for photo in photos:
        if photo and photo.filename and is_allowed_image(photo.filename):
            try:
                opt_path, thumb_path, unique_name = save_and_optimize_student_photo(photo, folder)
                
                # Biometric quality check
                val = validate_image_quality(opt_path, is_training=True)
                if not val['is_valid']:
                    rejected_reasons.append(f"{photo.filename}: {val['badge']}")
                    # If invalid, remove saved file
                    try:
                        if os.path.exists(opt_path): os.remove(opt_path)
                        if os.path.exists(thumb_path): os.remove(thumb_path)
                    except: pass
                    continue

                train_img = StudentTrainingImage(
                    student_id=student.id,
                    filename=unique_name,
                    filepath=opt_path
                )
                db.session.add(train_img)
                saved_paths.append(opt_path)
            except Exception as e:
                print(f"[WARN] Failed to optimize student photo: {e}")

    if saved_paths:
        try:
            from ai.recognizer import generate_face_embeddings
            # Re-generate embeddings over all cumulative valid photos
            all_imgs = StudentTrainingImage.query.filter_by(student_id=student.id).all()
            all_paths = [img.filepath for img in all_imgs if os.path.exists(img.filepath)] + saved_paths
            all_paths = list(set(all_paths))

            embeddings = generate_face_embeddings(all_paths)
            if embeddings:
                student.set_encoding(embeddings)
                student.training_status = 'Trained'
        except Exception as e:
            print(f"[WARN] Error generating embeddings: {e}")

        db.session.flush()
        student.photo_count = StudentTrainingImage.query.filter_by(student_id=student.id).count()
        db.session.commit()
        return jsonify({
            'success': True,
            'photos': student.photo_count,
            'saved': len(saved_paths),
            'rejected': rejected_reasons
        })
    elif rejected_reasons:
        return jsonify({'success': False, 'error': f"Photos rejected: {'; '.join(rejected_reasons)}"}), 400
    return jsonify({'error': 'No valid photos saved'}), 400

@teacher_bp.route('/classes/delete-photo/<int:student_id>/<filename>', methods=['POST'])
@login_required
@teacher_required
def delete_student_photo(student_id, filename):
    student = Student.query.get_or_404(student_id)
    sec_name = secure_filename(filename)

    for base_dir in [
        os.path.join(Config.UPLOAD_FOLDER, 'training_images', f'student_{student_id}'),
        os.path.join(Config.UPLOAD_FOLDER, f'student_{student_id}')
    ]:
        p = os.path.join(base_dir, sec_name)
        if os.path.exists(p):
            try: os.remove(p)
            except: pass
        thumb_p = os.path.join(base_dir, f"thumb_{sec_name}")
        if os.path.exists(thumb_p):
            try: os.remove(thumb_p)
            except: pass

    # Remove database record if exists
    StudentTrainingImage.query.filter(
        StudentTrainingImage.student_id == student.id,
        (StudentTrainingImage.filename == sec_name) | (StudentTrainingImage.filepath.like(f"%{sec_name}%"))
    ).delete(synchronize_session=False)

    remaining_count = StudentTrainingImage.query.filter_by(student_id=student.id).count()
    student.photo_count = remaining_count

    # Retrain or clear embeddings if 0 photos remain
    if remaining_count == 0:
        student.face_encoding = None
        student.training_status = 'Not Trained'
    else:
        try:
            from ai.recognizer import generate_face_embeddings
            rem_imgs = StudentTrainingImage.query.filter_by(student_id=student.id).all()
            rem_paths = [img.filepath for img in rem_imgs if os.path.exists(img.filepath)]
            if rem_paths:
                embs = generate_face_embeddings(rem_paths)
                student.set_encoding(embs)
        except Exception:
            pass

    db.session.commit()
    return jsonify({'success': True, 'photo_count': student.photo_count})
    return jsonify({'error': 'File not found'}), 404

@teacher_bp.route('/mark-attendance', methods=['GET', 'POST'])
@login_required
@teacher_required
def mark_attendance():
    approved_requests = get_approved_reqs()
    approved_subjects = get_teacher_subjects()
    
    subject_id = request.args.get('subject_id', type=int)
    today_date = datetime.now().date()
    min_window_date = today_date - timedelta(days=3)
    max_window_date = today_date
    today_str = today_date.strftime('%Y-%m-%d')
    att_date_str = request.args.get('date', today_str)
    
    # Generate 3-day window allowed date options: [today, today-1, today-2, today-3]
    window_dates = [(today_date - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(4)]
    
    # Get approved dates for this subject and filter to 3-day window
    approved_dates = []
    schedules_by_date = {} # To help UI with time slots
    if subject_id:
        for r in approved_requests:
            if r.subject_id == subject_id and r.note:
                try:
                    data = json.loads(r.note)
                    if isinstance(data, list):
                        for item in data:
                            d = item.get('date')
                            if d:
                                approved_dates.append(d)
                                schedules_by_date[d] = item.get('times', [])
                except: pass
    
    # Merge window dates
    for w_date in window_dates:
        if w_date not in approved_dates:
            approved_dates.append(w_date)
    approved_dates.sort(reverse=True)

    try:
        att_date = datetime.strptime(att_date_str, '%Y-%m-%d').date()
    except Exception:
        att_date = today_date
        att_date_str = today_str

    # 3-Day Window Validation Flag
    is_window_valid = (min_window_date <= att_date <= max_window_date)

    # Find slots for currently selected date
    current_slots = schedules_by_date.get(att_date_str, [])
    selected_slot = request.args.get('slot') or request.args.get('time')
    selected_topic = request.args.get('topic')
    selected_batch_id = request.args.get('batch_id', type=int)
    subject = None
    practical_batches = []
    selected_batch = None
    student_data = []
    is_processed = False
    is_finalized = False
    
    # Check for annotated attendance image and summary
    annotated_image_url = None
    attendance_summary = None
    if subject_id:
        subject = Subject.query.get(subject_id)
        if subject:
            practical_batches = PracticalBatch.query.filter_by(
                subject_id=subject.id, class_id=subject.class_id, is_archived=False
            ).order_by(PracticalBatch.batch_index.asc()).all()
            if selected_batch_id:
                selected_batch = next((b for b in practical_batches if b.id == selected_batch_id), None)
                if not selected_batch:
                    flash("Invalid practical batch selected for this subject.", "error")
                    return redirect(url_for('teacher.mark_attendance', subject_id=subject.id, date=att_date_str))

            # Add timetable slots for this subject
            tt_entries = TimetableEntry.query.filter_by(subject_id=subject.id, is_active=True).all()
            for tte in tt_entries:
                if selected_batch and tte.batch_id and tte.batch_id != selected_batch.id:
                    continue
                if tte.slot_label not in current_slots:
                    current_slots.append(tte.slot_label)
                if tte.time_range not in current_slots:
                    current_slots.append(tte.time_range)

            if selected_batch:
                students = selected_batch.active_students
                records = AttendanceRecord.query.filter_by(
                    subject_id=subject_id, date=att_date, batch_id=selected_batch.id
                ).all()
            else:
                students = Student.query.filter_by(class_id=subject.class_id).all()
                records = AttendanceRecord.query.filter_by(subject_id=subject_id, date=att_date).filter(
                    AttendanceRecord.batch_id.is_(None)
                ).all()
                if not records:
                    records = AttendanceRecord.query.filter_by(subject_id=subject_id, date=att_date).all()
            record_map = {r.student_id: r for r in records}
            
            if records:
                is_processed = True
                if not selected_slot:
                    existing_slot = next((r.time_slot for r in records if r.time_slot), None)
                    if existing_slot:
                        selected_slot = existing_slot
                if not selected_topic:
                    existing_topic = next((r.topic_covered for r in records if r.topic_covered), None)
                    if existing_topic:
                        selected_topic = existing_topic

            is_finalized = not is_window_valid # Lock if date is outside 3-day window
            
            present_students = []
            for s in students:
                rec = record_map.get(s.id)
                is_pres = rec.status == 'present' if rec else False
                conf = int((rec.ai_confidence or 0) * 100) if rec else 0
                if is_pres:
                    present_students.append({
                        'name': s.name,
                        'student_id': s.student_id,
                        'confidence': conf
                    })
                stats = s.calculate_attendance_stats(subject_id=subject.id if subject else None)
                is_borderline = is_pres and (50 <= conf <= 58)
                student_data.append({
                    'obj': s,
                    'is_present': is_pres,
                    'confidence': conf,
                    'is_borderline': is_borderline,
                    'attendance_pct': stats['percentage'],
                    'is_defaulter': stats['is_defaulter'],
                    'method': rec.method if rec else None,
                    'remark': rec.remark if rec else None,
                    'is_finalized': is_finalized,
                    'department_name': s.effective_department_name,
                    'department_code': s.department_code,
                    'roll_number': s.roll_number or s.student_id
                })

            # Look for annotated session image
            session_folder = os.path.join(Config.UPLOAD_FOLDER, 'sessions', f'{subject_id}_{att_date_str}')
            if os.path.exists(session_folder):
                ann_files = [f for f in os.listdir(session_folder) if f.startswith('annotated_') and f.lower().endswith(('.jpg', '.jpeg', '.png', '.webp'))]
                if ann_files:
                    annotated_image_url = url_for('teacher.get_session_annotated_photo', subject_id=subject_id, date_str=att_date_str, filename=ann_files[-1])

                summary_file = os.path.join(session_folder, 'ai_summary.json')
                if os.path.exists(summary_file):
                    try:
                        with open(summary_file, 'r') as sf:
                            attendance_summary = json.load(sf)
                    except Exception:
                        pass

            if not attendance_summary and is_processed:
                attendance_summary = {
                    'total_faces': len(present_students),
                    'recognized_count': len(present_students),
                    'unknown_count': 0,
                    'total_present': len(present_students),
                    'total_absent': len(students) - len(present_students),
                    'total_students': len(students),
                    'recognized': [{'name': s['name'], 'student_id': s['student_id'], 'confidence': s['confidence']} for s in present_students],
                    'unknown': []
                }

    if request.method == 'POST':
        subject_id = request.form.get('subject_id', type=int)
        batch_id = request.form.get('batch_id', type=int)
        attendance_date = request.form.get('date')
        lecture_time = request.form.get('time')
        photos = request.files.getlist('photos')
        is_retry = request.form.get('retry') == '1'
        
        if not subject_id or not attendance_date or not photos:
            flash('Please select a subject and upload photos.', 'error')
            return redirect(url_for('teacher.mark_attendance', subject_id=subject_id, date=attendance_date, batch_id=batch_id))
            
        att_date_obj = datetime.strptime(attendance_date, '%Y-%m-%d').date()
        if not (min_window_date <= att_date_obj <= max_window_date):
            flash(f'⚠️ Attendance Window Closed! Teachers can only mark or edit attendance within the 3-day window ({min_window_date.strftime("%d %b")} to {max_window_date.strftime("%d %b %Y")}). Older dates are locked.', 'error')
            return redirect(url_for('teacher.mark_attendance', subject_id=subject_id, date=attendance_date, batch_id=batch_id))

        subject = Subject.query.get_or_404(subject_id)
        batch_obj = None
        if batch_id:
            batch_obj = PracticalBatch.query.get(batch_id)
            if not batch_obj or batch_obj.subject_id != subject.id or batch_obj.class_id != subject.class_id or batch_obj.is_archived:
                flash('Invalid practical batch for this subject.', 'error')
                return redirect(url_for('teacher.mark_attendance', subject_id=subject_id, date=attendance_date))
            students = batch_obj.active_students
        else:
            students = Student.query.filter_by(class_id=subject.class_id).all()
        
        folder_suffix = f'{subject_id}_{attendance_date}_b{batch_id}' if batch_id else f'{subject_id}_{attendance_date}'
        session_folder = os.path.join(Config.UPLOAD_FOLDER, 'sessions', folder_suffix)
        os.makedirs(session_folder, exist_ok=True)
        for photo in photos:
            if photo and photo.filename:
                path = os.path.join(session_folder, secure_filename(photo.filename))
                photo.save(path)
        
        # Collect all photos uploaded in this session for cumulative multi-photo recognition
        all_session_photos = [
            os.path.join(session_folder, f) for f in os.listdir(session_folder)
            if f.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')) and not f.startswith('annotated_')
        ]
        try:
            from ai.recognizer import process_attendance
            res_raw = process_attendance(all_session_photos, students, deep_scan=is_retry)
            if isinstance(res_raw, dict) and 'records' in res_raw:
                results = res_raw['records']
                ai_summary = res_raw.get('summary', {})
            else:
                results = res_raw
                ai_summary = {}

            # Persist summary for presentation
            try:
                with open(os.path.join(session_folder, 'ai_summary.json'), 'w') as sf:
                    json.dump(ai_summary, sf, indent=2)
            except Exception as se:
                print(f"Failed to write ai_summary.json: {se}")
        except Exception as e:
            import traceback
            traceback.print_exc()
            flash(f'AI processing error: {str(e)}. Please try again or use manual entry.', 'error')
            return redirect(url_for('teacher.mark_attendance', subject_id=subject_id, date=attendance_date))
            
        att_date_obj = datetime.strptime(attendance_date, '%Y-%m-%d').date()
        alloc_ver = batch_obj.config.active_version if (batch_obj and batch_obj.config) else None
        offering_obj = CourseOffering.query.filter_by(subject_id=subject_id, class_id=subject.class_id, is_active=True).first()
        cls_obj = subject.class_ref
        rec_ay_id = offering_obj.academic_year_id if offering_obj else (cls_obj.academic_year_id if cls_obj else None)
        rec_sem = offering_obj.semester_number if offering_obj else (cls_obj.semester_number if cls_obj else None)
        for s in students:
            res = results.get(s.id, {'status': 'absent', 'confidence': 0.0})
            rec_q = AttendanceRecord.query.filter_by(student_id=s.id, subject_id=subject_id, date=att_date_obj)
            if batch_obj:
                rec_q = rec_q.filter_by(batch_id=batch_obj.id)
            else:
                rec_q = rec_q.filter(AttendanceRecord.batch_id.is_(None))
            existing = rec_q.first()
            
            if existing:
                # Do not overwrite manual approval / OD attendance if marked present with a remark
                if existing.is_manual_override and existing.remark and existing.status == 'present':
                    continue
                existing.status = res['status']
                existing.ai_confidence = res.get('confidence', 0.0)
                existing.method = 'yolo' if not is_retry else 'yolo (deep)'
                if lecture_time:
                    existing.time_slot = lecture_time
            else:
                curr_enr = StudentAcademicEnrollment.query.filter_by(student_id=s.id, is_current=True).first()
                db.session.add(AttendanceRecord(
                    student_id=s.id,
                    subject_id=subject_id,
                    date=att_date_obj,
                    time_slot=lecture_time,
                    status=res['status'],
                    marked_by=current_user.id,
                    method='yolo' if not is_retry else 'yolo (deep)',
                    ai_confidence=res.get('confidence', 0.0),
                    batch_id=batch_obj.id if batch_obj else None,
                    allocation_version=alloc_ver,
                    enrollment_id=curr_enr.id if curr_enr else None,
                    course_offering_id=offering_obj.id if offering_obj else None,
                    academic_year_id=rec_ay_id,
                    semester_number=rec_sem
                ))
        db.session.commit()
        flash('Classroom images processed and attendance marked!' if not is_retry else 'Deep Scan completed with higher precision!', 'success')
        return redirect(url_for('teacher.mark_attendance', subject_id=subject_id, date=attendance_date, batch_id=batch_id))

    departments = Department.query.order_by(func.lower(Department.name).asc()).all()
    return render_template('teacher/mark_attendance.html', 
                           approved_subjects=approved_subjects, 
                           approved_dates=approved_dates,
                           current_slots=current_slots,
                           selected_slot=selected_slot,
                           selected_topic=selected_topic,
                           departments=departments,
                           subject=subject, 
                           practical_batches=practical_batches,
                           selected_batch=selected_batch,
                           student_data=student_data, 
                           att_date=att_date_str,
                           is_processed=is_processed,
                           is_finalized=is_finalized,
                           is_window_valid=is_window_valid,
                           window_min=min_window_date.strftime('%Y-%m-%d'),
                           window_max=max_window_date.strftime('%Y-%m-%d'),
                           today=today_str,
                           annotated_image_url=annotated_image_url,
                           attendance_summary=attendance_summary)


def run_attendance_background_job(job_id, app, teacher_id, subject_id, att_date_obj, lecture_time, all_session_photos, is_retry, batch_id=None):
    with app.app_context():
        try:
            subject = Subject.query.get(subject_id)
            if not subject:
                attendance_jobs.fail_job(job_id, f"Subject with ID {subject_id} not found.")
                return

            batch_obj = None
            if batch_id:
                batch_obj = PracticalBatch.query.get(batch_id)
                if not batch_obj or batch_obj.subject_id != subject.id or batch_obj.class_id != subject.class_id or batch_obj.is_archived:
                    attendance_jobs.fail_job(job_id, "Invalid practical batch for this subject.")
                    return
                students = batch_obj.active_students
            else:
                students = Student.query.filter_by(class_id=subject.class_id).all()
            if not students:
                attendance_jobs.fail_job(job_id, "No students enrolled in this class or batch.")
                return

            def progress_cb(pct, msg):
                attendance_jobs.update_job(job_id, pct, msg)

            from ai.recognizer import process_attendance
            res_raw = process_attendance(
                all_session_photos,
                students,
                deep_scan=is_retry,
                progress_callback=progress_cb
            )

            if isinstance(res_raw, dict) and 'records' in res_raw:
                results = res_raw['records']
                ai_summary = res_raw.get('summary', {})
            else:
                results = res_raw
                ai_summary = {}

            # Persist summary for presentation
            if all_session_photos:
                try:
                    s_folder = os.path.dirname(all_session_photos[0])
                    with open(os.path.join(s_folder, 'ai_summary.json'), 'w') as sf:
                        json.dump(ai_summary, sf, indent=2)
                except Exception as se:
                    print(f"Failed to write ai_summary.json in job: {se}")

            progress_cb(90, "Recording results into database...")
            present_count = 0
            alloc_ver = batch_obj.config.active_version if (batch_obj and batch_obj.config) else None
            offering_obj = CourseOffering.query.filter_by(subject_id=subject_id, class_id=subject.class_id, is_active=True).first()
            cls_obj = subject.class_ref
            rec_ay_id = offering_obj.academic_year_id if offering_obj else (cls_obj.academic_year_id if cls_obj else None)
            rec_sem = offering_obj.semester_number if offering_obj else (cls_obj.semester_number if cls_obj else None)
            for s in students:
                res = results.get(s.id, {'status': 'absent', 'confidence': 0.0})
                if res['status'] == 'present':
                    present_count += 1

                rec_q = AttendanceRecord.query.filter_by(student_id=s.id, subject_id=subject_id, date=att_date_obj)
                if batch_obj:
                    rec_q = rec_q.filter_by(batch_id=batch_obj.id)
                else:
                    rec_q = rec_q.filter(AttendanceRecord.batch_id.is_(None))
                existing = rec_q.first()
                if existing:
                    # Do not overwrite manual approval / OD attendance if marked present with a remark
                    if existing.is_manual_override and existing.remark and existing.status == 'present':
                        continue
                    existing.status = res['status']
                    existing.ai_confidence = res.get('confidence', 0.0)
                    existing.method = 'yolo' if not is_retry else 'yolo (deep)'
                    if lecture_time:
                        existing.time_slot = lecture_time
                else:
                    curr_enr = StudentAcademicEnrollment.query.filter_by(student_id=s.id, is_current=True).first()
                    db.session.add(AttendanceRecord(
                        student_id=s.id,
                        subject_id=subject_id,
                        date=att_date_obj,
                        time_slot=lecture_time,
                        status=res['status'],
                        marked_by=teacher_id,
                        method='yolo' if not is_retry else 'yolo (deep)',
                        ai_confidence=res.get('confidence', 0.0),
                        batch_id=batch_obj.id if batch_obj else None,
                        allocation_version=alloc_ver,
                        enrollment_id=curr_enr.id if curr_enr else None,
                        course_offering_id=offering_obj.id if offering_obj else None,
                        academic_year_id=rec_ay_id,
                        semester_number=rec_sem
                    ))

            db.session.commit()
            redir = f"/teacher/mark-attendance?subject_id={subject_id}&date={att_date_obj.strftime('%Y-%m-%d')}"
            if batch_obj:
                redir += f"&batch_id={batch_obj.id}"
            attendance_jobs.complete_job(job_id, {
                'total_students': len(students),
                'present_count': present_count,
                'absent_count': len(students) - present_count,
                'ai_summary': ai_summary,
                'redirect_url': redir
            })
        except Exception as e:
            import traceback
            traceback.print_exc()
            attendance_jobs.fail_job(job_id, str(e))


@teacher_bp.route('/session-annotated-photo/<int:subject_id>/<date_str>/<filename>')
@login_required
def get_session_annotated_photo(subject_id, date_str, filename):
    session_folder = os.path.join(Config.UPLOAD_FOLDER, 'sessions', f'{subject_id}_{date_str}')
    file_path = os.path.join(session_folder, secure_filename(filename))
    if os.path.exists(file_path):
        mimetype = 'image/webp' if filename.lower().endswith('.webp') else 'image/jpeg'
        return send_file(file_path, mimetype=mimetype)
    return ('Annotated image not found', 404)


@teacher_bp.route('/mark-attendance-async', methods=['POST'])
@login_required
@teacher_required
def mark_attendance_async():
    from flask import current_app
    subject_id = request.form.get('subject_id', type=int)
    batch_id = request.form.get('batch_id', type=int)
    attendance_date = request.form.get('date')
    lecture_time = request.form.get('time')
    photos = request.files.getlist('photos')
    is_retry = request.form.get('retry') == '1'

    if not subject_id or not attendance_date:
        return jsonify({'success': False, 'error': 'Please select a subject and valid date.'}), 400

    try:
        att_date_obj = datetime.strptime(attendance_date, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'success': False, 'error': 'Invalid date format.'}), 400

    folder_suffix = f'{subject_id}_{attendance_date}_b{batch_id}' if batch_id else f'{subject_id}_{attendance_date}'
    session_folder = os.path.join(Config.UPLOAD_FOLDER, 'sessions', folder_suffix)
    os.makedirs(session_folder, exist_ok=True)

    if photos and len(photos) > 0 and photos[0].filename:
        for photo in photos:
            if photo and photo.filename:
                path = os.path.join(session_folder, secure_filename(photo.filename))
                photo.save(path)

    all_session_photos = [
        os.path.join(session_folder, f) for f in os.listdir(session_folder)
        if f.lower().endswith(('.png', '.jpg', '.jpeg', '.webp'))
    ]

    if not all_session_photos:
        return jsonify({'success': False, 'error': 'No classroom photos uploaded for this session.'}), 400

    job_id = attendance_jobs.create_job()
    app = current_app._get_current_object()
    teacher_id = current_user.id

    attendance_jobs.submit_task(
        run_attendance_background_job,
        job_id, app, teacher_id, subject_id, att_date_obj, lecture_time, all_session_photos, is_retry, batch_id
    )

    return jsonify({'success': True, 'job_id': job_id})


@teacher_bp.route('/attendance-job-status/<job_id>', methods=['GET'])
@login_required
@teacher_required
def attendance_job_status(job_id):
    job = attendance_jobs.get_job(job_id)
    if not job:
        return jsonify({'success': False, 'error': 'Job not found'}), 404
    return jsonify({'success': True, 'job': job})

@teacher_bp.route('/finalize-attendance', methods=['POST'])
@login_required
@teacher_required
def finalize_attendance():
    subject_id = request.form.get('subject_id', type=int)
    att_date = request.form.get('date')
    if not subject_id or not att_date:
        return jsonify({'success': False, 'error': 'Missing parameters'})
    
    date_obj = datetime.strptime(att_date, '%Y-%m-%d').date()
    records = AttendanceRecord.query.filter_by(subject_id=subject_id, date=date_obj).all()
    
    for r in records:
        r.is_finalized = True
    db.session.commit()
    
    flash('Attendance session finalized and locked. Analytics updated.', 'success')
    return jsonify({'success': True})

@teacher_bp.route('/records')
@login_required
@teacher_required
def records():
    subjects = get_teacher_subjects()
    approved_subject_ids = [s.id for s in subjects]
    
    selected_subject_id = request.args.get('subject_id', type=int)
    from_date = request.args.get('from_date')
    to_date = request.args.get('to_date')
    
    # Session History (Unique lecture sessions)
    session_query = db.session.query(
        AttendanceRecord.date, 
        AttendanceRecord.time_slot, 
        AttendanceRecord.subject_id,
        Subject.name.label('subject_name'),
        db.func.count(AttendanceRecord.id).label('total_count'),
        db.func.sum(db.case((AttendanceRecord.status == 'present', 1), else_=0)).label('present_count'),
        db.func.sum(db.case(((AttendanceRecord.method == 'approved') | (AttendanceRecord.remark.isnot(None)), 1), else_=0)).label('approved_count')
    ).join(Subject).filter(AttendanceRecord.subject_id.in_(approved_subject_ids))
    
    if selected_subject_id:
        session_query = session_query.filter(AttendanceRecord.subject_id == selected_subject_id)
    if from_date:
        session_query = session_query.filter(AttendanceRecord.date >= datetime.strptime(from_date, '%Y-%m-%d').date())
    if to_date:
        session_query = session_query.filter(AttendanceRecord.date <= datetime.strptime(to_date, '%Y-%m-%d').date())
        
    sessions = session_query.group_by(AttendanceRecord.date, AttendanceRecord.time_slot, AttendanceRecord.subject_id).order_by(AttendanceRecord.date.desc()).all()
    
    # Student Summary
    student_data = []
    if selected_subject_id:
        subject = Subject.query.get(selected_subject_id)
        students = Student.query.filter_by(class_id=subject.class_id).all()
        all_records = AttendanceRecord.query.filter_by(subject_id=selected_subject_id).all()
        for s in students:
            s_records = [r for r in all_records if r.student_id == s.id]
            present = sum(1 for r in s_records if r.status == 'present')
            total = len(s_records)
            pct = round((present / total * 100) if total else 0, 1)
            student_data.append({
                'student': s,
                'subject': subject,
                'present': present,
                'total': total,
                'pct': pct
            })

    return render_template('teacher/records.html', 
                           subjects=subjects, 
                           selected_subject=selected_subject_id, 
                           from_date=from_date, 
                           to_date=to_date, 
                           sessions=sessions,
                           records=student_data)

@teacher_bp.route('/delete-session', methods=['POST'])
@login_required
@teacher_required
def delete_session():
    data = request.json
    subject_id = data.get('subject_id')
    date_str = data.get('date')
    time_slot = data.get('time_slot')
    
    if not all([subject_id, date_str]):
        return jsonify({'success': False, 'error': 'Missing parameters'})
        
    date_obj = datetime.strptime(date_str, '%Y-%m-%d').date()
    
    # Delete all records for this specific session
    AttendanceRecord.query.filter_by(
        subject_id=subject_id, 
        date=date_obj, 
        time_slot=time_slot
    ).delete()
    
    db.session.commit()
    return jsonify({'success': True})

@teacher_bp.route('/records/export')
@login_required
@teacher_required
def export_records():
    subjects = get_teacher_subjects()
    approved_subject_ids = [s.id for s in subjects]
    selected_subject_id = request.args.get('subject_id', type=int)
    date_filter = request.args.get('date')
    if not selected_subject_id or selected_subject_id not in approved_subject_ids:
        flash('Invalid subject.', 'error'); return redirect(url_for('teacher.records'))
    subject = Subject.query.get(selected_subject_id)
    students = Student.query.filter_by(class_id=subject.class_id).all()
    
    output = io.StringIO(); writer = csv.writer(output)
    
    if date_filter:
        try:
            d_obj = datetime.strptime(date_filter, '%Y-%m-%d').date()
            day_records = AttendanceRecord.query.filter_by(subject_id=selected_subject_id, date=d_obj).all()
            d_map = {r.student_id: r for r in day_records}
            writer.writerow(['Roll No', 'Name', 'Date', 'Status', 'Method', 'Remark'])
            for s in students:
                rec = d_map.get(s.id)
                status_val = rec.status.upper() if rec else 'NOT MARKED'
                method_val = rec.method.upper() if rec and rec.method else '-'
                remark_val = rec.remark if rec and rec.remark else ''
                writer.writerow([s.student_id, s.name, date_filter, status_val, method_val, remark_val])
            output.seek(0)
            return send_file(io.BytesIO(output.getvalue().encode()), mimetype='text/csv', as_attachment=True, download_name=f'{subject.code or subject.name}_{date_filter}_attendance.csv')
        except Exception:
            pass

    records_q = AttendanceRecord.query.filter_by(subject_id=selected_subject_id).all()
    writer.writerow(['Roll No', 'Name', 'Present', 'Absent', 'Total Lectures', 'Percentage', 'Grade'])
    for s in students:
        s_records = [r for r in records_q if r.student_id == s.id]
        present = sum(1 for r in s_records if r.status == 'present'); total = len(s_records)
        pct = round((present / total * 100) if total else 0, 1)
        writer.writerow([s.student_id, s.name, present, total - present, total, f'{pct}%', 'A' if pct >= 85 else 'B' if pct >= 75 else 'C' if pct >= 60 else 'F'])
    output.seek(0)
    return send_file(io.BytesIO(output.getvalue().encode()), mimetype='text/csv', as_attachment=True, download_name=f'{subject.code or subject.name}_attendance.csv')

@teacher_bp.route('/monthly-report')
@login_required
@teacher_required
def monthly_report():
    approved_requests = get_approved_reqs()
    approved_subject_ids = [r.subject_id for r in approved_requests]
    approved_subjects = Subject.query.filter(Subject.id.in_(approved_subject_ids)).all() if approved_subject_ids else []
    selected_subject_id = request.args.get('subject_id', type=int); month_str = request.args.get('month')
    report_data = None; heatmap_data = {}; student_summary = []
    if selected_subject_id and month_str:
        try:
            month_date = datetime.strptime(month_str, '%Y-%m')
            import calendar; days_in_month = calendar.monthrange(month_date.year, month_date.month)[1]
            subject = Subject.query.get(selected_subject_id)
            students = Student.query.filter_by(class_id=subject.class_id).all()
            month_records = AttendanceRecord.query.filter(AttendanceRecord.subject_id == selected_subject_id, db.extract('year', AttendanceRecord.date) == month_date.year, db.extract('month', AttendanceRecord.date) == month_date.month).all()
            below_75 = 0
            for s in students:
                s_records = [r for r in month_records if r.student_id == s.id]
                present = sum(1 for r in s_records if r.status == 'present'); total = len(s_records)
                pct = round((present / total * 100) if total else 0, 1)
                if pct < 75: below_75 += 1
                student_summary.append({'student_id': s.student_id, 'name': s.name, 'present': present, 'absent': total - present, 'total': total, 'percentage': pct, 'grade': 'A' if pct >= 85 else 'B' if pct >= 75 else 'C' if pct >= 60 else 'F'})
            avg_present = sum(s['present'] for s in student_summary)
            total_possible = len(students) * days_in_month
            avg_rate = round((avg_present / total_possible * 100) if total_possible else 0, 1)
            from collections import defaultdict; daily_counts = defaultdict(int)
            for r in month_records:
                if r.status == 'present': daily_counts[r.date.day] += 1
            heatmap_data = {str(d): daily_counts[d] for d in range(1, days_in_month + 1)}
            report_data = {'subject': subject, 'month': month_date, 'days_in_month': days_in_month, 'total_students': len(students), 'below_75': below_75, 'avg_rate': avg_rate}
        except Exception as e:
            flash(f'Error: {e}', 'error')
    return render_template('teacher/monthly_report.html', approved_subjects=approved_subjects, selected_subject_id=selected_subject_id, month_str=month_str, report_data=report_data, heatmap_data=json.dumps(heatmap_data), student_summary=student_summary)

@teacher_bp.route('/student_photos/<int:student_id>')
@login_required
@teacher_required
def student_photos(student_id):
    student = Student.query.get_or_404(student_id)
    folder = os.path.join(Config.UPLOAD_FOLDER, 'training_images', f'student_{student_id}')
    if not os.path.exists(folder):
        folder = os.path.join(Config.UPLOAD_FOLDER, f'student_{student_id}')
    photos = []
    if os.path.exists(folder):
        photos = [f for f in os.listdir(folder) if f.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')) and not f.startswith('thumb_')]
    return jsonify({'photos': photos})

@teacher_bp.route('/student_photo/<int:student_id>/<filename>')
def serve_student_photo(student_id, filename):
    sec_name = secure_filename(filename)
    folder = os.path.join(Config.UPLOAD_FOLDER, 'training_images', f'student_{student_id}')
    file_path = os.path.join(folder, sec_name)
    if not os.path.exists(file_path):
        folder = os.path.join(Config.UPLOAD_FOLDER, f'student_{student_id}')
        file_path = os.path.join(folder, sec_name)

    if os.path.exists(file_path):
        mimetype = 'image/webp' if sec_name.lower().endswith('.webp') else None
        return send_file(file_path, mimetype=mimetype)
    return ('Photo not found', 404)

@teacher_bp.route('/api/subject_divisions/<int:subject_id>')
@login_required
@teacher_required
def api_subject_divisions(subject_id):
    subject = Subject.query.get_or_404(subject_id)
    dept = subject.class_ref.department
    related_subjects = Subject.query.join(Class).filter(Subject.name == subject.name, Class.department_id == dept.id).all()
    
    divisions = []
    for s in related_subjects:
        divisions.append({
            'subject_id': s.id,
            'class_id': s.class_id,
            'name': f"{dept.name} - {s.class_ref.section}" if s.class_ref.section else s.class_ref.name
        })
    return jsonify({
        'department_name': dept.name,
        'subject_name': subject.name,
        'divisions': divisions
    })

@teacher_bp.route('/api/approved_schedules/<int:subject_id>')
@login_required
@teacher_required
def api_approved_schedules(subject_id):
    # Find the approved request for this subject and teacher
    req = ApprovalRequest.query.filter_by(teacher_id=current_user.id, subject_id=subject_id, status='approved').first()
    if not req:
        # Check if it was assigned directly (assigned subjects don't have approval requests sometimes)
        subject = Subject.query.get_or_404(subject_id)
        if subject.teacher_id == current_user.id:
            # For assigned subjects, allow any date (or default to current week)
            return jsonify({'dates': [], 'is_unrestricted': True})
        return jsonify({'error': 'Not authorized'}), 403
    
    try:
        # The 'note' field contains the JSON list of schedules/dates
        schedules = json.loads(req.note) if req.note else []
        return jsonify({'schedules': schedules, 'is_unrestricted': False})
    except:
        return jsonify({'schedules': [], 'is_unrestricted': True})

@teacher_bp.route('/api/mark-attendance-manual', methods=['POST'])
@login_required
@teacher_required
def mark_attendance_manual():
    data = request.json or {}
    sid = data.get('student_id')
    sub_id = data.get('subject_id')
    date_str = data.get('date')
    status = data.get('status') # 'present' or 'absent'
    remark = data.get('remark')
    if remark is not None:
        remark = str(remark).strip()
        if not remark:
            remark = None
    method = data.get('method')
    
    if not all([sid, sub_id, date_str, status]):
        return jsonify({'error': 'Missing required fields (student_id, subject_id, date, status)'}), 400

    # Authorization check: Teacher must be assigned to subject, or be class teacher / HOD / Admin
    is_privileged = getattr(current_user, 'role', '') in ('admin', 'principal', 'hod')
    subject = Subject.query.get(sub_id) if sub_id else None
    
    is_assigned_subject_teacher = False
    is_class_teacher = False
    if subject and hasattr(current_user, 'id'):
        if subject.teacher_id == current_user.id:
            is_assigned_subject_teacher = True
        elif SubjectTeacherAssignment.query.filter_by(subject_id=sub_id, teacher_id=current_user.id, is_active=True).first():
            is_assigned_subject_teacher = True
        elif ApprovalRequest.query.filter_by(teacher_id=current_user.id, subject_id=sub_id, status='approved').first():
            is_assigned_subject_teacher = True

        from models import ClassTeacherAssignment
        cta = ClassTeacherAssignment.query.filter_by(class_id=subject.class_id, teacher_id=current_user.id, is_active=True).first()
        if cta:
            is_class_teacher = True

    if not (is_privileged or is_assigned_subject_teacher or is_class_teacher):
        return jsonify({'error': 'Unauthorized: Only the assigned subject teacher (or class teacher) can mark attendance for this subject.'}), 403
        
    today_date = datetime.now().date()
    min_window_date = today_date - timedelta(days=3)
    max_window_date = today_date
    try:
        att_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except Exception:
        return jsonify({'error': 'Invalid date format. Expected YYYY-MM-DD.'}), 400

    if not (min_window_date <= att_date <= max_window_date):
        return jsonify({'error': '⚠️ Attendance Window Closed! Teachers can only edit attendance within the 3-day window.'}), 403
        
    existing = AttendanceRecord.query.filter_by(student_id=sid, subject_id=sub_id, date=att_date).first()
    
    effective_method = method if method else ('approved' if remark else 'manual')

    if existing:
        existing.status = status
        existing.is_manual_override = True
        existing.marked_by = current_user.id
        existing.method = effective_method
        existing.remark = remark
    else:
        db.session.add(AttendanceRecord(
            student_id=sid,
            subject_id=sub_id,
            date=att_date,
            status=status,
            marked_by=current_user.id,
            is_manual_override=True,
            method=effective_method,
            remark=remark
        ))
    
    db.session.commit()
    return jsonify({
        'success': True,
        'status': status,
        'method': effective_method,
        'remark': remark
    })


@teacher_bp.route('/api/mark-attendance-bulk', methods=['POST'])
@login_required
@teacher_required
def mark_attendance_bulk():
    """
    CyberVidya Bulk Attendance Marking API:
    Supports 1-click 'Mark All Present', 'Mark All Absent', or full roster roll-call saving.
    Includes lecture slot, topic covered, and OD/Hackathon remarks.
    """
    data = request.json or {}
    sub_id = data.get('subject_id')
    date_str = data.get('date')
    slot = data.get('slot') or data.get('period')
    topic_covered = data.get('topic_covered', '').strip() if data.get('topic_covered') else None
    records_list = data.get('records', [])

    if not sub_id or not date_str:
        return jsonify({'error': 'Missing subject_id or date.'}), 400

    subject = Subject.query.get(sub_id)
    if not subject:
        return jsonify({'error': 'Subject not found.'}), 404

    # Authorization Check: Privileged (admin/HOD), assigned subject teacher, or active class teacher
    is_privileged = getattr(current_user, 'role', '') in ('admin', 'principal', 'hod')
    is_assigned = (subject.teacher_id == current_user.id) or \
        bool(SubjectTeacherAssignment.query.filter_by(subject_id=sub_id, teacher_id=current_user.id, is_active=True).first()) or \
        bool(ApprovalRequest.query.filter_by(teacher_id=current_user.id, subject_id=sub_id, status='approved').first())
    is_ct = bool(ClassTeacherAssignment.query.filter_by(class_id=subject.class_id, teacher_id=current_user.id, is_active=True).first())

    if not (is_privileged or is_assigned or is_ct):
        return jsonify({'error': 'Unauthorized: You are not authorized to mark attendance for this subject.'}), 403

    today_date = datetime.now().date()
    min_window = today_date - timedelta(days=3)
    max_window = today_date
    try:
        att_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except Exception:
        return jsonify({'error': 'Invalid date format. Expected YYYY-MM-DD.'}), 400

    if not (min_window <= att_date <= max_window):
        return jsonify({'error': 'Attendance window closed. Marking is restricted to the 3-day window.'}), 403

    updated_count = 0
    present_count = 0
    absent_count = 0
    od_count = 0

    for item in records_list:
        sid = item.get('student_id')
        if not sid:
            continue
        status = item.get('status', 'absent')
        remark = item.get('remark', '').strip() if item.get('remark') else None
        method = 'approved' if remark else 'cybervidya_manual'

        if status == 'present':
            present_count += 1
        else:
            absent_count += 1
        if remark:
            od_count += 1

        existing = AttendanceRecord.query.filter_by(student_id=sid, subject_id=sub_id, date=att_date).first()
        if existing:
            existing.status = status
            existing.method = method
            existing.remark = remark
            existing.is_manual_override = True
            existing.marked_by = current_user.id
            if slot:
                existing.time_slot = slot
            if topic_covered:
                existing.topic_covered = topic_covered
        else:
            new_rec = AttendanceRecord(
                student_id=sid,
                subject_id=sub_id,
                date=att_date,
                status=status,
                method=method,
                remark=remark,
                is_manual_override=True,
                marked_by=current_user.id,
                time_slot=slot,
                topic_covered=topic_covered
            )
            db.session.add(new_rec)
        updated_count += 1

    db.session.commit()

    # Record system audit trail
    try:
        from models import AuditLog
        log = AuditLog(
            user_id=current_user.id,
            action='CYBERVIDYA_ATTENDANCE_MARKED',
            target_entity='AttendanceRecord',
            details=f"CyberVidya attendance marked for subject ID {sub_id} ({subject.name}) on {date_str}. Total: {updated_count}, Present: {present_count}, Absent: {absent_count}, OD: {od_count}."
        )
        db.session.add(log)
        db.session.commit()
    except Exception:
        pass

    return jsonify({
        'success': True,
        'total_updated': updated_count,
        'present_count': present_count,
        'absent_count': absent_count,
        'od_count': od_count,
        'topic_covered': topic_covered,
        'slot': slot
    })


# =====================================================================
# TEACHER STUDENT PHOTO VERIFICATION QUEUE & REVIEW ACTIONS
# =====================================================================

def verify_teacher_csrf():
    """Validates CSRF token for teacher state-changing requests."""
    from flask import current_app
    if not current_app.config.get('WTF_CSRF_ENABLED', True) or current_app.config.get('TESTING', False):
        return True, None
    from flask_wtf.csrf import validate_csrf
    token = request.form.get('csrf_token') or request.headers.get('X-CSRFToken') or request.headers.get('X-CSRF-Token')
    if not token:
        return False, "CSRF token missing from request."
    try:
        validate_csrf(token)
        return True, None
    except Exception as e:
        return False, f"CSRF validation failed: {str(e)}"


@teacher_bp.route('/photo-verifications')
@login_required
@teacher_required
def photo_verifications():
    """
    Teacher review queue:
    - Strictly displays verification requests from classes assigned to the current teacher.
    - Displays student name, roll number, branch, year, division, upload date, photo previews, image count.
    - Status filter: ALL, PENDING_TEACHER, RESUBMISSION_REQUIRED, TEACHER_APPROVED, REJECTED.
    """
    # 1. Authoritative assigned classes lookup
    active_assignments = ClassTeacherAssignment.query.filter_by(teacher_id=current_user.id, is_active=True).all()
    assigned_class_ids = [a.class_id for a in active_assignments]
    assigned_classes = [a.class_ref for a in active_assignments if a.class_ref]

    # Admins can view all classes as superusers
    if current_user.role == 'admin':
        assigned_classes = Class.query.all()
        assigned_class_ids = [c.id for c in assigned_classes]

    status_filter = request.args.get('status', 'PENDING_TEACHER').strip().upper()
    valid_statuses = {'ALL', 'PENDING_TEACHER', 'RESUBMISSION_REQUIRED', 'TEACHER_APPROVED', 'REJECTED'}
    if status_filter not in valid_statuses:
        status_filter = 'ALL'

    # 2. Query requests for assigned classes (exclude unsubmitted student drafts)
    base_query = PhotoVerificationRequest.query.filter(
        PhotoVerificationRequest.class_id.in_(assigned_class_ids or [0]),
        PhotoVerificationRequest.status != 'DRAFT'
    )

    # 3. Calculate category counts
    counts = {
        'all': base_query.count(),
        'pending': base_query.filter(PhotoVerificationRequest.status == 'PENDING_TEACHER').count(),
        'resubmit': base_query.filter(PhotoVerificationRequest.status == 'RESUBMISSION_REQUIRED').count(),
        'approved': base_query.filter(PhotoVerificationRequest.status == 'TEACHER_APPROVED').count(),
        'rejected': base_query.filter(PhotoVerificationRequest.status == 'REJECTED').count()
    }

    if status_filter != 'ALL':
        filtered_query = base_query.filter(PhotoVerificationRequest.status == status_filter)
    else:
        filtered_query = base_query

    requests_list = filtered_query.order_by(
        PhotoVerificationRequest.submitted_at.desc(),
        PhotoVerificationRequest.created_at.desc()
    ).all()

    return render_template(
        'teacher/photo_verifications.html',
        requests=requests_list,
        assigned_classes=assigned_classes,
        status_filter=status_filter,
        counts=counts
    )


@teacher_bp.route('/photo-verifications/<int:request_id>')
@login_required
@teacher_required
def photo_verification_detail(request_id):
    """
    Teacher inspection view for an individual student photo submission:
    - Authoritative permission check: verifies student belongs to teacher's assigned class.
    - High-resolution individual photo viewer.
    - Displays full student profile details, submission history, and reviewer notes.
    - Provides action controls: Approve, Request Resubmission, Reject.
    """
    req = PhotoVerificationRequest.query.get_or_404(request_id)

    # Backend permission check: teacher must be assigned to student's class
    if current_user.role != 'admin':
        is_assigned = ClassTeacherAssignment.query.filter_by(
            class_id=req.class_id,
            teacher_id=current_user.id,
            is_active=True
        ).first()
        if not is_assigned:
            flash("Access denied: You are not assigned as the Class Teacher for this student's class.", "error")
            return redirect(url_for('teacher.photo_verifications'))

    student = req.student
    cls = req.class_ref
    dept = cls.department if cls else None
    images = req.images
    history = req.review_history

    return render_template(
        'teacher/photo_verification_detail.html',
        req=req,
        student=student,
        cls=cls,
        dept=dept,
        images=images,
        history=history
    )


@teacher_bp.route('/photo-verifications/<int:request_id>/action', methods=['POST'])
@login_required
@teacher_required
def photo_verification_action(request_id):
    """
    Executes teacher decision on photo submission:
    - Actions: APPROVE, REQUEST_RESUBMISSION, REJECT.
    - Enforces assigned-class authorization on backend.
    - Mandatory descriptive comments for rejection/resubmission (minimum 5 chars).
    - Preserves audit trail in photo_review_histories and audit_logs.
    - Dispatches in-app notification to the student.
    - If approved, syncs images to StudentTrainingImage for biometric training eligibility.
    """
    ok, err = verify_teacher_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('teacher.photo_verification_detail', request_id=request_id))

    req = PhotoVerificationRequest.query.get_or_404(request_id)

    # Strict class-teacher assignment verification
    if current_user.role != 'admin':
        is_assigned = ClassTeacherAssignment.query.filter_by(
            class_id=req.class_id,
            teacher_id=current_user.id,
            is_active=True
        ).first()
        if not is_assigned:
            abort(403)

    action = (request.form.get('action') or '').strip().upper()
    comments = (request.form.get('comments') or '').strip()
    flagged_image_ids = request.form.getlist('flagged_images')

    if action not in ('APPROVE', 'REQUEST_RESUBMISSION', 'REJECT'):
        flash('Invalid verification action specified.', 'error')
        return redirect(url_for('teacher.photo_verification_detail', request_id=req.id))

    # Meaningful comment enforcement for rejection or resubmission
    if action in ('REQUEST_RESUBMISSION', 'REJECT'):
        if len(comments) < 5:
            flash('A descriptive comment explaining the reason is required (minimum 5 characters).', 'error')
            return redirect(url_for('teacher.photo_verification_detail', request_id=req.id))

    student = req.student
    student_user = User.query.filter_by(student_id=student.id).first()
    if not student_user:
        student_user = User.query.filter_by(username=student.student_id).first()

    now = datetime.utcnow()
    req.reviewed_by_id = current_user.id
    req.reviewed_at = now
    req.updated_at = now

    if action == 'APPROVE':
        req.status = 'TEACHER_APPROVED'
        for img in req.images:
            img.status = 'APPROVED'
            img.is_flagged_for_resubmission = False

        # Synchronize approved photos into StudentTrainingImage for the FaceNet pipeline
        StudentTrainingImage.query.filter_by(student_id=student.id).delete()
        for img in req.images:
            db.session.add(StudentTrainingImage(
                student_id=student.id,
                filename=img.filename,
                filepath=img.filepath,
                uploaded_at=img.uploaded_at
            ))
        student.photo_count = len(req.images)

        # Audit history record
        review_note = comments if comments else "Approved: Face photos meet institution verification standards."
        db.session.add(PhotoReviewHistory(
            submission_id=req.id,
            student_id=student.id,
            teacher_id=current_user.id,
            action='APPROVE',
            comments=review_note
        ))

        # In-app notification to student
        if student_user:
            db.session.add(Notification(
                user_id=student_user.id,
                title="Face Photos Approved! ✅",
                message=f"Class Teacher {current_user.name} approved your face photos. Status: Approved.",
                category="success",
                link_url=url_for('student.face_verification')
            ))

        flash(f"✅ Successfully approved face photos for {student.name}.", "success")

    elif action == 'REQUEST_RESUBMISSION':
        req.status = 'RESUBMISSION_REQUIRED'
        flagged_ints = []
        for img in req.images:
            if str(img.id) in flagged_image_ids:
                img.is_flagged_for_resubmission = True
                img.status = 'NEEDS_RESUBMISSION'
                img.flag_reason = comments
                flagged_ints.append(img.id)
            else:
                img.is_flagged_for_resubmission = False

        db.session.add(PhotoReviewHistory(
            submission_id=req.id,
            student_id=student.id,
            teacher_id=current_user.id,
            action='REQUEST_RESUBMISSION',
            comments=comments,
            affected_images_json=json.dumps(flagged_ints)
        ))

        if student_user:
            db.session.add(Notification(
                user_id=student_user.id,
                title="Action Required: Photo Resubmission ⚠️",
                message=f"Class Teacher {current_user.name} requested new face photos: {comments}",
                category="warning",
                link_url=url_for('student.face_verification')
            ))

        flash(f"Resubmission request sent to {student.name}.", "warning")

    elif action == 'REJECT':
        req.status = 'REJECTED'
        for img in req.images:
            img.status = 'REJECTED'

        db.session.add(PhotoReviewHistory(
            submission_id=req.id,
            student_id=student.id,
            teacher_id=current_user.id,
            action='REJECT',
            comments=comments
        ))

        if student_user:
            db.session.add(Notification(
                user_id=student_user.id,
                title="Face Photos Rejected ❌",
                message=f"Class Teacher {current_user.name} rejected your photo submission: {comments}",
                category="danger",
                link_url=url_for('student.face_verification')
            ))

        flash(f"Rejected face photo submission for {student.name}.", "error")

    # System audit log
    db.session.add(AuditLog(
        user_id=current_user.id,
        username=current_user.username,
        action=f"TEACHER_PHOTO_REVIEW_{action}",
        description=(
            f"Class Teacher {current_user.name} decided '{action}' on photo verification request #{req.id} "
            f"for student {student.name} (ID: {student.id}, Class: {req.class_ref.full_name if req.class_ref else 'N/A'}). "
            f"Comments: {comments or 'N/A'}."
        )
    ))

    db.session.commit()
    return redirect(url_for('teacher.photo_verifications'))


@teacher_bp.route('/photo-verifications/photo/<int:image_id>')
@login_required
@teacher_required
def serve_teacher_verification_photo(image_id):
    """
    Secure authenticated endpoint to serve verification photos to the teacher.
    Strict class authorization: verified that teacher is assigned to student's class.
    """
    img = StudentPhotoSubmissionImage.query.get_or_404(image_id)

    if current_user.role != 'admin':
        is_assigned = ClassTeacherAssignment.query.filter_by(
            class_id=img.submission.class_id,
            teacher_id=current_user.id,
            is_active=True
        ).first()
        if not is_assigned:
            abort(403)

    if not img.filepath or not os.path.exists(img.filepath):
        abort(404)

    base_dir = os.path.abspath(Config.UPLOAD_FOLDER)
    requested_path = os.path.abspath(img.filepath)
    if os.path.commonpath([base_dir, requested_path]) != base_dir:
        abort(403)

    mimetype = 'image/webp' if img.filepath.lower().endswith('.webp') else 'image/jpeg'
    response = make_response(send_file(requested_path, mimetype=mimetype))
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Cache-Control'] = 'private, no-cache, no-store, must-revalidate'
    return response


@teacher_bp.route('/photo-verifications/thumb/<int:image_id>')
@login_required
@teacher_required
def serve_teacher_verification_thumb(image_id):
    """
    Secure authenticated endpoint to serve verification thumbnail images to the teacher.
    Strict class authorization enforced.
    """
    img = StudentPhotoSubmissionImage.query.get_or_404(image_id)

    if current_user.role != 'admin':
        is_assigned = ClassTeacherAssignment.query.filter_by(
            class_id=img.submission.class_id,
            teacher_id=current_user.id,
            is_active=True
        ).first()
        if not is_assigned:
            abort(403)

    target_path = img.thumb_path if (img.thumb_path and os.path.exists(img.thumb_path)) else img.filepath
    if not target_path or not os.path.exists(target_path):
        target_path = get_or_create_thumbnail(img.filepath)

    if not target_path or not os.path.exists(target_path):
        abort(404)

    base_dir = os.path.abspath(Config.UPLOAD_FOLDER)
    requested_path = os.path.abspath(target_path)
    if os.path.commonpath([base_dir, requested_path]) != base_dir:
        abort(403)

    mimetype = 'image/webp' if target_path.lower().endswith('.webp') else 'image/jpeg'
    response = make_response(send_file(requested_path, mimetype=mimetype))
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Cache-Control'] = 'private, max-age=3600'
    return response


# =====================================================================
# CLASS TEACHER SUBJECT FACULTY ALLOTMENT CONTROLS
# =====================================================================

@teacher_bp.route('/class-allotments')
@teacher_bp.route('/class-allotments/<int:class_id>')
@login_required
@teacher_required
def class_allotments(class_id=None):
    """
    Class Teacher Console:
    Allows an appointed Class Teacher to manage and allot subject-wise faculty
    for their designated class.
    """
    # Find all classes where current_user is the active Class Teacher
    active_ctas = ClassTeacherAssignment.query.filter_by(
        teacher_id=current_user.id,
        is_active=True
    ).all()
    assigned_classes = [a.class_ref for a in active_ctas if a.class_ref]

    # Admin can view and manage any active class
    if current_user.role == 'admin':
        assigned_classes = Class.query.filter_by(is_active=True).order_by(Class.year.asc(), Class.section.asc()).all()

    if not assigned_classes:
        return render_template(
            'teacher/class_allotments.html',
            assigned_classes=[],
            current_class=None,
            subjects=[],
            eligible_faculty=[],
            stats={'total': 0, 'allotted': 0, 'unassigned': 0}
        )

    # Select target class
    current_class = None
    if class_id:
        for c in assigned_classes:
            if c.id == class_id:
                current_class = c
                break
        if not current_class and current_user.role != 'admin':
            flash("Unauthorized: You are not the Class Teacher for that class.", "error")
            return redirect(url_for('teacher.class_allotments'))
    if not current_class:
        current_class = assigned_classes[0]

    # Fetch subjects belonging to this class
    subjects = Subject.query.filter_by(class_id=current_class.id).order_by(Subject.name.asc()).all()

    # Fetch eligible faculty from the same department
    dept = current_class.department
    eligible_faculty = []
    if dept:
        eligible_faculty = User.query.filter(
            User.role == 'teacher',
            User.is_active_account == True,
            or_(
                func.lower(User.department) == dept.name.lower(),
                func.lower(User.department) == dept.code.lower()
            )
        ).order_by(User.name.asc()).all()

    if not eligible_faculty:
        eligible_faculty = User.query.filter_by(
            role='teacher',
            is_active_account=True
        ).order_by(User.name.asc()).all()

    allotted_count = sum(1 for s in subjects if s.is_assigned)
    stats = {
        'total': len(subjects),
        'allotted': allotted_count,
        'unassigned': len(subjects) - allotted_count
    }

    return render_template(
        'teacher/class_allotments.html',
        assigned_classes=assigned_classes,
        current_class=current_class,
        subjects=subjects,
        eligible_faculty=eligible_faculty,
        stats=stats
    )


@teacher_bp.route('/assign-subject-faculty', methods=['POST'])
@login_required
@teacher_required
def assign_subject_faculty():
    ok, err = verify_teacher_csrf()
    class_id = request.form.get('class_id', type=int)
    if not ok:
        flash(err, 'error')
        return redirect(url_for('teacher.class_allotments', class_id=class_id))

    subject_id = request.form.get('subject_id', type=int)
    teacher_id = request.form.get('teacher_id', type=int)
    academic_year = request.form.get('academic_year', '').strip()

    if not subject_id or not teacher_id:
        flash("Both subject and faculty member must be selected.", "error")
        return redirect(url_for('teacher.class_allotments', class_id=class_id))

    success, msg = assign_subject_faculty_by_class_teacher(
        subject_id=subject_id,
        teacher_id=teacher_id,
        class_teacher_user=current_user,
        academic_year=academic_year
    )

    if success:
        flash(msg, 'success')
    else:
        flash(msg, 'error')

    # Resolve class_id from subject if not provided in form
    if not class_id and subject_id:
        subj = Subject.query.get(subject_id)
        if subj:
            class_id = subj.class_id

    return redirect(url_for('teacher.class_allotments', class_id=class_id))


@teacher_bp.route('/deactivate-subject-faculty/<int:assignment_id>', methods=['POST'])
@login_required
@teacher_required
def deactivate_subject_faculty(assignment_id):
    ok, err = verify_teacher_csrf()
    class_id = request.form.get('class_id', type=int)
    if not ok:
        flash(err, 'error')
        return redirect(url_for('teacher.class_allotments', class_id=class_id))

    assignment = SubjectTeacherAssignment.query.get(assignment_id)
    if assignment and not class_id:
        class_id = assignment.class_id

    success, msg = deactivate_subject_faculty_by_class_teacher(
        assignment_id=assignment_id,
        class_teacher_user=current_user
    )

    if success:
        flash(msg, 'success')
    else:
        flash(msg, 'error')

    return redirect(url_for('teacher.class_allotments', class_id=class_id))


@teacher_bp.route('/my-class')
@login_required
@teacher_required
def my_class():
    return redirect(url_for('teacher.class_allotments'))


# =====================================================================
# DEFAULTERS & DETENTION DRAFT SUBMISSION (TEACHER WORKFLOW)
# =====================================================================
@teacher_bp.route('/defaulters/<int:subject_id>', methods=['GET', 'POST'])
@login_required
@teacher_required
def defaulters(subject_id):
    """
    Teacher Defaulter Draft Console:
    - Lists enrolled students with attendance stats (< 75% flagged as Defaulters).
    - Allows faculty to enter teacher remarks (medical, sports, academic warning).
    - Submits provisional draft list to HOD for final detention approval and exam barring.
    """
    subject = Subject.query.get_or_404(subject_id)
    students = Student.query.filter_by(class_id=subject.class_id).order_by(func.lower(Student.name).asc()).all()

    # Calculate live stats
    student_records = []
    defaulter_count = 0
    for st in students:
        stats = st.calculate_attendance_stats(subject.id)
        det_status = StudentDetentionStatus.query.filter_by(student_id=st.id, subject_id=subject.id).first()
        is_def = stats['is_defaulter']
        if is_def:
            defaulter_count += 1
        student_records.append({
            'student': st,
            'stats': stats,
            'det_status': det_status,
            'is_defaulter': is_def
        })

    if request.method == 'POST':
        # Submit draft recommendations to HOD
        submitted_count = 0
        for item in student_records:
            st = item['student']
            stats = item['stats']
            is_flagged = request.form.get(f'flag_{st.id}') == 'on' or stats['is_defaulter']
            remark = request.form.get(f'remark_{st.id}', '').strip()

            if is_flagged or item['det_status']:
                status_rec = item['det_status']
                if not status_rec:
                    status_rec = StudentDetentionStatus(
                        student_id=st.id,
                        department_id=st.department_id or (subject.class_ref.department_id if subject.class_ref else None),
                        class_id=subject.class_id,
                        subject_id=subject.id,
                        academic_year='2026-2027',
                        hod_status='PENDING_HOD'
                    )
                    db.session.add(status_rec)

                # Do not override if already finalized/locked by HOD
                if not status_rec.is_locked:
                    status_rec.total_lectures = stats['total']
                    status_rec.attended_lectures = stats['attended']
                    status_rec.attendance_percentage = stats['percentage']
                    status_rec.teacher_recommended = is_flagged
                    if remark:
                        status_rec.teacher_remark = remark
                    status_rec.teacher_submitted_at = datetime.utcnow()
                    status_rec.hod_status = 'PENDING_HOD'
                    submitted_count += 1

        db.session.commit()
        flash(f'Provisional Defaulter List ({submitted_count} student records) submitted to HOD for final detention approval.', 'success')
        return redirect(url_for('teacher.defaulters', subject_id=subject.id))

    return render_template(
        'teacher/defaulters.html',
        subject=subject,
        student_records=student_records,
        total_students=len(students),
        defaulter_count=defaulter_count
    )


# =====================================================================
# CYBERVIDYA MONTHLY ATTENDANCE & SYLLABUS REGISTER EXPORT
# =====================================================================
@teacher_bp.route('/monthly-register/<int:subject_id>')
@login_required
@teacher_required
def monthly_register(subject_id):
    """
    Generates official CyberVidya monthly attendance and syllabus coverage register:
    - Days 1 to 31 grid (P / A / OD)
    - Total lectures conducted and attended per student
    - Bottom syllabus log (Topics Covered by date & lecture slot)
    - Formal institutional headers with faculty and HOD signature areas.
    """
    import calendar
    subject = Subject.query.get_or_404(subject_id)

    today = date.today()
    try:
        month = int(request.args.get('month', today.month))
        year = int(request.args.get('year', today.year))
    except (ValueError, TypeError):
        month = today.month
        year = today.year

    month_name = calendar.month_name[month]
    _, num_days = calendar.monthrange(year, month)
    days_range = list(range(1, num_days + 1))

    # Fetch enrolled students
    students = Student.query.filter_by(class_id=subject.class_id).order_by(func.lower(Student.name).asc()).all()

    # Fetch attendance records in this month
    start_date = date(year, month, 1)
    end_date = date(year, month, num_days)

    records = AttendanceRecord.query.filter(
        AttendanceRecord.subject_id == subject.id,
        AttendanceRecord.date >= start_date,
        AttendanceRecord.date <= end_date
    ).all()

    # Build attendance matrix [student_id][day] = 'P' / 'A' / 'OD'
    matrix = {s.id: {} for s in students}
    # Track lecture topics covered by date
    syllabus_ledger = {}  # date -> {slot, topic, present, absent}
    distinct_dates = set()

    for r in records:
        day_num = r.date.day
        distinct_dates.add(r.date)
        if r.student_id in matrix:
            if r.status == 'present':
                matrix[r.student_id][day_num] = 'OD' if r.remark else 'P'
            else:
                matrix[r.student_id][day_num] = 'A'

        if r.date not in syllabus_ledger and (r.topic_covered or r.time_slot):
            syllabus_ledger[r.date] = {
                'date': r.date,
                'slot': r.time_slot or 'Standard Slot',
                'topic': r.topic_covered or 'Course Curriculum Lecture'
            }

    # Summary metrics per student
    student_summaries = []
    total_conducted_month = len(distinct_dates)

    for st in students:
        p_count = sum(1 for d in days_range if matrix[st.id].get(d) in ('P', 'OD'))
        pct = round((p_count / max(1, total_conducted_month)) * 100, 1) if total_conducted_month > 0 else 100.0
        student_summaries.append({
            'student': st,
            'days': matrix[st.id],
            'present_count': p_count,
            'percentage': pct,
            'is_defaulter': pct < 75.0 and total_conducted_month > 0
        })

    syllabus_list = sorted(syllabus_ledger.values(), key=lambda x: x['date'])

    # CSV Export support
    if request.args.get('format') == 'csv':
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(['GH Raisoni College of Engineering and Management'])
        writer.writerow([f"Monthly Attendance Register - {subject.name} ({month_name} {year})"])
        writer.writerow([f"Class: {subject.class_ref.full_name if subject.class_ref else 'N/A'}", f"Faculty: {current_user.name}"])
        writer.writerow([])
        # Header row
        header = ['Roll No', 'Registration No', 'Student Name'] + [str(d) for d in days_range] + ['Total Present', 'Total Conducted', 'Attendance %']
        writer.writerow(header)
        for item in student_summaries:
            s = item['student']
            row = [s.roll_number or '', s.student_id or '', s.name]
            for d in days_range:
                row.append(item['days'].get(d, '-'))
            row.extend([item['present_count'], total_conducted_month, f"{item['percentage']}%"])
            writer.writerow(row)

        writer.writerow([])
        writer.writerow(['--- LECTURE SYLLABUS COVERAGE LEDGER ---'])
        writer.writerow(['Date', 'Slot / Period', 'Topic Covered'])
        for syl in syllabus_list:
            writer.writerow([syl['date'].strftime('%Y-%m-%d'), syl['slot'], syl['topic']])

        resp = make_response(output.getvalue())
        resp.headers['Content-Disposition'] = f"attachment; filename=Register_{subject.code or 'SUB'}_{month_name}_{year}.csv"
        resp.headers['Content-Type'] = 'text/csv'
        return resp

    return render_template(
        'teacher/monthly_register.html',
        subject=subject,
        month=month,
        year=year,
        month_name=month_name,
        days_range=days_range,
        student_summaries=student_summaries,
        total_conducted=total_conducted_month,
        syllabus_list=syllabus_list
    )


@teacher_bp.route('/class-curriculum')
@teacher_bp.route('/class-curriculum/<int:class_id>')
@login_required
@teacher_required
def class_curriculum(class_id=None):
    """
    Class Teacher Class Curriculum Console (Read-Only Curriculum Scheme + Faculty Link):
    Strictly scoped to classes where current_user is the active Class Teacher.
    """
    active_ctas = ClassTeacherAssignment.query.filter_by(
        teacher_id=current_user.id,
        is_active=True
    ).all()
    assigned_classes = [a.class_ref for a in active_ctas if a.class_ref and a.class_ref.is_active]

    if current_user.role == 'admin':
        assigned_classes = Class.query.filter_by(is_active=True).order_by(Class.year.asc(), Class.section.asc()).all()

    if not assigned_classes:
        flash("You are not currently assigned as a Class Teacher for any active class.", "warning")
        return render_template(
            'teacher/class_curriculum.html',
            assigned_classes=[],
            current_class=None,
            curricula=[],
            active_curriculum=None,
            course_rows=[]
        )

    current_class = None
    if class_id:
        current_class = next((c for c in assigned_classes if c.id == class_id), None)
        if not current_class and current_user.role != 'admin':
            abort(403)
    if not current_class:
        current_class = assigned_classes[0]

    # Match active curricula for this class's department, year level, and section ('All' or class section)
    curr_q = Curriculum.query.filter(
        Curriculum.department_id == current_class.department_id,
        Curriculum.is_archived == False,
        Curriculum.year_level == (current_class.year or 1),
        or_(
            func.lower(Curriculum.section) == 'all',
            func.lower(Curriculum.section) == (current_class.section or '').lower()
        )
    )
    selected_semester = request.args.get('semester', type=int)
    active_sem_rec = None
    if current_class.program_id and current_class.cohort_id and current_class.academic_year_id and current_class.year:
        active_sem_rec = get_active_semester_for_scope(
            current_class.program_id, current_class.cohort_id,
            current_class.academic_year_id, current_class.year
        )
    if not selected_semester and not request.args.get('curriculum_id') and active_sem_rec:
        selected_semester = active_sem_rec.semester_number
    if selected_semester:
        curr_q = curr_q.filter(Curriculum.semester == selected_semester)

    curricula = curr_q.order_by(Curriculum.semester.asc(), Curriculum.version.desc()).all()
    selected_curr_id = request.args.get('curriculum_id', type=int)
    active_curriculum = next((c for c in curricula if c.id == selected_curr_id), None) if selected_curr_id else (curricula[0] if curricula else None)

    # Pair each CurriculumCourse with operational Subject & assigned faculty in current_class
    course_rows = []
    if active_curriculum:
        class_subjects = Subject.query.filter_by(class_id=current_class.id).all()
        subj_by_code = {(s.code or '').lower(): s for s in class_subjects if s.code}
        subj_by_name = {(s.name or '').lower(): s for s in class_subjects if s.name}

        for cc in active_curriculum.active_courses:
            matched_subj = subj_by_code.get(cc.course_code.lower()) or subj_by_name.get(cc.course_name.lower())
            faculty_names = [t.name for t in matched_subj.active_teachers] if matched_subj else []
            course_rows.append({
                'course': cc,
                'subject': matched_subj,
                'faculty_names': faculty_names
            })

    return render_template(
        'teacher/class_curriculum.html',
        assigned_classes=assigned_classes,
        current_class=current_class,
        curricula=curricula,
        active_curriculum=active_curriculum,
        course_rows=course_rows,
        selected_semester=selected_semester
    )


@teacher_bp.route('/class-batches')
@teacher_bp.route('/class-batches/<int:class_id>')
@login_required
@teacher_required
def class_batches(class_id=None):
    """
    Class Teacher Practical Batches Console:
    Read-only by default; student reassignment allowed only when HOD explicitly
    enables allow_class_teacher_reassign on PracticalBatchConfig.
    """
    active_ctas = ClassTeacherAssignment.query.filter_by(teacher_id=current_user.id, is_active=True).all()
    assigned_classes = [a.class_ref for a in active_ctas if a.class_ref and a.class_ref.is_active]
    if current_user.role == 'admin':
        assigned_classes = Class.query.filter_by(is_active=True).order_by(Class.year.asc(), Class.section.asc()).all()

    if not assigned_classes:
        return render_template('teacher/class_batches.html', assigned_classes=[], current_class=None, practical_items=[])

    current_class = None
    if class_id:
        current_class = next((c for c in assigned_classes if c.id == class_id), None)
        if not current_class and current_user.role != 'admin':
            abort(403)
    if not current_class:
        current_class = assigned_classes[0]

    q_search = request.args.get('q', '').strip().lower()
    class_subjects = Subject.query.filter_by(class_id=current_class.id).order_by(func.lower(Subject.name).asc()).all()
    practical_subjects = [s for s in class_subjects if is_subject_practical_eligible(s)]

    practical_items = []
    for subj in practical_subjects:
        config = PracticalBatchConfig.query.filter_by(subject_id=subj.id, class_id=current_class.id, is_archived=False).first()
        batches_data = []
        if config:
            for b in config.active_batches:
                students = b.active_students
                if q_search:
                    students = [
                        st for st in students
                        if q_search in (st.name or '').lower()
                        or q_search in (st.roll_number or '').lower()
                        or q_search in (st.student_id or '').lower()
                    ]
                slots = TimetableEntry.query.filter_by(batch_id=b.id, is_active=True).all()
                batches_data.append({
                    'batch': b,
                    'students': students,
                    'total_in_batch': len(b.active_students),
                    'slots': slots
                })
        practical_items.append({
            'subject': subj,
            'config': config,
            'batches': batches_data
        })

    return render_template(
        'teacher/class_batches.html',
        assigned_classes=assigned_classes,
        current_class=current_class,
        practical_items=practical_items,
        search_query=request.args.get('q', '').strip()
    )


@teacher_bp.route('/class-batches/transfer', methods=['POST'])
@login_required
@teacher_required
def class_teacher_transfer_batch():
    config_id = request.form.get('config_id', type=int)
    student_id = request.form.get('student_id', type=int)
    target_batch_id = request.form.get('target_batch_id', type=int)
    config = PracticalBatchConfig.query.get_or_404(config_id)

    is_assigned_ct = ClassTeacherAssignment.query.filter_by(
        class_id=config.class_id, teacher_id=current_user.id, is_active=True
    ).first() is not None
    if current_user.role != 'admin':
        if not is_assigned_ct or not config.allow_class_teacher_reassign:
            abort(403)

    success, msg = transfer_student_between_batches(config, student_id, target_batch_id, actor_id=current_user.id)
    flash(msg, 'success' if success else 'error')
    return redirect(url_for('teacher.class_batches', class_id=config.class_id))





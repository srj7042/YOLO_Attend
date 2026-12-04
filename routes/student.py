from flask import Blueprint, render_template, redirect, url_for, request, flash, send_file, jsonify, abort, make_response
from flask_login import login_required, current_user
from functools import wraps
from models import User, Class, Subject, Student, AttendanceRecord, Department, Curriculum, CurriculumCourse, PracticalBatchStudent
from sqlalchemy import or_, func
from extensions import db
from datetime import datetime, date
import os
from config import Config

student_bp = Blueprint('student', __name__)

def student_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != 'student':
            flash('Student access required.', 'error')
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated

@student_bp.route('/dashboard')
@login_required
@student_required
def dashboard():
    # Retrieve linked student profile
    student = current_user.student_profile
    if not student:
        # Fallback search by student_id or roll_number matching username
        student = Student.query.filter((Student.student_id == current_user.username) | (Student.roll_number == current_user.username)).first()
    
    if not student:
        flash('Student profile data not linked. Please contact administration.', 'error')
        return render_template('student/dashboard.html', student=None, subject_stats=[], history=[], total_lectures=0, total_present=0, overall_pct=0)

    # Class and Department info
    cls = student.class_ref
    dept = cls.department if cls else None

    # Subjects for student's class
    subjects = Subject.query.filter_by(class_id=student.class_id).all() if cls else []
    
    # Calculate subject-wise attendance
    subject_stats = []
    total_lectures = 0
    total_present = 0

    for subj in subjects:
        records = AttendanceRecord.query.filter_by(student_id=student.id, subject_id=subj.id).all()
        subj_total = len(records)
        subj_present = sum(1 for r in records if r.status == 'present')
        subj_pct = round((subj_present / subj_total * 100) if subj_total else 0, 1)

        teacher_name = subj.teacher.name if subj.teacher else 'Unassigned'

        subject_stats.append({
            'subject': subj,
            'teacher_name': teacher_name,
            'total': subj_total,
            'present': subj_present,
            'absent': subj_total - subj_present,
            'pct': subj_pct
        })
        total_lectures += subj_total
        total_present += subj_present

    overall_pct = round((total_present / total_lectures * 100) if total_lectures else 0, 1)

    # Detailed attendance history log
    records_query = db.session.query(
        AttendanceRecord,
        Subject,
        User
    ).join(Subject, AttendanceRecord.subject_id == Subject.id)\
     .outerjoin(User, Subject.teacher_id == User.id)\
     .filter(AttendanceRecord.student_id == student.id)\
     .order_by(AttendanceRecord.date.desc(), AttendanceRecord.id.desc()).all()

    history = []
    for rec, subj, teacher in records_query:
        # If record was explicitly marked by a teacher, display their name, else fallback to subject teacher
        marking_teacher = User.query.get(rec.marked_by) if rec.marked_by else None
        effective_teacher_name = marking_teacher.name if marking_teacher else (teacher.name if teacher else 'N/A')
        history.append({
            'date': rec.date.strftime('%Y-%m-%d'),
            'time_slot': rec.time_slot or 'N/A',
            'subject_name': subj.name,
            'subject_code': subj.code or '',
            'teacher_name': effective_teacher_name,
            'status': rec.status,
            'method': rec.method or 'N/A',
            'remark': rec.remark,
            'ai_confidence': int((rec.ai_confidence or 0) * 100)
        })

    # Weekly & Monthly chart data for student
    from datetime import timedelta
    today = date.today()
    start_of_week = today - timedelta(days=today.weekday())
    weekly = []
    for i in range(7):
        d = start_of_week + timedelta(days=i)
        p = AttendanceRecord.query.filter_by(student_id=student.id, date=d, status='present').count()
        a = AttendanceRecord.query.filter_by(student_id=student.id, date=d, status='absent').count()
        weekly.append({'date': d.strftime('%a'), 'present': p, 'absent': a})

    # Profile photo filename check
    photo_filename = None
    folder = os.path.join(Config.UPLOAD_FOLDER, f'student_{student.id}')
    if os.path.exists(folder):
        photos = [f for f in os.listdir(folder) if f.lower().endswith(('.png', '.jpg', '.jpeg'))]
        if photos:
            photo_filename = photos[0]

    return render_template(
        'student/dashboard.html',
        student=student,
        cls=cls,
        dept=dept,
        subject_stats=subject_stats,
        history=history,
        total_lectures=total_lectures,
        total_present=total_present,
        total_absent=total_lectures - total_present,
        overall_pct=overall_pct,
        weekly=weekly,
        photo_filename=photo_filename
    )

@student_bp.route('/photo')
@login_required
@student_required
def get_photo():
    student = current_user.student_profile
    if not student:
        student = Student.query.filter((Student.student_id == current_user.username) | (Student.roll_number == current_user.username)).first()
    
    if student:
        folder = os.path.join(Config.UPLOAD_FOLDER, f'student_{student.id}')
        if os.path.exists(folder):
            photos = [f for f in os.listdir(folder) if f.lower().endswith(('.png', '.jpg', '.jpeg'))]
            if photos:
                return send_file(os.path.join(folder, photos[0]))
    
    return redirect('https://ui-avatars.com/api/?name=' + (current_user.name or 'Student'))

@student_bp.route('/change-password', methods=['POST'])
@login_required
@student_required
def change_password():
    current_pw = request.form.get('current_password', '')
    new_pw = request.form.get('new_password', '')
    confirm_pw = request.form.get('confirm_password', '')

    if not current_user.check_password(current_pw):
        flash('Incorrect current password.', 'error')
        return redirect(url_for('student.dashboard'))

    if len(new_pw) < 6:
        flash('New password must be at least 6 characters long.', 'error')
        return redirect(url_for('student.dashboard'))

    if new_pw != confirm_pw:
        flash('New password and confirmation do not match.', 'error')
        return redirect(url_for('student.dashboard'))

    current_user.set_password(new_pw)
    db.session.commit()
    flash('Password changed successfully!', 'success')
    return redirect(url_for('student.dashboard'))


# =====================================================================
# STUDENT FACE PHOTO SUBMISSION & VERIFICATION WORKFLOW
# =====================================================================

def verify_csrf():
    """Validates CSRF token for state-changing requests."""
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

def get_current_student():
    """Authoritative student record retrieval strictly from database."""
    student = current_user.student_profile
    if not student:
        student = Student.query.filter(
            (Student.student_id == current_user.username) | 
            (Student.roll_number == current_user.username)
        ).first()
    return student

def check_image_magic_bytes(stream):
    """Inspects file binary header for legitimate image magic signatures."""
    pos = stream.tell()
    header = stream.read(16)
    stream.seek(pos)
    if header.startswith(b'\xff\xd8\xff'):
        return 'jpeg'
    if header.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if header.startswith(b'RIFF') and len(header) >= 12 and header[8:12] == b'WEBP':
        return 'webp'
    return None


@student_bp.route('/face-verification')
@login_required
@student_required
def face_verification():
    """
    Student Face Verification main portal:
    - Displays authoritative profile details (class, roll, year, division, branch).
    - Current verification status banner (DRAFT, PENDING_TEACHER, RESUBMISSION_REQUIRED, TEACHER_APPROVED, REJECTED).
    - Shows assigned class teacher info (or pending-assignment notice).
    - Displays uploaded photo previews with quality badges.
    - Displays teacher feedback / comments if resubmission or rejection was issued.
    - Historical submissions and review timeline.
    """
    student = get_current_student()
    if not student:
        flash('Student profile not linked to user account. Please contact administration.', 'error')
        return redirect(url_for('student.dashboard'))

    cls = student.class_ref
    dept = cls.department if cls else None
    class_teacher = cls.current_class_teacher if cls else None

    # Get latest submission and all previous submissions for history
    from models import PhotoVerificationRequest, PhotoReviewHistory
    latest_req = PhotoVerificationRequest.query.filter_by(student_id=student.id).order_by(PhotoVerificationRequest.id.desc()).first()
    history_reqs = PhotoVerificationRequest.query.filter_by(student_id=student.id).order_by(PhotoVerificationRequest.created_at.desc()).all()
    reviews = PhotoReviewHistory.query.filter_by(student_id=student.id).order_by(PhotoReviewHistory.created_at.desc()).all()

    # If no request exists yet, status is NOT_SUBMITTED (DRAFT view ready)
    current_status = latest_req.status if latest_req else 'NOT_SUBMITTED'

    return render_template(
        'student/face_verification.html',
        student=student,
        cls=cls,
        dept=dept,
        class_teacher=class_teacher,
        latest_req=latest_req,
        history_reqs=history_reqs,
        reviews=reviews,
        current_status=current_status
    )


@student_bp.route('/face-verification/upload', methods=['POST'])
@login_required
@student_required
def upload_verification_photos():
    """
    Handles student photo uploads:
    - Strict validation: allowed extensions, MIME magic bytes, file size <= 10MB.
    - Biometric quality check: resolution, single face detection, lighting, blur.
    - Enforces 2-4 recommended (max 5) photos per student.
    - Associates strictly with authenticated student's database ID and version.
    - Locks modifications if status is PENDING_TEACHER.
    """
    ok, err = verify_csrf()
    if not ok:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': False, 'message': err}), 400
        flash(err, 'error')
        return redirect(url_for('student.face_verification'))

    student = get_current_student()
    if not student:
        flash('Student profile not found.', 'error')
        return redirect(url_for('student.dashboard'))

    from models import PhotoVerificationRequest, StudentPhotoSubmissionImage
    from ai.detector import validate_image_quality
    from utils.image_utils import save_and_optimize_student_photo, is_allowed_image

    # Retrieve or initialize submission request
    latest_req = PhotoVerificationRequest.query.filter_by(student_id=student.id).order_by(PhotoVerificationRequest.id.desc()).first()

    # Disallow upload if currently pending review
    if latest_req and latest_req.status == 'PENDING_TEACHER':
        msg = "Your photos are currently under review by your Class Teacher. Modifications are locked until the review is complete."
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': False, 'message': msg}), 400
        flash(msg, 'warning')
        return redirect(url_for('student.face_verification'))

    # If previous submission was approved or rejected, start a new version draft
    if not latest_req or latest_req.status in ('TEACHER_APPROVED', 'REJECTED'):
        new_version = (latest_req.version + 1) if latest_req else 1
        req = PhotoVerificationRequest(
            student_id=student.id,
            class_id=student.class_id,
            status='DRAFT',
            version=new_version
        )
        db.session.add(req)
        db.session.flush()
    else:
        req = latest_req
        if req.status == 'RESUBMISSION_REQUIRED':
            # Resubmission in progress
            pass

    files = request.files.getlist('photos')
    if not files or all(not f.filename for f in files):
        msg = "No image files selected for upload."
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': False, 'message': msg}), 400
        flash(msg, 'error')
        return redirect(url_for('student.face_verification'))

    # Image count boundary: maximum 5 total images in submission
    existing_count = len(req.images)
    if existing_count + len(files) > 5:
        msg = f"Maximum 5 photos allowed. You already have {existing_count} uploaded, attempting to add {len(files)}."
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': False, 'message': msg}), 400
        flash(msg, 'error')
        return redirect(url_for('student.face_verification'))

    upload_dir = os.path.join(Config.UPLOAD_FOLDER, 'student_verification', f'student_{student.id}')
    os.makedirs(upload_dir, exist_ok=True)

    saved_images = []
    error_reports = []

    for f in files:
        if not f or not f.filename:
            continue

        # 1. Extension validation
        if not is_allowed_image(f.filename):
            error_reports.append(f"{f.filename}: Invalid file format. Only JPG, PNG, and WebP are allowed.")
            continue

        # 2. File size limit (10MB)
        f.seek(0, os.SEEK_END)
        file_size = f.tell()
        f.seek(0)
        if file_size > 10 * 1024 * 1024:
            error_reports.append(f"{f.filename}: File size exceeds 10MB limit.")
            continue

        # 3. Magic signature validation
        detected_fmt = check_image_magic_bytes(f.stream)
        if not detected_fmt:
            error_reports.append(f"{f.filename}: Corrupted or unrecognized image data.")
            continue

        try:
            # 4. Safe image decoding & optimization (fixes phone orientation, downscales, saves WebP)
            opt_path, thumb_path, unique_name = save_and_optimize_student_photo(f, upload_dir)

            # 5. Biometric validation (checks for single face, blur, lighting)
            val_res = validate_image_quality(opt_path, is_training=True)

            if not val_res['is_valid']:
                # Clean up rejected files from disk
                try:
                    if os.path.exists(opt_path): os.remove(opt_path)
                    if os.path.exists(thumb_path): os.remove(thumb_path)
                except Exception:
                    pass
                reason = ", ".join(val_res.get('issues', ['Quality criteria not met']))
                error_reports.append(f"{f.filename}: {reason}")
                continue

            # 6. Record image in database
            sub_img = StudentPhotoSubmissionImage(
                submission_id=req.id,
                student_id=student.id,
                filename=unique_name,
                filepath=opt_path,
                thumb_path=thumb_path,
                status='PENDING'
            )
            db.session.add(sub_img)
            saved_images.append(sub_img)
        except Exception as e:
            error_reports.append(f"{f.filename}: Processing failed ({str(e)}).")

    if saved_images:
        req.updated_at = datetime.utcnow()
        db.session.commit()
        success_msg = f"Successfully uploaded {len(saved_images)} valid face photo(s)."
        if error_reports:
            success_msg += f" (Note: {'; '.join(error_reports)})"
        flash(success_msg, 'success' if not error_reports else 'warning')
    else:
        err_msg = "No photos could be uploaded: " + "; ".join(error_reports)
        flash(err_msg, 'error')

    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({
            'success': len(saved_images) > 0,
            'saved_count': len(saved_images),
            'errors': error_reports,
            'submission_id': req.id
        })

    return redirect(url_for('student.face_verification'))


@student_bp.route('/face-verification/delete/<int:image_id>', methods=['POST'])
@login_required
@student_required
def delete_verification_photo(image_id):
    """Allows student to remove a photo before submission or during resubmission."""
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('student.face_verification'))

    student = get_current_student()
    if not student:
        flash('Student profile not found.', 'error')
        return redirect(url_for('student.dashboard'))

    from models import StudentPhotoSubmissionImage
    img = StudentPhotoSubmissionImage.query.get_or_404(image_id)

    # Strict ownership check: student can delete only their own photos
    if img.student_id != student.id:
        abort(403)

    if img.submission.status == 'PENDING_TEACHER':
        flash('Cannot delete photos while submission is under review.', 'error')
        return redirect(url_for('student.face_verification'))

    try:
        # Remove from disk
        if img.filepath and os.path.exists(img.filepath):
            os.remove(img.filepath)
        if img.thumb_path and os.path.exists(img.thumb_path):
            os.remove(img.thumb_path)
    except Exception as e:
        print(f"[WARN] Failed to delete file from disk: {e}")

    db.session.delete(img)
    db.session.commit()
    flash('Photo removed successfully.', 'info')
    return redirect(url_for('student.face_verification'))


@student_bp.route('/face-verification/submit', methods=['POST'])
@login_required
@student_required
def submit_verification_request():
    """
    Finalizes photo submission and creates review request for assigned class teacher:
    - Authoritative student & class assignment lookup.
    - Prevents duplicate submission while under review.
    - If no class teacher is assigned, flags clear pending-assignment status.
    - Sends in-app notification to teacher when assigned.
    """
    ok, err = verify_csrf()
    if not ok:
        flash(err, 'error')
        return redirect(url_for('student.face_verification'))

    student = get_current_student()
    if not student:
        flash('Student profile not found.', 'error')
        return redirect(url_for('student.dashboard'))

    from models import PhotoVerificationRequest, Notification, AuditLog
    latest_req = PhotoVerificationRequest.query.filter_by(student_id=student.id).order_by(PhotoVerificationRequest.id.desc()).first()

    if not latest_req or len(latest_req.images) == 0:
        flash('Please upload at least 1 clear face photo (2–4 recommended) before submitting.', 'error')
        return redirect(url_for('student.face_verification'))

    if latest_req.status == 'PENDING_TEACHER':
        flash('Your submission is already under review by your Class Teacher.', 'warning')
        return redirect(url_for('student.face_verification'))

    # Authoritative Class Teacher Assignment from database
    cls = student.class_ref
    class_teacher = cls.current_class_teacher if cls else None

    latest_req.status = 'PENDING_TEACHER'
    latest_req.submitted_at = datetime.utcnow()
    latest_req.class_id = student.class_id
    latest_req.assigned_teacher_id = class_teacher.id if class_teacher else None

    # Reset any individual image flag states for this new submission version
    for img in latest_req.images:
        img.status = 'PENDING'
        img.is_flagged_for_resubmission = False
        img.flag_reason = None

    # In-app notification for the assigned teacher
    if class_teacher:
        notif = Notification(
            user_id=class_teacher.id,
            title="Student Photo Verification Request",
            message=f"Student {student.name} ({student.roll_number or 'No Roll'}) from {cls.full_name} submitted {len(latest_req.images)} photos for verification.",
            category="info",
            link_url=url_for('teacher.photo_verification_detail', request_id=latest_req.id)
        )
        db.session.add(notif)

    # Audit logging
    db.session.add(AuditLog(
        user_id=current_user.id,
        username=current_user.username,
        action='SUBMIT_PHOTO_VERIFICATION',
        description=(
            f"Student {student.name} (ID: {student.id}, Class: {cls.full_name if cls else 'N/A'}) "
            f"submitted {len(latest_req.images)} photos (version {latest_req.version}) for teacher verification. "
            f"Assigned teacher: {class_teacher.name if class_teacher else 'Unassigned'}."
        )
    ))

    db.session.commit()

    if class_teacher:
        flash(f"✅ Your face photos have been submitted for review to your Class Teacher ({class_teacher.name}).", "success")
    else:
        flash(f"✅ Photos submitted! Notice: Your class ({cls.full_name if cls else 'Class'}) does not currently have an assigned Class Teacher. Your request will be queued for the teacher once assigned.", "info")

    return redirect(url_for('student.face_verification'))


@student_bp.route('/face-verification/photo/<int:image_id>')
@login_required
def serve_student_verification_photo(image_id):
    """
    Secure authenticated endpoint to serve student verification photos.
    Strict student isolation: a student can ONLY view their own uploaded photos.
    Teachers and Admins with appropriate authority can also access.
    """
    from models import StudentPhotoSubmissionImage, ClassTeacherAssignment
    img = StudentPhotoSubmissionImage.query.get_or_404(image_id)

    # Permission check
    is_owner = (current_user.role == 'student' and current_user.student_profile and current_user.student_profile.id == img.student_id)
    is_admin = (current_user.role == 'admin')
    is_teacher_authorized = False

    if current_user.role == 'teacher':
        # Teacher must be assigned to student's class
        active_assignment = ClassTeacherAssignment.query.filter_by(
            class_id=img.submission.class_id,
            teacher_id=current_user.id,
            is_active=True
        ).first()
        is_teacher_authorized = bool(active_assignment)

    if not (is_owner or is_admin or is_teacher_authorized):
        abort(403)

    if not img.filepath or not os.path.exists(img.filepath):
        abort(404)

    # Strict path boundary check
    base_dir = os.path.abspath(Config.UPLOAD_FOLDER)
    requested_path = os.path.abspath(img.filepath)
    if os.path.commonpath([base_dir, requested_path]) != base_dir:
        abort(403)

    mimetype = 'image/webp' if img.filepath.lower().endswith('.webp') else 'image/jpeg'
    response = make_response(send_file(requested_path, mimetype=mimetype))
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Cache-Control'] = 'private, no-cache, no-store, must-revalidate'
    return response


@student_bp.route('/face-verification/thumb/<int:image_id>')
@login_required
def serve_student_verification_thumb(image_id):
    """
    Secure authenticated endpoint to serve student verification thumbnail images.
    Strict isolation enforced.
    """
    from models import StudentPhotoSubmissionImage, ClassTeacherAssignment
    from utils.image_utils import get_or_create_thumbnail
    img = StudentPhotoSubmissionImage.query.get_or_404(image_id)

    is_owner = (current_user.role == 'student' and current_user.student_profile and current_user.student_profile.id == img.student_id)
    is_admin = (current_user.role == 'admin')
    is_teacher_authorized = False

    if current_user.role == 'teacher':
        active_assignment = ClassTeacherAssignment.query.filter_by(
            class_id=img.submission.class_id,
            teacher_id=current_user.id,
            is_active=True
        ).first()
        is_teacher_authorized = bool(active_assignment)

    if not (is_owner or is_admin or is_teacher_authorized):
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


@student_bp.route('/curriculum')
@login_required
@student_required
def curriculum():
    """Read-only curriculum view for the logged-in student's enrolled class/department/year."""
    student = current_user.student_profile
    if not student:
        student = Student.query.filter(
            (Student.student_id == current_user.username) |
            (Student.roll_number == current_user.username)
        ).first()

    if not student or not student.class_ref:
        return render_template(
            'student/curriculum.html',
            student=student,
            cls=None,
            curricula=[],
            active_curriculum=None,
            course_rows=[]
        )

    cls = student.class_ref
    curricula = Curriculum.query.filter(
        Curriculum.department_id == cls.department_id,
        Curriculum.is_archived == False,
        Curriculum.year_level == (cls.year or 1),
        or_(
            func.lower(Curriculum.section) == 'all',
            func.lower(Curriculum.section) == (cls.section or '').lower()
        )
    ).order_by(Curriculum.semester.asc(), Curriculum.version.desc()).all()

    selected_curr_id = request.args.get('curriculum_id', type=int)
    active_curriculum = next((c for c in curricula if c.id == selected_curr_id), None) if selected_curr_id else (curricula[0] if curricula else None)

    course_rows = []
    if active_curriculum:
        class_subjects = Subject.query.filter_by(class_id=cls.id).all()
        subj_by_code = {(s.code or '').lower(): s for s in class_subjects if s.code}
        subj_by_name = {(s.name or '').lower(): s for s in class_subjects if s.name}
        for cc in active_curriculum.active_courses:
            matched_subj = subj_by_code.get(cc.course_code.lower()) or subj_by_name.get(cc.course_name.lower())
            faculty_names = [t.name for t in matched_subj.active_teachers] if matched_subj else []
            my_batch_label = None
            if matched_subj:
                pbs = PracticalBatchStudent.query.filter_by(
                    subject_id=matched_subj.id, class_id=cls.id, student_id=student.id, is_active=True
                ).first()
                if pbs and pbs.batch and not pbs.batch.is_archived:
                    my_batch_label = pbs.batch.batch_label
            course_rows.append({'course': cc, 'faculty_names': faculty_names, 'my_batch_label': my_batch_label})

    return render_template(
        'student/curriculum.html',
        student=student,
        cls=cls,
        curricula=curricula,
        active_curriculum=active_curriculum,
        course_rows=course_rows
    )



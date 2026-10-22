"""Explicit native boundary; existing browser routes and recognition worker stay intact."""
import os
import re
import uuid
from datetime import date
from functools import wraps
from pathlib import Path

from flask import Blueprint, abort, current_app, jsonify, request, send_file, session
from flask_login import current_user, login_user, logout_user
from flask_wtf.csrf import generate_csrf, validate_csrf
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException
from werkzeug.datastructures import MultiDict
from wtforms.validators import ValidationError

from extensions import db, csrf
from models import (User, Class, Subject, Student, AttendanceRecord,
                    ClassTeacherAssignment, SubjectTeacherAssignment, ApprovalRequest,
                    PhotoVerificationRequest, StudentPhotoSubmissionImage)
from utils.auth_utils import find_user_by_identifier, log_audit_event, user_has_permission

native_api_bp = Blueprint('native_api', __name__, url_prefix='/api/v1')
csrf.exempt(native_api_bp)
ROLES = {'admin', 'director', 'hod', 'teacher', 'student'}


def error(message, status=400):
    return jsonify(error=message), status


@native_api_bp.before_request
def protect_boundary():
    # Validate even when legacy/test configuration disables global CSRF.
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        try:
            validate_csrf(request.headers.get('X-CSRFToken'))
        except ValidationError:
            return error('Invalid or missing CSRF token.', 400)
    if current_user.is_authenticated and not current_user.is_active_account:
        logout_user()
        return error('Account inactive.', 401)


@native_api_bp.after_request
def private_response(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@native_api_bp.errorhandler(Exception)
def safe_error(exc):
    db.session.rollback()
    if isinstance(exc, HTTPException):
        return error({403: 'Forbidden.', 404: 'Not found.', 413: 'Request too large.'}.get(exc.code, 'Request rejected.'), exc.code)
    current_app.logger.error('Native API request failed (%s)', type(exc).__name__)
    return error('Unable to complete request.', 500)


def access(*roles, permission=None):
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                return error('Authentication required.', 401)
            if current_user.role not in (roles or ROLES):
                abort(403)
            if permission and not user_has_permission(current_user, permission):
                abort(403)
            return fn(*args, **kwargs)
        return wrapped
    return decorate


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


def text(data, key, maximum, minimum=1):
    value = data.get(key)
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        abort(400)
    return value.strip()


def user_json(user):
    return dict(id=user.id, name=user.name, role=user.role, username=user.username)


def rotate_token():
    session.pop('csrf_token', None)
    from flask import g
    g.pop('csrf_token', None)
    return generate_csrf()


@native_api_bp.get('/auth/session')
def auth_session():
    from flask import g
    # Tests and embedded callers may retain an application context across clients;
    # never reuse another client's cached CSRF token.
    g.pop('csrf_token', None)
    return jsonify(user=user_json(current_user) if current_user.is_authenticated else None,
                   csrf_token=generate_csrf())


@native_api_bp.post('/auth/login')
def login():
    data = body()
    identifier = text(data, 'identifier', 120)
    password = data.get('password')
    if not isinstance(password, str) or not 1 <= len(password) <= 1024:
        abort(400)
    user = find_user_by_identifier(identifier)
    if not user or not user.check_password(password) or not user.is_active_account or user.role not in ROLES:
        return error('Invalid credentials or inactive account.', 401)
    login_user(user, remember=False)
    log_audit_event('login_success', user_id=user.id, username=user.username, description='Native session login')
    return jsonify(user=user_json(user), csrf_token=rotate_token())


@native_api_bp.post('/auth/logout')
@access()
def logout():
    log_audit_event('logout', description='Native session logout')
    logout_user()
    return jsonify(user=None, csrf_token=rotate_token())


@native_api_bp.post('/auth/register')
def register():
    if current_user.is_authenticated:
        return error('Sign out before registering.', 409)
    data = body()
    name = text(data, 'name', 120)
    username = text(data, 'username', 80)
    email = text(data, 'email', 120).lower()
    password = data.get('password')
    if not re.fullmatch(r'[A-Za-z0-9_.-]{3,80}', username) or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        abort(400)
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        abort(400)
    if User.query.filter(or_(db.func.lower(User.username) == username.lower(), db.func.lower(User.email) == email)).first():
        return error('Account details already registered.', 409)
    user = User(name=name, username=username, email=email, role='teacher', department='Pending',
                employee_id='TCH' + uuid.uuid4().hex[:20], is_active_account=False)
    user.set_password(password)
    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return error('Account details already registered.', 409)
    log_audit_event('user_registered', user_id=user.id, username=user.username, description='Native teacher registration pending approval')
    return jsonify(status='pending', message='Registration received. Administrator approval is required.'), 201


def own_student():
    # Roll numbers are not globally unique: require an authoritative FK link.
    student = current_user.student_profile
    if not student:
        abort(404)
    return student


def teacher_subject_ids():
    assigned = SubjectTeacherAssignment.query.filter_by(teacher_id=current_user.id, is_active=True).all()
    direct = Subject.query.filter_by(teacher_id=current_user.id).all()
    approved = ApprovalRequest.query.filter_by(teacher_id=current_user.id, status='approved').all()
    return {a.subject_id for a in assigned} | {s.id for s in direct} | {a.subject_id for a in approved}


def scoped_classes():
    query = Class.query
    if current_user.role in ('admin', 'director'):
        return query
    if current_user.role == 'hod':
        from utils.hod_service import get_hod_department
        dept = get_hod_department(current_user)
        return query.filter(Class.department_id == (dept.id if dept else -1))
    if current_user.role == 'student':
        return query.filter(Class.id == own_student().class_id)
    ids = {a.class_id for a in ClassTeacherAssignment.query.filter_by(teacher_id=current_user.id, is_active=True)}
    ids |= {s.class_id for s in Subject.query.filter(Subject.id.in_(teacher_subject_ids()))}
    return query.filter(Class.id.in_(ids))


def scoped_students():
    if current_user.role == 'student':
        return Student.query.filter_by(id=own_student().id)
    return Student.query.filter(Student.class_id.in_([c.id for c in scoped_classes()]))


def student_json(student):
    return dict(id=student.id, name=student.name, registration_number=student.registration_number or student.student_id,
                roll_number=student.roll_number, class_id=student.class_id, class_name=student.class_name,
                training_status=student.status_label, photo_status=student.photo_verification_status)


def page(query):
    try:
        number = int(request.args.get('page', 1))
        size = int(request.args.get('per_page', 25))
    except ValueError:
        abort(400)
    if number < 1 or not 1 <= size <= 100:
        abort(400)
    return query.offset((number - 1) * size).limit(size).all(), number, size


@native_api_bp.get('/dashboard')
@access(permission='view_dashboard')
def dashboard():
    students = scoped_students()
    classes = scoped_classes()
    if current_user.role == 'student':
        records = AttendanceRecord.query.filter_by(student_id=own_student().id)
        total = records.count()
        present = records.filter_by(status='present').count()
        metrics = [('Lectures', total), ('Present', present), ('Attendance', f'{present / total * 100:.1f}%' if total else '0%')]
        rows = [dict(title=r.subject.name, subtitle=r.date.isoformat(), status=r.status)
                for r in records.order_by(AttendanceRecord.date.desc(), AttendanceRecord.id.desc()).limit(10)]
        section = 'Recent attendance'
    else:
        metrics = [('Classes', classes.count()), ('Students', students.count())]
        rows = [dict(title=c.full_name, subtitle=c.department.name, status='Active' if c.is_active else 'Archived')
                for c in classes.order_by(Class.id).limit(20)]
        section = 'Classes'
    return jsonify(role=current_user.role, title=f'{current_user.role.title()} Dashboard',
                   metrics=[dict(label=k, value=str(v)) for k, v in metrics], sections=[dict(title=section, rows=rows)])


@native_api_bp.get('/students')
@access('admin', 'director', 'hod', 'teacher', permission='view_students')
def students():
    query = scoped_students().order_by(Student.id)
    items, number, size = page(query)
    return jsonify(items=[student_json(s) for s in items], page=number, per_page=size, total=query.count())


@native_api_bp.get('/student/profile')
@access('student', permission='view_profile')
def profile():
    return jsonify(student=student_json(own_student()))


@native_api_bp.get('/student/attendance')
@access('student', permission='view_attendance')
def student_attendance():
    query = AttendanceRecord.query.filter_by(student_id=own_student().id).order_by(AttendanceRecord.date.desc(), AttendanceRecord.id.desc())
    records, number, size = page(query)
    return jsonify(items=[dict(id=r.id, subject_id=r.subject_id, subject=r.subject.name, date=r.date.isoformat(),
                               time=r.time_slot, status=r.status, finalized=r.is_finalized) for r in records],
                   page=number, per_page=size, total=query.count())


def submission_json(sub):
    if sub is None:
        return None
    return dict(id=sub.id, student_id=sub.student_id, student_name=sub.student.name, class_id=sub.class_id,
                status=sub.status, version=sub.version, assigned_teacher_id=sub.assigned_teacher_id,
                images=[dict(id=i.id, status=i.status, flag_reason=i.flag_reason,
                             url=f'/api/v1/photos/{i.id}') for i in sub.images],
                reviews=[dict(action=r.action, comments=r.comments, created_at=r.created_at.isoformat()) for r in sub.review_history])


def latest(student):
    return PhotoVerificationRequest.query.filter_by(student_id=student.id).order_by(PhotoVerificationRequest.id.desc()).first()


def review_scope(sub):
    if not sub:
        abort(404)
    if not ClassTeacherAssignment.query.filter_by(class_id=sub.class_id, teacher_id=current_user.id, is_active=True).first():
        abort(404)
    if sub.student.class_id != sub.class_id:
        abort(409)
    return sub


@native_api_bp.get('/student/photos')
@access('student')
def student_photos():
    return jsonify(submission=submission_json(latest(own_student())))


def validate_photo(file):
    from PIL import Image
    from utils.image_utils import is_allowed_image
    if not file.filename or not is_allowed_image(file.filename):
        abort(400)
    file.seek(0, os.SEEK_END)
    size = file.tell()
    file.seek(0)
    if not 0 < size <= 10 * 1024 * 1024:
        abort(413)
    try:
        with Image.open(file.stream) as image:
            if image.format not in ('JPEG', 'PNG', 'WEBP') or image.width * image.height > 25_000_000:
                abort(400)
            image.verify()
    except HTTPException:
        raise
    except Exception:
        abort(400)
    finally:
        file.seek(0)


@native_api_bp.post('/student/photos')
@access('student')
def upload_photos():
    student = own_student()
    sub = latest(student)
    if sub and sub.status == 'PENDING_TEACHER':
        return error('Submission is locked for review.', 409)
    files = request.files.getlist('photos')
    existing = len(sub.images) if sub and sub.status in ('DRAFT', 'RESUBMISSION_REQUIRED') else 0
    if not files or existing + len(files) > 5:
        return error('Upload between one and five photos per submission.')
    for file in files:
        validate_photo(file)
    from utils.image_utils import save_and_optimize_student_photo
    from ai.detector import validate_image_quality
    saved = []
    folder = os.path.join(current_app.config['UPLOAD_FOLDER'], 'student_verification', f'student_{student.id}')
    try:
        for file in files:
            file.filename = uuid.uuid4().hex + '.jpg'
            path, thumb, name = save_and_optimize_student_photo(file, folder)
            saved.append((path, thumb, name))
            if not validate_image_quality(path, is_training=True)['is_valid']:
                return error('Photo quality check failed. Use a clear, well-lit image with one face.')
        if not sub or sub.status in ('TEACHER_APPROVED', 'REJECTED'):
            sub = PhotoVerificationRequest(student_id=student.id, class_id=student.class_id,
                                           version=sub.version + 1 if sub else 1, status='DRAFT')
            db.session.add(sub)
            db.session.flush()
        for path, thumb, name in saved:
            db.session.add(StudentPhotoSubmissionImage(submission_id=sub.id, student_id=student.id,
                                                      filepath=path, thumb_path=thumb, filename=name, status='PENDING'))
        db.session.commit()
        saved.clear()
        db.session.expire(sub, ['images'])
        return jsonify(submission=submission_json(sub)), 201
    finally:
        for path, thumb, _ in saved:
            for target in (path, thumb):
                Path(target).unlink(missing_ok=True)


def legacy_action(handler, *args, form=None):
    """Only explicitly selected handlers; callers verify persisted state after invoking."""
    old_form = request.form
    if form is not None:
        request.form = MultiDict(form)
    try:
        handler(*args)
    finally:
        request.form = old_form
        session.pop('_flashes', None)


@native_api_bp.post('/student/photos/submit')
@access('student')
def submit_photos():
    sub = latest(own_student())
    if not sub or not sub.images or sub.status not in ('DRAFT', 'RESUBMISSION_REQUIRED'):
        return error('An editable submission with photos is required.', 409)
    from routes.student import submit_verification_request
    legacy_action(submit_verification_request)
    if sub.status != 'PENDING_TEACHER':
        return error('Submission could not be completed.', 409)
    return jsonify(submission=submission_json(sub))


@native_api_bp.delete('/student/photos/<int:image_id>')
@access('student')
def delete_photo(image_id):
    student = own_student()
    image = StudentPhotoSubmissionImage.query.filter_by(id=image_id, student_id=student.id).first_or_404()
    sub = latest(student)
    if image.submission_id != sub.id or sub.status not in ('DRAFT', 'RESUBMISSION_REQUIRED'):
        return error('Photo is not editable.', 409)
    for path in (image.filepath, image.thumb_path):
        if path:
            safe_path(path)
    from routes.student import delete_verification_photo
    legacy_action(delete_verification_photo, image_id)
    return jsonify(deleted=True)


def safe_path(path):
    root = Path(current_app.config['UPLOAD_FOLDER']).resolve()
    target = Path(path).resolve()
    if not target.is_relative_to(root):
        abort(404)
    return target


@native_api_bp.get('/photos/<int:image_id>')
@access('student', 'teacher')
def photo(image_id):
    image = db.session.get(StudentPhotoSubmissionImage, image_id)
    if not image:
        abort(404)
    if current_user.role == 'student':
        if image.student_id != own_student().id:
            abort(404)
    else:
        review_scope(image.submission)
    path = safe_path(image.filepath)
    if not path.is_file():
        abort(404)
    return send_file(path)


@native_api_bp.get('/teacher/photo-reviews')
@access('teacher')
def photo_reviews():
    ids = [a.class_id for a in ClassTeacherAssignment.query.filter_by(teacher_id=current_user.id, is_active=True)]
    query = PhotoVerificationRequest.query.filter(PhotoVerificationRequest.class_id.in_(ids)).order_by(PhotoVerificationRequest.id.desc())
    items, number, size = page(query)
    return jsonify(items=[submission_json(s) for s in items], page=number, per_page=size, total=query.count())


@native_api_bp.post('/teacher/photo-reviews/<int:submission_id>')
@access('teacher')
def review_photos(submission_id):
    sub = review_scope(db.session.get(PhotoVerificationRequest, submission_id))
    if sub.status != 'PENDING_TEACHER' or latest(sub.student).id != sub.id:
        return error('Submission is not pending review.', 409)
    data = body()
    action = text(data, 'action', 30)
    comments = data.get('comments', '')
    flags = data.get('flagged_images', [])
    if action not in ('APPROVE', 'REJECT', 'REQUEST_RESUBMISSION') or not isinstance(comments, str) or len(comments) > 2000:
        abort(400)
    if action != 'APPROVE' and len(comments.strip()) < 5:
        return error('Provide a descriptive comment of at least five characters.')
    if not isinstance(flags, list) or any(type(i) is not int or i not in {im.id for im in sub.images} for i in flags):
        abort(400)
    from routes.teacher import photo_verification_action
    legacy_action(photo_verification_action, sub.id,
                  form=[('action', action), ('comments', comments)] + [('flagged_images', str(i)) for i in flags])
    expected = {'APPROVE': 'TEACHER_APPROVED', 'REJECT': 'REJECTED', 'REQUEST_RESUBMISSION': 'RESUBMISSION_REQUIRED'}[action]
    if sub.status != expected:
        return error('Review could not be completed.', 409)
    return jsonify(submission=submission_json(sub))


@native_api_bp.get('/teacher/subjects')
@access('teacher', permission='mark_attendance')
def subjects():
    return jsonify(items=[dict(id=s.id, name=s.name, class_id=s.class_id, class_name=s.class_ref.full_name)
                          for s in Subject.query.filter(Subject.id.in_(teacher_subject_ids())).order_by(Subject.id)])


@native_api_bp.post('/teacher/attendance/jobs')
@access('teacher', permission='mark_attendance')
def create_attendance_job():
    try:
        subject_id = int(request.form.get('subject_id', ''))
        day = date.fromisoformat(request.form.get('date', ''))
    except ValueError:
        abort(400)
    if subject_id not in teacher_subject_ids():
        abort(404)
    subject = db.session.get(Subject, subject_id)
    if not subject.class_ref.is_active:
        abort(409)
    lecture_time = request.form.get('time', '')
    if len(lecture_time) > 20:
        abort(400)
    photos = request.files.getlist('photos')
    if not 1 <= len(photos) <= 5:
        abort(400)
    for file in photos:
        validate_photo(file)
    if AttendanceRecord.query.filter_by(subject_id=subject_id, date=day).first():
        return error('Attendance already exists for this subject and date.', 409)
    from utils.job_manager import attendance_jobs
    # Ownership lives on the same locked store as progress; legacy jobs remain invisible.
    with attendance_jobs.lock:
        if any(j.get('native_subject_id') == subject_id and j.get('native_date') == day.isoformat()
               and j['status'] in ('queued', 'running') for j in attendance_jobs.jobs.values()):
            return error('An attendance job is already running for this session.', 409)
        job_id = uuid.uuid4().hex
        attendance_jobs.jobs[job_id] = dict(job_id=job_id, status='queued', progress=5,
            owner_id=current_user.id, native_subject_id=subject_id, native_date=day.isoformat(),
            message='Queued', result=None, error=None)
    from utils.image_utils import save_and_optimize_student_photo
    from routes.teacher import run_attendance_background_job
    folder = os.path.join(current_app.config['UPLOAD_FOLDER'], 'native_jobs', job_id)
    paths = []
    try:
        for file in photos:
            file.filename = uuid.uuid4().hex + '.jpg'
            path, _, _ = save_and_optimize_student_photo(file, folder, max_dim=4096)
            paths.append(path)
        attendance_jobs.submit_task(run_attendance_background_job, job_id, current_app._get_current_object(),
                                   current_user.id, subject_id, day, lecture_time, paths, False)
    except Exception:
        attendance_jobs.fail_job(job_id, 'Unable to start processing.')
        raise
    return jsonify(job_id=job_id, status='queued'), 202


@native_api_bp.get('/teacher/attendance/jobs/<job_id>')
@access('teacher', permission='mark_attendance')
def attendance_job(job_id):
    from utils.job_manager import attendance_jobs
    with attendance_jobs.lock:
        job = dict(attendance_jobs.jobs.get(job_id, {}))
    if job.get('owner_id') != current_user.id or job.get('native_subject_id') not in teacher_subject_ids():
        abort(404)
    result = job.get('result')
    return jsonify(job_id=job_id, status=job['status'], progress=job['progress'],
                   message={'queued': 'Queued', 'running': 'Processing classroom photos', 'completed': 'Attendance recorded',
                            'failed': 'Processing failed. Contact your administrator.'}.get(job['status'], 'Processing'),
                   result={k: result[k] for k in ('total_students', 'present_count', 'absent_count')} if result else None)

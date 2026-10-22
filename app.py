from flask import Flask
from config import Config
from extensions import db, login_manager, csrf
from flask_login import current_user
import os

def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    app.config.setdefault('WTF_CSRF_CHECK_DEFAULT', False)
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)

    from models import User
    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    # Global context: pending approvals badge + today date + permission helper
    @app.context_processor
    def inject_globals():
        from datetime import date
        from utils.auth_utils import user_has_permission
        ctx = {
            'today': str(date.today()),
            'has_permission': lambda perm: user_has_permission(current_user, perm)
        }
        if current_user.is_authenticated:
            if current_user.role == 'admin':
                from models import ApprovalRequest, PendingStudent
                ctx['pending_approvals_count'] = ApprovalRequest.query.filter_by(status='pending').count()
                ctx['pending_students_count'] = PendingStudent.query.filter_by(status='pending').count()
            elif current_user.role == 'hod':
                from utils.hod_service import get_hod_department
                dept = get_hod_department(current_user)
                if dept:
                    from models import ApprovalRequest, PendingStudent, Class
                    from sqlalchemy import or_, func
                    class_ids = [c.id for c in Class.query.filter_by(department_id=dept.id).all()]
                    ctx['pending_approvals_count'] = ApprovalRequest.query.filter(
                        ApprovalRequest.class_id.in_(class_ids or [0]),
                        ApprovalRequest.status == 'pending'
                    ).count()
                    ctx['pending_students_count'] = PendingStudent.query.filter(
                        PendingStudent.status == 'pending',
                        or_(
                            PendingStudent.class_id.in_(class_ids or [0]),
                            func.lower(PendingStudent.branch) == dept.code.lower(),
                            func.lower(PendingStudent.branch) == dept.name.lower()
                        )
                    ).count()
                else:
                    ctx['pending_approvals_count'] = 0
                    ctx['pending_students_count'] = 0
            elif current_user.role == 'teacher':
                from models import PhotoVerificationRequest, ClassTeacherAssignment
                active_cta = ClassTeacherAssignment.query.filter_by(teacher_id=current_user.id, is_active=True).all()
                assigned_class_ids = [a.class_id for a in active_cta]
                ctx['pending_photo_reviews_count'] = PhotoVerificationRequest.query.filter(
                    PhotoVerificationRequest.class_id.in_(assigned_class_ids or [0]),
                    PhotoVerificationRequest.status == 'PENDING_TEACHER'
                ).count()
            elif current_user.role == 'student':
                student = current_user.student_profile
                if not student:
                    from models import Student
                    student = Student.query.filter((Student.student_id == current_user.username) | (Student.roll_number == current_user.username)).first()
                ctx['student_verification_status'] = student.photo_verification_status if student else 'NOT_SUBMITTED'

            from models import Notification
            notifs = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc()).limit(10).all()
            ctx['unread_notifications_count'] = sum(1 for n in notifs if not n.is_read)
            ctx['user_notifications'] = notifs
        return ctx


    from routes.auth import auth_bp
    from routes.admin import admin_bp
    from routes.teacher import teacher_bp
    from routes.student import student_bp
    from routes.hod import hod_bp
    from routes.director import director_bp
    from routes.native_api import native_api_bp

    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(admin_bp, url_prefix='/admin')
    app.register_blueprint(teacher_bp, url_prefix='/teacher')
    app.register_blueprint(student_bp, url_prefix='/student')
    app.register_blueprint(hod_bp, url_prefix='/hod')
    app.register_blueprint(director_bp, url_prefix='/director')
    app.register_blueprint(native_api_bp)

    @app.route('/')
    def index():
        from utils.auth_utils import redirect_to_role_dashboard
        from flask import redirect, url_for
        if current_user.is_authenticated:
            return redirect_to_role_dashboard(current_user)
        return redirect(url_for('auth.login'))

    @app.route('/notifications/read/<int:notif_id>', methods=['POST'])
    def mark_notification_read(notif_id):
        from models import Notification
        from flask import jsonify
        if not current_user.is_authenticated:
            return jsonify({'success': False, 'error': 'Unauthorized'}), 401
        notif = Notification.query.get(notif_id)
        if notif and notif.user_id == current_user.id:
            notif.is_read = True
            db.session.commit()
            return jsonify({'success': True})
        return jsonify({'success': False, 'error': 'Not found'}), 404

    @app.route('/notifications/read-all', methods=['POST'])
    def mark_all_notifications_read():
        from models import Notification
        from flask import jsonify
        if not current_user.is_authenticated:
            return jsonify({'success': False, 'error': 'Unauthorized'}), 401
        Notification.query.filter_by(user_id=current_user.id, is_read=False).update({'is_read': True})
        db.session.commit()
        return jsonify({'success': True})

    @app.route('/api/search')
    def global_search():
        from flask import jsonify, request, url_for
        from models import User, Student, PendingStudent, Class, Subject, Department
        if not current_user.is_authenticated:
            return jsonify({'results': []})

        query = request.args.get('q', '').strip()
        if not query:
            return jsonify({'results': []})

        pattern = f"%{query}%"
        results = []

        # 1. Search Active / Enrolled Students
        students = Student.query.filter(
            (Student.name.ilike(pattern)) |
            (Student.student_id.ilike(pattern)) |
            (Student.roll_number.ilike(pattern)) |
            (Student.branch.ilike(pattern)) |
            (Student.email.ilike(pattern))
        ).limit(6).all()

        seen_names = set()
        for s in students:
            seen_names.add(s.name.strip().lower())
            cls_name = s.class_ref.full_name if s.class_ref else 'Unassigned'
            dept_code = s.class_ref.department.code if (s.class_ref and s.class_ref.department) else ''
            sub_info = f"ID: {s.student_id} · Roll: {s.roll_number or '-'} · {cls_name}"

            url = '#'
            if current_user.role == 'admin':
                url = url_for('admin.student_training')
            elif current_user.role == 'hod':
                url = url_for('hod.students')
            elif current_user.role == 'teacher':
                url = url_for('teacher.classes')
            elif current_user.role == 'student':
                url = url_for('student.dashboard')
            elif current_user.role == 'director':
                url = url_for('director.dashboard')

            results.append({
                'type': 'student',
                'title': s.name,
                'subtitle': sub_info,
                'badge': s.branch or dept_code or 'Enrolled',
                'url': url,
                'icon': 'fa-graduation-cap'
            })

        # 2. Search Pending / Registered Student Applications
        pending_students = PendingStudent.query.filter(
            (PendingStudent.name.ilike(pattern)) |
            (PendingStudent.email.ilike(pattern)) |
            (PendingStudent.phone.ilike(pattern)) |
            (PendingStudent.branch.ilike(pattern)) |
            (PendingStudent.generated_reg_number.ilike(pattern))
        ).limit(6).all()

        for p in pending_students:
            if p.name.strip().lower() in seen_names and p.status == 'verified':
                continue
            status_label = (p.status or 'pending').capitalize()
            sub_info = f"Branch: {p.branch} · {p.email} · Application: {status_label}"

            url = '#'
            if current_user.role == 'admin':
                url = url_for('admin.student_training')
            elif current_user.role == 'hod':
                url = url_for('hod.students')
            elif current_user.role == 'teacher':
                url = url_for('teacher.classes')
            elif current_user.role == 'director':
                url = url_for('director.dashboard')

            results.append({
                'type': 'pending_student',
                'title': p.name,
                'subtitle': sub_info,
                'badge': f"App: {status_label}",
                'url': url,
                'icon': 'fa-id-card-clip'
            })

        # 3. Search Faculty / Teachers / HOD
        staff_members = User.query.filter(
            (User.role.in_(['teacher', 'hod', 'director'])) &
            ((User.name.ilike(pattern)) | (User.username.ilike(pattern)) |
             (User.department.ilike(pattern)) | (User.employee_id.ilike(pattern)) |
             (User.email.ilike(pattern)))
        ).limit(4).all()

        for t in staff_members:
            url = '#'
            if current_user.role == 'admin':
                url = url_for('admin.staff_log')
            elif current_user.role == 'hod':
                url = url_for('hod.faculty')
            elif current_user.role == 'teacher':
                url = url_for('teacher.dashboard')
            elif current_user.role == 'director':
                url = url_for('director.dashboard')

            status_text = 'Active' if t.is_active_account else 'Pending Approval'
            badge_role = t.role.upper()
            results.append({
                'type': 'faculty',
                'title': t.name,
                'subtitle': f"{t.display_designation} · {t.department or 'Faculty'} · ID: {t.employee_id or t.username} · {status_text}",
                'badge': badge_role,
                'url': url,
                'icon': 'fa-chalkboard-user'
            })

        # 4. Search Classes & Divisions
        classes = Class.query.filter(
            (Class.name.ilike(pattern)) | (Class.section.ilike(pattern))
        ).limit(4).all()

        for c in classes:
            dept_code = c.department.code if c.department else ''
            url = '#'
            if current_user.role == 'admin':
                url = url_for('admin.dashboard')
            elif current_user.role == 'hod':
                url = url_for('hod.classes')
            elif current_user.role == 'teacher':
                url = url_for('teacher.classes')
            elif current_user.role == 'director':
                url = url_for('director.dashboard')

            results.append({
                'type': 'class',
                'title': c.full_name,
                'subtitle': f"{c.department.name if c.department else ''} · Year {c.year or 1}",
                'badge': dept_code or 'Class',
                'url': url,
                'icon': 'fa-landmark'
            })

        # 5. Search Departments
        depts = Department.query.filter(
            (Department.name.ilike(pattern)) | (Department.code.ilike(pattern))
        ).limit(3).all()

        for d in depts:
            url = '#'
            if current_user.role == 'admin':
                url = url_for('admin.dashboard')
            elif current_user.role == 'hod':
                url = url_for('hod.dashboard')
            elif current_user.role == 'director':
                url = url_for('director.dashboard')
            else:
                url = url_for('teacher.dashboard')

            results.append({
                'type': 'department',
                'title': d.name,
                'subtitle': f"Department Code: {d.code} · Year {d.year or 1}",
                'badge': d.code,
                'url': url,
                'icon': 'fa-building-columns'
            })

        # 6. Search Subjects
        subjects = Subject.query.filter(
            (Subject.name.ilike(pattern)) | (Subject.code.ilike(pattern))
        ).limit(4).all()

        for subj in subjects:
            cls_info = subj.class_ref.full_name if subj.class_ref else ''
            t_info = subj.teacher.name if subj.teacher else 'Unassigned'
            url = '#'
            if current_user.role == 'teacher':
                url = url_for('teacher.classes', subject_id=subj.id)
            elif current_user.role == 'hod':
                url = url_for('hod.classes')
            elif current_user.role == 'admin':
                url = url_for('admin.dashboard')
            elif current_user.role == 'director':
                url = url_for('director.dashboard')

            results.append({
                'type': 'subject',
                'title': subj.name,
                'subtitle': f"Code: {subj.code or '-'} · {cls_info} · Faculty: {t_info}",
                'badge': subj.code or 'Subject',
                'url': url,
                'icon': 'fa-book-bookmark'
            })

        return jsonify({'results': results, 'total': len(results), 'query': query})

    with app.app_context():
        # Safe migration checks for schema extensions
        try:
            from sqlalchemy import inspect, text
            inspector = inspect(db.engine)
            existing_tables = inspector.get_table_names()

            if 'students' in existing_tables:
                columns = [c['name'] for c in inspector.get_columns('students')]
                if 'training_status' not in columns:
                    with db.engine.connect() as conn:
                        conn.execute(text("ALTER TABLE students ADD COLUMN training_status VARCHAR(30) DEFAULT 'Not Trained'"))
                        conn.commit()

            if 'users' in existing_tables:
                user_cols = [c['name'] for c in inspector.get_columns('users')]
                if 'designation' not in user_cols:
                    with db.engine.connect() as conn:
                        conn.execute(text("ALTER TABLE users ADD COLUMN designation VARCHAR(100) DEFAULT 'Faculty'"))
                        conn.commit()

            if 'classes' in existing_tables:
                class_cols = [c['name'] for c in inspector.get_columns('classes')]
                if 'is_active' not in class_cols:
                    with db.engine.connect() as conn:
                        conn.execute(text("ALTER TABLE classes ADD COLUMN is_active BOOLEAN DEFAULT 1"))
                        conn.commit()
        except Exception as e:
            print(f"[DB INIT] Column check notice: {e}")

        db.create_all()

        try:
            from migrations.safe_migrate import run_safe_migrations
            run_safe_migrations(app)
        except Exception as e:
            print(f"[DB INIT] Migration runner notice: {e}")

        seed_demo_data()

    return app

def seed_demo_data():
    from models import User, Department, Class, Subject, Student, Role, Permission, RolePermission
    from utils.auth_utils import DEFAULT_ROLE_PERMISSIONS

    # 1. Seed Roles & Permissions
    for role_name in ['admin', 'director', 'hod', 'teacher', 'student']:
        role = Role.query.filter_by(name=role_name).first()
        if not role:
            role = Role(name=role_name, description=f"{role_name.title()} access role")
            db.session.add(role)
    db.session.commit()

    for perm_code in DEFAULT_ROLE_PERMISSIONS['admin']:
        perm = Permission.query.filter_by(code=perm_code).first()
        if not perm:
            perm = Permission(code=perm_code, name=perm_code.replace('_', ' ').title())
            db.session.add(perm)
    db.session.commit()

    if User.query.first():
        # Ensure demo accounts exist even if DB already had users
        seed_missing_demo_accounts()
        return

    # 2. Seed Master Admin
    admin = User(
        username='admin',
        name='Admin User',
        role='admin',
        email='admin@smartattend.edu',
        department='Administration',
        employee_id='ADM001',
        is_active_account=True
    )
    admin.set_password('admin')
    db.session.add(admin)

    # 3. Seed Demo Department, Class, Subject
    dept = Department(name='Computer Science & Engineering', code='CSE', year=1)
    db.session.add(dept)
    db.session.flush()

    cls = Class(name='First Year CSE', section='A', year=1, department_id=dept.id)
    db.session.add(cls)
    db.session.flush()

    subj = Subject(name='Data Structures & Algorithms', code='CS101', class_id=cls.id, credits=4)
    db.session.add(subj)

    # 4. Seed Demo HOD, Director, Teacher
    seed_demo_staff(dept.name)
    seed_standard_departments()

    db.session.commit()
    print("✅ System initialized securely with unified auth & role-based demo accounts.")

def seed_missing_demo_accounts():
    from models import User, Department
    dept = Department.query.first()
    dept_name = dept.name if dept else 'Computer Science & Engineering'
    seed_demo_staff(dept_name)
    seed_standard_departments()
    db.session.commit()

def seed_standard_departments():
    from models import Department, Class
    departments_to_seed = [
        {"name": "Information Technology", "code": "IT", "year": 1},
        {"name": "Cyber Security", "code": "CYBER", "year": 1},
        {"name": "Artificial Intelligence", "code": "AI", "year": 1},
        {"name": "Electronics & Telecommunication", "code": "ENTC", "year": 1},
        {"name": "Civil Engineering", "code": "CIVIL", "year": 1},
        {"name": "Mechanical Engineering", "code": "MECH", "year": 1},
        {"name": "Data Science", "code": "DS", "year": 1},
    ]

    for d_data in departments_to_seed:
        dept = Department.query.filter(
            db.or_(
                Department.code == d_data["code"],
                db.func.lower(Department.name) == d_data["name"].lower()
            )
        ).first()
        if not dept:
            dept = Department(name=d_data["name"], code=d_data["code"], year=d_data["year"])
            db.session.add(dept)
            db.session.flush()

        cls = Class.query.filter_by(department_id=dept.id).first()
        if not cls:
            cls = Class(name=dept.name, section="A", year=dept.year or 1, department_id=dept.id)
            db.session.add(cls)

    db.session.commit()

def seed_demo_staff(dept_name):
    from models import User

    # HOD
    if not User.query.filter_by(username='HOD001').first():
        hod = User(
            username='HOD001',
            name='Dr. Robert Vance',
            role='hod',
            email='hod.cse@smartattend.edu',
            department=dept_name,
            employee_id='HOD001',
            is_active_account=True
        )
        hod.set_password('hod123')
        db.session.add(hod)

    # Director
    if not User.query.filter_by(username='DIR001').first():
        director = User(
            username='DIR001',
            name='Dr. Eleanor Sterling',
            role='director',
            email='director@smartattend.edu',
            department='Executive Office',
            employee_id='DIR001',
            is_active_account=True
        )
        director.set_password('dir123')
        db.session.add(director)

    # Teacher
    if not User.query.filter_by(username='TCH001').first():
        teacher = User(
            username='TCH001',
            name='Prof. Alan Turing',
            role='teacher',
            email='alan.turing@smartattend.edu',
            department=dept_name,
            employee_id='TCH001',
            is_active_account=True
        )
        teacher.set_password('tch123')
        db.session.add(teacher)

if __name__ == '__main__':
    app = create_app()
    port = int(os.environ.get('PORT', 5000))
    host = os.environ.get('HOST', '127.0.0.1')
    app.run(debug=True, host=host, port=port)

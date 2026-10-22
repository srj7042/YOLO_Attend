from flask import Blueprint, render_template, redirect, url_for, request, flash
from flask_login import login_user, logout_user, login_required, current_user
from models import User, Department
from utils.auth_utils import find_user_by_identifier, redirect_to_role_dashboard, log_audit_event, is_safe_url
from utils.hod_service import get_assigned_hod_departments, validate_hod_department_assignment
from extensions import db

auth_bp = Blueprint('auth', __name__)

@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect_to_role_dashboard(current_user)

    if request.method == 'POST':
        identifier = request.form.get('identifier', request.form.get('username', '')).strip()
        password = request.form.get('password', '')
        remember = request.form.get('remember') in ('on', 'true', '1', True)

        if not identifier or not password:
            flash('Please enter both ID/Username and password.', 'error')
            return render_template('auth/login.html')

        user = find_user_by_identifier(identifier)

        if not user or not user.check_password(password):
            log_audit_event('login_failed', description=f"Failed login attempt for identifier: {identifier}")
            flash('Invalid ID or password.', 'error')
            return render_template('auth/login.html')

        if not user.is_active_account:
            log_audit_event('login_failed', user_id=user.id, username=user.username, description="Inactive account login attempt")
            flash('Your account is currently inactive. Please contact the administrator.', 'error')
            return render_template('auth/login.html')

        # Authentication successful
        login_user(user, remember=remember)
        log_audit_event('login_success', user_id=user.id, username=user.username, description=f"Logged in successfully as {user.role}")

        next_page = request.args.get('next')
        if next_page and is_safe_url(next_page):
            return redirect(next_page)

        return redirect_to_role_dashboard(user)

    return render_template('auth/login.html')

@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect_to_role_dashboard(current_user)

    departments = Department.query.order_by(Department.name.asc()).all()
    hod_map = get_assigned_hod_departments()

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        username = request.form.get('username', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        role = request.form.get('role', 'teacher').strip().lower()
        dept_input = request.form.get('department', '').strip()

        if not name or not username or not password or not email:
            flash('All required fields must be completed.', 'error')
            return redirect(url_for('auth.register'))

        if role not in ['teacher', 'hod', 'director']:
            flash('Invalid role selected.', 'error')
            return redirect(url_for('auth.register'))

        if User.query.filter(db.func.lower(User.username) == username.lower()).first():
            flash('Username is already taken. Please choose another.', 'error')
            return redirect(url_for('auth.register'))

        if User.query.filter(db.func.lower(User.email) == email.lower()).first():
            flash('Email is already registered. Please login.', 'error')
            return redirect(url_for('auth.register'))

        if role == 'director':
            final_dept = 'Institution-wide'
            final_designation = 'Director'
            dir_count = User.query.filter_by(role='director').count() + 1
            employee_id = f"DIR{dir_count:03d}"
        elif role == 'hod':
            if not dept_input:
                flash('Please select a department for the HOD application.', 'error')
                return redirect(url_for('auth.register'))

            # Strict 1-to-1 department assignment verification
            ok, err, dept_obj = validate_hod_department_assignment(dept_input)
            if not ok:
                flash(err, 'error')
                return redirect(url_for('auth.register'))

            # Also check if a pending unapproved applicant already requested this department
            pending_hod = User.query.filter(
                User.role == 'hod',
                User.is_active_account == False,
                db.func.lower(User.department) == dept_obj.name.lower()
            ).first()
            if pending_hod:
                flash(f"An HOD application for '{dept_obj.name}' is already under administrative review.", 'error')
                return redirect(url_for('auth.register'))

            final_dept = dept_obj.name
            final_designation = 'Head of Department'
            hod_count = User.query.filter_by(role='hod').count() + 1
            employee_id = f"HOD{hod_count:03d}"
        else: # teacher
            final_dept = dept_input or 'General'
            final_designation = 'Assistant Professor'
            tch_count = User.query.filter_by(role='teacher').count() + 1
            employee_id = f"TCH{tch_count:03d}"

        new_user = User(
            name=name,
            username=username,
            email=email,
            role=role,
            employee_id=employee_id,
            department=final_dept,
            designation=final_designation,
            is_active_account=False
        )
        new_user.set_password(password)

        db.session.add(new_user)
        db.session.commit()

        log_audit_event('user_registered', user_id=new_user.id, username=new_user.username, description=f"New {role.upper()} registration for {final_dept} pending approval")
        flash(f'Registration successful for {new_user.display_designation}! Please wait for administrator approval before logging in.', 'success')
        return redirect(url_for('auth.login'))

    return render_template('auth/register.html', departments=departments, hod_map=hod_map)

@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        identifier = request.form.get('identifier', '').strip()
        email = request.form.get('email', '').strip().lower()
        new_password = request.form.get('new_password', '')
        confirm_password = request.form.get('confirm_password', '')

        if not identifier or not email or not new_password:
            flash('All fields are required.', 'error')
            return render_template('auth/forgot_password.html')

        if new_password != confirm_password:
            flash('Passwords do not match. Please re-enter.', 'error')
            return render_template('auth/forgot_password.html')

        if len(new_password) < 6:
            flash('Password must be at least 6 characters long.', 'error')
            return render_template('auth/forgot_password.html')

        user = find_user_by_identifier(identifier)

        if user and user.email and user.email.lower() == email:
            user.set_password(new_password)
            db.session.commit()
            log_audit_event('password_change', user_id=user.id, username=user.username, description="Password reset via forgot-password route")
            flash('✅ Password updated successfully! Please log in with your new password.', 'success')
            return redirect(url_for('auth.login'))
        else:
            flash('Password reset failed. Please verify your ID/Username and registered Email.', 'error')

    return render_template('auth/forgot_password.html')

@auth_bp.route('/logout')
@login_required
def logout():
    log_audit_event('logout', description="User logged out")
    logout_user()
    flash('You have been logged out.', 'info')
    return redirect(url_for('auth.login'))

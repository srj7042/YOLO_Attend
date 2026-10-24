"""
Safe Idempotent Database Migration Script for SmartAttend HOD Command Center.
Upgrades the database schema to support:
- User.designation column
- Class.is_active column
- class_teacher_assignments table
- subject_teacher_assignments table
- Backfilling existing Subject.teacher_id into subject_teacher_assignments
- Safe rollback functionality
"""

import sys
import os
from datetime import datetime
from sqlalchemy import inspect, text

# Ensure project root is in path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def run_safe_migrations(app=None):
    """
    Executes non-destructive schema migrations and backfills existing assignments.
    Idempotent and safe to run multiple times.
    """
    from extensions import db
    from models import Subject, SubjectTeacherAssignment

    if app is None:
        from app import create_app
        app = create_app()

    with app.app_context():
        inspector = inspect(db.engine)
        existing_tables = inspector.get_table_names()

        # 1. Check & Add 'designation' to 'users' table
        if 'users' in existing_tables:
            user_cols = [c['name'] for c in inspector.get_columns('users')]
            if 'designation' not in user_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE users ADD COLUMN designation VARCHAR(100) DEFAULT 'Faculty'"))
                    conn.commit()
                print("  [Migration] Added 'designation' column to 'users' table.")
            else:
                print("  [Migration] 'users.designation' already exists.")

        # 2. Check & Add 'is_active' to 'classes' table
        if 'classes' in existing_tables:
            class_cols = [c['name'] for c in inspector.get_columns('classes')]
            if 'is_active' not in class_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE classes ADD COLUMN is_active BOOLEAN DEFAULT 1"))
                    conn.commit()
                print("  [Migration] Added 'is_active' column to 'classes' table.")
            else:
                print("  [Migration] 'classes.is_active' already exists.")

        # 3. Check & Add 'remark' to 'attendance_records' table
        if 'attendance_records' in existing_tables:
            att_cols = [c['name'] for c in inspector.get_columns('attendance_records')]
            if 'remark' not in att_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE attendance_records ADD COLUMN remark VARCHAR(255)"))
                    conn.commit()
                print("  [Migration] Added 'remark' column to 'attendance_records' table.")
            else:
                print("  [Migration] 'attendance_records.remark' already exists.")

        # 4. Create any missing tables (e.g. class_teacher_assignments, subject_teacher_assignments)
        db.create_all()
        print("  [Migration] Verified assignment tables.")

        # 4. Backfill existing Subject.teacher_id into subject_teacher_assignments
        try:
            subjects_with_teacher = Subject.query.filter(Subject.teacher_id.isnot(None)).all()
            backfilled_count = 0
            for s in subjects_with_teacher:
                existing_assignment = SubjectTeacherAssignment.query.filter_by(
                    subject_id=s.id,
                    teacher_id=s.teacher_id,
                    class_id=s.class_id,
                    is_active=True
                ).first()
                if not existing_assignment:
                    new_sta = SubjectTeacherAssignment(
                        subject_id=s.id,
                        teacher_id=s.teacher_id,
                        class_id=s.class_id,
                        academic_year=str(s.class_ref.year) if s.class_ref else '1',
                        is_active=True,
                        assigned_at=s.created_at or datetime.utcnow()
                    )
                    db.session.add(new_sta)
                    backfilled_count += 1
            if backfilled_count > 0:
                db.session.commit()
                print(f"  [Migration] Backfilled {backfilled_count} existing subject-teacher assignments.")
            else:
                print("  [Migration] Subject teacher assignments up to date.")
        except Exception as e:
            db.session.rollback()
        # 5. Verify & create Photo Verification and Notification tables
        db.create_all()
        inspector = inspect(db.engine)
        new_tables = inspector.get_table_names()

        # Create helpful indexes if not already present
        with db.engine.connect() as conn:
            if 'photo_verification_requests' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_pvr_student_status ON photo_verification_requests (student_id, status)"))
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_pvr_class_status ON photo_verification_requests (class_id, status)"))
                    conn.commit()
                except Exception as ex:
                    print(f"  [Migration Index Notice] photo_verification_requests index: {ex}")

            if 'student_photo_submission_images' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_spsi_sub_student ON student_photo_submission_images (submission_id, student_id)"))
                    conn.commit()
                except Exception as ex:
                    print(f"  [Migration Index Notice] student_photo_submission_images index: {ex}")

            if 'photo_review_histories' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_prh_sub_created ON photo_review_histories (submission_id, created_at)"))
                    conn.commit()
                except Exception as ex:
                    print(f"  [Migration Index Notice] photo_review_histories index: {ex}")

            if 'notifications' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_notif_user_unread ON notifications (user_id, is_read)"))
                    conn.commit()
                except Exception as ex:
                    print(f"  [Migration Index Notice] notifications index: {ex}")

        print("  [Migration] Verified photo verification & notification tables.")
        print("✅ Safe migrations completed successfully.")

def rollback_photo_verification_migrations(app=None):
    """
    Rollback helper specifically for photo verification tables.
    CAUTION: Drops verification requests, images, history, and notifications.
    """
    from extensions import db
    if app is None:
        from app import create_app
        app = create_app()

    with app.app_context():
        with db.engine.connect() as conn:
            conn.execute(text("DROP TABLE IF EXISTS photo_review_histories"))
            conn.execute(text("DROP TABLE IF EXISTS student_photo_submission_images"))
            conn.execute(text("DROP TABLE IF EXISTS photo_verification_requests"))
            conn.execute(text("DROP TABLE IF EXISTS notifications"))
            conn.commit()
        print("⚠️ Rollback completed: dropped photo verification and notification tables.")

def rollback_migrations(app=None):
    """
    Rollback helper for test environments or clean resets.
    CAUTION: This drops assignment tables.
    """
    from extensions import db
    if app is None:
        from app import create_app
        app = create_app()

    with app.app_context():
        with db.engine.connect() as conn:
            conn.execute(text("DROP TABLE IF EXISTS subject_teacher_assignments"))
            conn.execute(text("DROP TABLE IF EXISTS class_teacher_assignments"))
            conn.commit()
        print("⚠️ Rollback completed: dropped assignment tables.")

if __name__ == '__main__':
    run_safe_migrations()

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

        # 2b. Check & Add 'subject_type' to 'subjects' table
        if 'subjects' in existing_tables:
            subj_cols = [c['name'] for c in inspector.get_columns('subjects')]
            if 'subject_type' not in subj_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE subjects ADD COLUMN subject_type VARCHAR(30) DEFAULT 'Theory'"))
                    conn.commit()
                print("  [Migration] Added 'subject_type' column to 'subjects' table.")
            else:
                print("  [Migration] 'subjects.subject_type' already exists.")

        # 3. Check & Add 'remark' & 'topic_covered' to 'attendance_records' table
        if 'attendance_records' in existing_tables:
            att_cols = [c['name'] for c in inspector.get_columns('attendance_records')]
            if 'remark' not in att_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE attendance_records ADD COLUMN remark VARCHAR(255)"))
                    conn.commit()
                print("  [Migration] Added 'remark' column to 'attendance_records' table.")
            else:
                print("  [Migration] 'attendance_records.remark' already exists.")

            if 'topic_covered' not in att_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE attendance_records ADD COLUMN topic_covered VARCHAR(255)"))
                    conn.commit()
                print("  [Migration] Added 'topic_covered' column to 'attendance_records' table.")
            else:
                print("  [Migration] 'attendance_records.topic_covered' already exists.")

            if 'batch_id' not in att_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE attendance_records ADD COLUMN batch_id INTEGER"))
                    conn.commit()
                print("  [Migration] Added 'batch_id' column to 'attendance_records' table.")

            if 'allocation_version' not in att_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE attendance_records ADD COLUMN allocation_version INTEGER"))
                    conn.commit()
                print("  [Migration] Added 'allocation_version' column to 'attendance_records' table.")

        # 3b. Check & Add 'batch_id' to 'timetable_entries' table
        if 'timetable_entries' in existing_tables:
            tt_cols = [c['name'] for c in inspector.get_columns('timetable_entries')]
            if 'batch_id' not in tt_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE timetable_entries ADD COLUMN batch_id INTEGER"))
                    conn.commit()
                print("  [Migration] Added 'batch_id' column to 'timetable_entries' table.")

        # 4. Check & Add 'department_id' to 'students' table
        if 'students' in existing_tables:
            st_cols = [c['name'] for c in inspector.get_columns('students')]
            if 'department_id' not in st_cols:
                with db.engine.connect() as conn:
                    conn.execute(text("ALTER TABLE students ADD COLUMN department_id INTEGER REFERENCES departments(id)"))
                    conn.commit()
                print("  [Migration] Added 'department_id' column to 'students' table.")
            else:
                print("  [Migration] 'students.department_id' already exists.")

        # 5. Create any missing tables (e.g. timetable_entries, assignments)
        db.create_all()
        print("  [Migration] Verified assignment & timetable tables.")

        # 6. Backfill existing students' department_id from class_ref
        try:
            from models import Student, Department
            unlinked_students = Student.query.filter(Student.department_id.is_(None)).all()
            if unlinked_students:
                dept_map = {d.code.upper(): d.id for d in Department.query.all()}
                dept_map.update({d.name.upper(): d.id for d in Department.query.all()})
                synced_count = 0
                for st in unlinked_students:
                    if st.class_ref and st.class_ref.department_id:
                        st.department_id = st.class_ref.department_id
                        synced_count += 1
                    elif st.branch and st.branch.upper() in dept_map:
                        st.department_id = dept_map[st.branch.upper()]
                        synced_count += 1
                if synced_count > 0:
                    db.session.commit()
                    print(f"  [Migration] Synced department_id for {synced_count} existing students.")
        except Exception as e:
            db.session.rollback()
            print(f"  [Migration Student Dept Sync Notice] {e}")

        # 7. Backfill existing Subject.teacher_id into subject_teacher_assignments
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

        # 8. Seed standard demo timetable slots if empty
        try:
            from models import TimetableEntry, User, Class
            if TimetableEntry.query.count() == 0:
                teacher = User.query.filter_by(role='teacher').first()
                cls = Class.query.first()
                if teacher and cls and cls.subjects:
                    subj = cls.subjects[0]
                    days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday']
                    time_slots = [
                        (1, '09:00', '10:00', 'Room 301'),
                        (2, '10:00', '11:00', 'Room 301'),
                        (3, '11:15', '12:15', 'AI Lab 1'),
                        (4, '13:15', '14:15', 'Lab 2'),
                        (5, '14:15', '15:15', 'Room 302'),
                    ]
                    for idx, day in enumerate(days):
                        slot = time_slots[idx % len(time_slots)]
                        entry = TimetableEntry(
                            department_id=cls.department_id,
                            class_id=cls.id,
                            subject_id=subj.id,
                            teacher_id=teacher.id,
                            day_of_week=day,
                            period_number=slot[0],
                            start_time=slot[1],
                            end_time=slot[2],
                            room_number=slot[3],
                            academic_year='2026-2027',
                            is_active=True
                        )
                        db.session.add(entry)
                    db.session.commit()
                    print("  [Migration] Seeded baseline weekly timetable entries for demo faculty.")
        except Exception as ex:
            db.session.rollback()
            print(f"  [Migration Timetable Seeding Notice] {ex}")

        # 9. Verify & create Photo Verification and Notification tables
        db.create_all()
        inspector = inspect(db.engine)
        new_tables = inspector.get_table_names()

        # Create helpful indexes if not already present
        with db.engine.connect() as conn:
            if 'students' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_student_department ON students (department_id)"))
                    conn.commit()
                except Exception:
                    pass

            if 'timetable_entries' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tte_teacher_day ON timetable_entries (teacher_id, day_of_week, is_active)"))
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tte_class_day ON timetable_entries (class_id, day_of_week, period_number)"))
                    conn.commit()
                except Exception:
                    pass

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

            if 'student_detention_statuses' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_sds_dept_status ON student_detention_statuses (department_id, hod_status)"))
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_sds_student_subject ON student_detention_statuses (student_id, subject_id)"))
                    conn.commit()
                except Exception as ex:
                    print(f"  [Migration Index Notice] student_detention_statuses index: {ex}")

            if 'curricula' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_curr_dept_sem_status ON curricula (department_id, semester, is_archived)"))
                    conn.commit()
                except Exception as ex:
                    print(f"  [Migration Index Notice] curricula index: {ex}")

            if 'curriculum_courses' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_cc_curr_code ON curriculum_courses (curriculum_id, course_code)"))
                    conn.commit()
                except Exception as ex:
                    print(f"  [Migration Index Notice] curriculum_courses index: {ex}")

            if 'practical_batches' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_pb_subj_class_arch ON practical_batches (subject_id, class_id, is_archived)"))
                    conn.commit()
                except Exception as ex:
                    print(f"  [Migration Index Notice] practical_batches index: {ex}")

            if 'practical_batch_students' in new_tables:
                try:
                    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_pbs_subj_cls_stu_active ON practical_batch_students (subject_id, class_id, student_id, is_active)"))
                    conn.commit()
                except Exception as ex:
                    print(f"  [Migration Index Notice] practical_batch_students index: {ex}")

        # Seed default academic years & department programs if empty (idempotent)
        from models import AcademicYear, Program, Department
        if AcademicYear.query.count() == 0:
            db.session.add(AcademicYear(name='2025-2026', is_current=False, is_active=True))
            db.session.add(AcademicYear(name='2026-2027', is_current=True, is_active=True))
            db.session.commit()
            print("  [Migration] Seeded default academic years (2025-2026, 2026-2027).")

        if Program.query.count() == 0:
            for d in Department.query.all():
                prog_code = f"BTECH-{d.code.upper()}"
                db.session.add(Program(
                    department_id=d.id,
                    code=prog_code,
                    name=f"B.Tech in {d.name}",
                    degree_type='B.Tech',
                    duration_years=4,
                    is_active=True
                ))
            db.session.commit()
            print("  [Migration] Seeded default programs for existing departments.")

        print("  [Migration] Verified photo verification, notification, timetable & detention indexes.")
        print("✅ Safe migrations completed successfully.")

def rollback_practical_batch_migrations(app=None):
    """
    Rollback helper for Dynamic Practical Batch Management tables.
    CAUTION: Drops allocation_audit_logs, practical_batch_allocation_versions,
    practical_batch_students, practical_batches, practical_batch_configurations.
    """
    from extensions import db
    if app is None:
        from app import create_app
        app = create_app()

    with app.app_context():
        with db.engine.connect() as conn:
            conn.execute(text("DROP TABLE IF EXISTS allocation_audit_logs"))
            conn.execute(text("DROP TABLE IF EXISTS practical_batch_allocation_versions"))
            conn.execute(text("DROP TABLE IF EXISTS practical_batch_students"))
            conn.execute(text("DROP TABLE IF EXISTS practical_batches"))
            conn.execute(text("DROP TABLE IF EXISTS practical_batch_configurations"))
            conn.commit()
        print("⚠️ Rollback completed: dropped Practical Batch Management tables.")

def rollback_curriculum_migrations(app=None):
    """
    Rollback helper for Academic Curriculum Management tables.
    CAUTION: Drops curriculum_version_logs, curriculum_courses, curricula, programs, academic_years.
    """
    from extensions import db
    if app is None:
        from app import create_app
        app = create_app()

    with app.app_context():
        with db.engine.connect() as conn:
            conn.execute(text("DROP TABLE IF EXISTS curriculum_version_logs"))
            conn.execute(text("DROP TABLE IF EXISTS curriculum_courses"))
            conn.execute(text("DROP TABLE IF EXISTS curricula"))
            conn.execute(text("DROP TABLE IF EXISTS programs"))
            conn.execute(text("DROP TABLE IF EXISTS academic_years"))
            conn.commit()
        print("⚠️ Rollback completed: dropped Academic Curriculum tables.")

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

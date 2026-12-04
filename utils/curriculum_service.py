"""
Academic Curriculum Management Service Layer.
Handles validation, version snapshots, attendance/subject synchronization,
course archival protection, and CSV/Excel import & export.
"""

import io
import json
from datetime import datetime
import pandas as pd
from sqlalchemy import func
from extensions import db
from models import (
    AcademicYear, Program, ProgramSemester, CourseOffering, Curriculum, CurriculumCourse, CurriculumVersionLog,
    Department, Class, Subject, AttendanceRecord, TimetableEntry, SubjectTeacherAssignment
)

VALID_CATEGORIES = (
    'Core', 'Professional Elective', 'Open Elective',
    'Laboratory', 'Project', 'Audit', 'Humanities'
)
VALID_SUBJECT_TYPES = ('Theory', 'Practical', 'Theory + Practical', 'Elective')

TEMPLATE_COLUMNS = [
    'course_code', 'course_name', 'course_category', 'subject_type',
    'l_hours', 't_hours', 'p_hours', 'credits',
    'tae_marks', 'cae_marks', 'ese_marks', 'int_marks', 'ext_marks'
]


def _to_int(val, field_name, errors, default=0, min_val=0):
    if val is None or str(val).strip() == '':
        return default
    try:
        num = int(float(str(val).strip()))
        if num < min_val:
            errors.append(f"{field_name} must be >= {min_val}.")
        return num
    except (ValueError, TypeError):
        errors.append(f"{field_name} must be a valid integer.")
        return default


def _to_float(val, field_name, errors, default=None, min_val=0.0):
    if val is None or str(val).strip() == '':
        if default is None:
            errors.append(f"{field_name} is required and must be configured.")
            return 0.0
        return default
    try:
        num = float(str(val).strip())
        if num < min_val:
            errors.append(f"{field_name} must be >= {min_val}.")
        return round(num, 2)
    except (ValueError, TypeError):
        errors.append(f"{field_name} must be a valid number.")
        return 0.0


def validate_course_payload(data, curriculum_id, exclude_course_id=None, seen_codes=None):
    """
    Validates a curriculum course payload.
    Returns (cleaned_dict, list_of_errors).
    """
    errors = []

    course_code = str(data.get('course_code') or '').strip().upper()
    course_name = str(data.get('course_name') or '').strip()
    course_category = str(data.get('course_category') or 'Core').strip()
    subject_type = str(data.get('subject_type') or 'Theory').strip()

    if not course_code:
        errors.append("Course Code is required.")
    if not course_name:
        errors.append("Course Name is required.")

    if course_category not in VALID_CATEGORIES:
        # Normalize common case variations
        matched_cat = next((c for c in VALID_CATEGORIES if c.lower() == course_category.lower()), None)
        course_category = matched_cat or (course_category if course_category else 'Core')

    matched_type = next((t for t in VALID_SUBJECT_TYPES if t.lower() == subject_type.lower()), None)
    if not matched_type:
        errors.append(f"Subject Type must be one of: {', '.join(VALID_SUBJECT_TYPES)}.")
        matched_type = 'Theory'

    l_hours = _to_int(data.get('l_hours'), 'L (Lecture hours)', errors, default=0, min_val=0)
    t_hours = _to_int(data.get('t_hours'), 'T (Tutorial hours)', errors, default=0, min_val=0)
    p_hours = _to_int(data.get('p_hours'), 'P (Practical hours)', errors, default=0, min_val=0)
    computed_weekly = l_hours + t_hours + p_hours

    supplied_weekly = data.get('total_weekly_hours')
    if supplied_weekly is not None and str(supplied_weekly).strip() != '':
        sw = _to_int(supplied_weekly, 'Total Weekly Hours', errors, default=computed_weekly, min_val=0)
        if sw != computed_weekly:
            errors.append(f"Total Weekly Hours ({sw}) must equal L+T+P ({computed_weekly}).")

    credits = _to_float(data.get('credits'), 'Credits', errors, default=None, min_val=0.0)
    if not errors and course_category != 'Audit' and credits <= 0:
        errors.append("Credits must be greater than 0 for non-Audit courses.")

    tae_marks = _to_int(data.get('tae_marks'), 'TAE Marks', errors, default=0, min_val=0)
    cae_marks = _to_int(data.get('cae_marks'), 'CAE Marks', errors, default=0, min_val=0)
    ese_marks = _to_int(data.get('ese_marks'), 'ESE Marks', errors, default=0, min_val=0)
    int_marks = _to_int(data.get('int_marks'), 'INT Marks', errors, default=0, min_val=0)
    ext_marks = _to_int(data.get('ext_marks'), 'EXT Marks', errors, default=0, min_val=0)

    computed_total_marks = tae_marks + cae_marks + ese_marks + int_marks + ext_marks
    supplied_total = data.get('total_marks')
    if supplied_total is not None and str(supplied_total).strip() != '':
        st = _to_int(supplied_total, 'Total Marks', errors, default=computed_total_marks, min_val=0)
        if st != computed_total_marks:
            errors.append(f"Total Marks ({st}) must equal TAE+CAE+ESE+INT+EXT ({computed_total_marks}).")

    # Optional custom assessment components JSON
    assessment_config_json = None
    custom_comp = data.get('assessment_components')
    if isinstance(custom_comp, dict) and custom_comp:
        assessment_config_json = json.dumps(custom_comp)

    # Duplicate course_code check within curriculum
    if course_code and curriculum_id:
        dup_q = CurriculumCourse.query.filter(
            CurriculumCourse.curriculum_id == curriculum_id,
            CurriculumCourse.is_archived == False,
            func.lower(CurriculumCourse.course_code) == course_code.lower()
        )
        if exclude_course_id:
            dup_q = dup_q.filter(CurriculumCourse.id != exclude_course_id)
        if dup_q.first():
            errors.append(f"Duplicate Course Code '{course_code}' already exists in this curriculum.")

    if seen_codes is not None and course_code:
        if course_code.lower() in seen_codes:
            errors.append(f"Duplicate Course Code '{course_code}' appears multiple times in import.")
        else:
            seen_codes.add(course_code.lower())

    cleaned = {
        'course_code': course_code,
        'course_name': course_name,
        'course_category': course_category,
        'subject_type': matched_type,
        'l_hours': l_hours,
        't_hours': t_hours,
        'p_hours': p_hours,
        'total_weekly_hours': computed_weekly,
        'credits': credits,
        'tae_marks': tae_marks,
        'cae_marks': cae_marks,
        'ese_marks': ese_marks,
        'int_marks': int_marks,
        'ext_marks': ext_marks,
        'total_marks': computed_total_marks,
        'assessment_config_json': assessment_config_json
    }
    return cleaned, errors


def build_curriculum_snapshot(curriculum):
    """Builds a serializable JSON snapshot of the curriculum and its active courses."""
    courses_data = []
    for c in curriculum.active_courses:
        courses_data.append({
            'id': c.id,
            'course_code': c.course_code,
            'course_name': c.course_name,
            'course_category': c.course_category,
            'subject_type': c.subject_type,
            'l_hours': c.l_hours,
            't_hours': c.t_hours,
            'p_hours': c.p_hours,
            'total_weekly_hours': c.total_weekly_hours,
            'credits': c.credits,
            'tae_marks': c.tae_marks,
            'cae_marks': c.cae_marks,
            'ese_marks': c.ese_marks,
            'int_marks': c.int_marks,
            'ext_marks': c.ext_marks,
            'total_marks': c.total_marks
        })
    return json.dumps({
        'title': curriculum.title,
        'department_id': curriculum.department_id,
        'program_id': curriculum.program_id,
        'academic_year': curriculum.academic_year_label,
        'year_level': curriculum.year_level,
        'semester': curriculum.semester,
        'section': curriculum.section,
        'version': curriculum.version,
        'status': curriculum.status,
        'courses': courses_data
    })


def record_curriculum_version(curriculum, summary, user_id=None, increment=True):
    """Increments curriculum version (if requested) and saves an immutable version snapshot."""
    if increment:
        curriculum.version = (curriculum.version or 0) + 1
    log = CurriculumVersionLog(
        curriculum_id=curriculum.id,
        version_number=curriculum.version or 1,
        change_summary=summary[:300],
        snapshot_json=build_curriculum_snapshot(curriculum),
        changed_by_id=user_id
    )
    db.session.add(log)
    return log


def sync_curriculum_to_classes(curriculum, class_ids=None):
    """
    Synchronizes active CurriculumCourses into operational Subject records
    for matching active Classes without duplicating existing subjects or
    overwriting historical attendance.
    Returns (created_count, updated_count, target_class_names).
    """
    cls_q = Class.query.filter_by(department_id=curriculum.department_id, is_active=True)
    if class_ids:
        cls_q = cls_q.filter(Class.id.in_(class_ids))
    else:
        if curriculum.year_level:
            cls_q = cls_q.filter_by(year=curriculum.year_level)
        if curriculum.section and curriculum.section.lower() != 'all':
            cls_q = cls_q.filter(func.lower(Class.section) == curriculum.section.lower())

    target_classes = cls_q.order_by(Class.year.asc(), Class.section.asc()).all()
    if not target_classes:
        return 0, 0, []

    created_count = 0
    updated_count = 0
    target_names = [c.full_name for c in target_classes]

    for cls in target_classes:
        for cc in curriculum.active_courses:
            existing_subj = Subject.query.filter(
                Subject.class_id == cls.id,
                func.lower(Subject.code) == cc.course_code.lower()
            ).first()
            if not existing_subj:
                existing_subj = Subject.query.filter(
                    Subject.class_id == cls.id,
                    func.lower(Subject.name) == cc.course_name.lower()
                ).first()

            if existing_subj:
                existing_subj.name = cc.course_name
                existing_subj.code = cc.course_code
                existing_subj.credits = int(round(cc.credits or 0))
                existing_subj.subject_type = cc.subject_type
                if not cc.linked_subject_id:
                    cc.linked_subject_id = existing_subj.id
                updated_count += 1
                target_subj = existing_subj
            else:
                new_subj = Subject(
                    name=cc.course_name,
                    code=cc.course_code,
                    class_id=cls.id,
                    credits=int(round(cc.credits or 0)),
                    subject_type=cc.subject_type
                )
                db.session.add(new_subj)
                db.session.flush()
                if not cc.linked_subject_id:
                    cc.linked_subject_id = new_subj.id
                created_count += 1
                target_subj = new_subj

            # Also ensure CourseOffering exists for (cc, academic_year, class, semester) without duplicating cc
            ay_id = cls.academic_year_id or curriculum.academic_year_id
            if ay_id:
                ps = ProgramSemester.query.filter_by(
                    program_id=curriculum.program_id or cls.program_id,
                    academic_year_id=ay_id,
                    semester_number=curriculum.semester
                ).first()
                existing_off = CourseOffering.query.filter_by(
                    curriculum_course_id=cc.id,
                    academic_year_id=ay_id,
                    class_id=cls.id,
                    semester_number=curriculum.semester
                ).first()
                if not existing_off:
                    db.session.add(CourseOffering(
                        curriculum_course_id=cc.id,
                        academic_year_id=ay_id,
                        program_semester_id=ps.id if ps else None,
                        class_id=cls.id,
                        subject_id=target_subj.id,
                        semester_number=curriculum.semester,
                        is_active=True
                    ))

    return created_count, updated_count, target_names


def generate_curriculum_template(fmt='csv'):
    """Generates a downloadable CSV or Excel template for curriculum import."""
    sample_rows = [
        {
            'course_code': 'CS501',
            'course_name': 'Machine Learning',
            'course_category': 'Core',
            'subject_type': 'Theory',
            'l_hours': 3,
            't_hours': 1,
            'p_hours': 0,
            'credits': 4,
            'tae_marks': 20,
            'cae_marks': 20,
            'ese_marks': 60,
            'int_marks': 0,
            'ext_marks': 0
        },
        {
            'course_code': 'CS501L',
            'course_name': 'Machine Learning Lab',
            'course_category': 'Laboratory',
            'subject_type': 'Practical',
            'l_hours': 0,
            't_hours': 0,
            'p_hours': 2,
            'credits': 1,
            'tae_marks': 0,
            'cae_marks': 0,
            'ese_marks': 0,
            'int_marks': 25,
            'ext_marks': 25
        }
    ]
    df = pd.DataFrame(sample_rows, columns=TEMPLATE_COLUMNS)
    if fmt == 'xlsx':
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine='openpyxl') as writer:
            df.to_excel(writer, index=False, sheet_name='Curriculum_Template')
        buf.seek(0)
        return buf, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'curriculum_template.xlsx'
    buf = io.BytesIO()
    buf.write(df.to_csv(index=False).encode('utf-8'))
    buf.seek(0)
    return buf, 'text/csv', 'curriculum_template.csv'


def parse_and_validate_import(file_storage, curriculum_id, column_mapping=None):
    """
    Reads an uploaded CSV or Excel file, applies optional column mapping,
    validates every row, and returns (valid_rows, errors, detected_columns).
    Never silently discards invalid rows.
    """
    filename = (file_storage.filename or '').lower()
    raw_bytes = file_storage.read()
    buf = io.BytesIO(raw_bytes)

    if filename.endswith('.xlsx') or filename.endswith('.xls'):
        df = pd.read_excel(buf)
    else:
        df = pd.read_csv(buf)

    df = df.fillna('')
    detected_columns = [str(c).strip() for c in df.columns]

    # Normalize column mapping
    mapping = {}
    if column_mapping and isinstance(column_mapping, dict):
        for target_field, source_col in column_mapping.items():
            if source_col and source_col in detected_columns:
                mapping[target_field] = source_col

    valid_rows = []
    errors = []
    seen_codes = set()

    for idx, row in df.iterrows():
        row_num = idx + 2  # Account for header row
        row_dict = {}
        for col in TEMPLATE_COLUMNS:
            src = mapping.get(col, col)
            if src in row:
                row_dict[col] = row[src]
            else:
                # Case-insensitive fallback match
                matched_col = next((c for c in detected_columns if c.lower().replace(' ', '_') == col), None)
                row_dict[col] = row[matched_col] if matched_col else ''

        cleaned, row_errors = validate_course_payload(row_dict, curriculum_id, seen_codes=seen_codes)
        if row_errors:
            errors.append({
                'row': row_num,
                'course_code': cleaned.get('course_code') or str(row_dict.get('course_code', '')),
                'course_name': cleaned.get('course_name') or str(row_dict.get('course_name', '')),
                'errors': row_errors
            })
        else:
            valid_rows.append(cleaned)

    return valid_rows, errors, detected_columns


def export_curriculum_data(curriculum, fmt='csv'):
    """Exports active courses of a curriculum to CSV or formatted Excel."""
    rows = []
    for c in curriculum.active_courses:
        rows.append({
            'course_code': c.course_code,
            'course_name': c.course_name,
            'course_category': c.course_category,
            'subject_type': c.subject_type,
            'l_hours': c.l_hours,
            't_hours': c.t_hours,
            'p_hours': c.p_hours,
            'total_weekly_hours': c.total_weekly_hours,
            'credits': c.credits,
            'tae_marks': c.tae_marks,
            'cae_marks': c.cae_marks,
            'ese_marks': c.ese_marks,
            'int_marks': c.int_marks,
            'ext_marks': c.ext_marks,
            'total_marks': c.total_marks
        })
    cols = [
        'course_code', 'course_name', 'course_category', 'subject_type',
        'l_hours', 't_hours', 'p_hours', 'total_weekly_hours', 'credits',
        'tae_marks', 'cae_marks', 'ese_marks', 'int_marks', 'ext_marks', 'total_marks'
    ]
    df = pd.DataFrame(rows, columns=cols)
    safe_title = f"curriculum_sem{curriculum.semester}_v{curriculum.version}"
    if fmt == 'xlsx':
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine='openpyxl') as writer:
            df.to_excel(writer, index=False, sheet_name=f"Sem_{curriculum.semester}")
        buf.seek(0)
        return buf, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', f"{safe_title}.xlsx"
    buf = io.BytesIO()
    buf.write(df.to_csv(index=False).encode('utf-8'))
    buf.seek(0)
    return buf, 'text/csv', f"{safe_title}.csv"

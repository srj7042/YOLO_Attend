"""
Dynamic Practical Batch Management Service Layer.
Provides deterministic student allocation (floor(N/B) + remainder),
preview-before-confirm, enrollment drift detection, incremental reconciliation,
explicit rebalancing, manual student transfers, and audit logging.
"""

import json
from datetime import datetime
from sqlalchemy import func
from extensions import db
from models import (
    Subject, Class, Student, User, CurriculumCourse, CourseOffering,
    PracticalBatchConfig, PracticalBatch, PracticalBatchStudent,
    PracticalBatchAllocationVersion, AllocationAuditLog
)

MAX_BATCHES_LIMIT = 20


def is_subject_practical_eligible(subject):
    """
    Theory-only subjects must NOT have practical batches unless they have a
    Practical / Theory + Practical type or linked curriculum course with p_hours > 0.
    """
    if not subject:
        return False
    stype = (subject.subject_type or 'Theory').strip().lower()
    if stype in ('practical', 'theory + practical'):
        return True
    cc = CurriculumCourse.query.filter_by(linked_subject_id=subject.id, is_archived=False).first()
    if cc and (cc.p_hours or 0) > 0:
        return True
    return False


def get_eligible_students_for_division(class_id):
    """
    Fetches actual enrolled students for the division in deterministic order
    (roll_number, name, id) so allocations are reproducible.
    """
    students = Student.query.filter_by(class_id=class_id).all()
    students.sort(key=lambda s: (
        (s.roll_number or '').zfill(10),
        (s.name or '').lower(),
        s.id
    ))
    return students


def compute_balanced_distribution(students, batch_count, naming_prefix='B'):
    """
    Deterministic balancing algorithm:
    N = len(students), B = batch_count
    baseSize = floor(N / B), remainder = N % B
    First `remainder` batches receive baseSize + 1 students; rest receive baseSize.
    """
    n = len(students)
    b = int(batch_count)
    base_size = n // b
    remainder = n % b

    batches = []
    idx = 0
    for i in range(1, b + 1):
        size = base_size + (1 if i <= remainder else 0)
        chunk = students[idx:idx + size]
        idx += size
        batches.append({
            'batch_index': i,
            'batch_label': f"{naming_prefix}{i}",
            'expected_size': size,
            'students': chunk
        })
    return batches


def preview_batch_allocation(subject_id, class_id, batch_count, naming_prefix='B', allow_empty_batches=False):
    """
    Generates a non-persisted preview of the practical batch allocation.
    Returns a dict with eligibility, warnings, expected sizes, and batch rosters.
    """
    subject = Subject.query.get(subject_id)
    cls = Class.query.get(class_id)
    if not subject or not cls:
        return {'ok': False, 'error': 'Invalid subject or class division.'}

    if subject.class_id != cls.id:
        return {'ok': False, 'error': 'Subject does not belong to the selected class division.'}

    if not is_subject_practical_eligible(subject):
        return {'ok': False, 'error': 'Theory-only subjects cannot have practical batches.'}

    try:
        b = int(batch_count)
    except (TypeError, ValueError):
        return {'ok': False, 'error': 'Batch count must be a valid positive integer.'}

    if b < 1 or b > MAX_BATCHES_LIMIT:
        return {'ok': False, 'error': f'Batch count must be between 1 and {MAX_BATCHES_LIMIT}.'}

    prefix = (naming_prefix or 'B').strip() or 'B'
    eligible = get_eligible_students_for_division(cls.id)
    n = len(eligible)

    warnings = []
    if n == 0:
        warnings.append('No enrolled students found in this division.')
        if not allow_empty_batches:
            return {
                'ok': False,
                'error': 'Cannot generate practical batches: 0 eligible students enrolled in this division.',
                'total_eligible_students': 0,
                'batch_count': b,
                'warnings': warnings
            }

    if b > n and n > 0:
        warnings.append(
            f'Configured batch count ({b}) exceeds enrolled students ({n}). '
            f'{b - n} batch(es) would be empty.'
        )
        if not allow_empty_batches:
            return {
                'ok': False,
                'error': f'Batch count ({b}) exceeds available students ({n}). Reduce batch count or explicitly enable empty batches.',
                'total_eligible_students': n,
                'batch_count': b,
                'warnings': warnings,
                'requires_empty_confirmation': True
            }

    distributed = compute_balanced_distribution(eligible, b, naming_prefix=prefix)
    seen_ids = set()
    duplicate_detected = False
    batches_payload = []
    for grp in distributed:
        stu_list = []
        for s in grp['students']:
            if s.id in seen_ids:
                duplicate_detected = True
            seen_ids.add(s.id)
            stu_list.append({
                'id': s.id,
                'name': s.name,
                'roll_number': s.roll_number or '-',
                'student_id': s.student_id or s.registration_number or f'STU{s.id}'
            })
        batches_payload.append({
            'batch_index': grp['batch_index'],
            'batch_label': grp['batch_label'],
            'expected_size': grp['expected_size'],
            'students': stu_list
        })

    unassigned = [
        {'id': s.id, 'name': s.name, 'roll_number': s.roll_number or '-'}
        for s in eligible if s.id not in seen_ids
    ]

    return {
        'ok': True,
        'subject_id': subject.id,
        'subject_name': subject.name,
        'class_id': cls.id,
        'class_name': cls.full_name,
        'total_eligible_students': n,
        'batch_count': b,
        'naming_prefix': prefix,
        'expected_sizes': [g['expected_size'] for g in distributed],
        'batches': batches_payload,
        'unassigned_students': unassigned,
        'duplicate_validation_ok': not duplicate_detected,
        'warnings': warnings
    }


def _snapshot_config(config):
    data = []
    for b in config.active_batches:
        data.append({
            'batch_id': b.id,
            'batch_label': b.batch_label,
            'faculty_id': b.faculty_id,
            'student_ids': [s.id for s in b.active_students]
        })
    return json.dumps({
        'config_id': config.id,
        'subject_id': config.subject_id,
        'class_id': config.class_id,
        'batch_count': config.batch_count,
        'version': config.active_version,
        'batches': data
    })


def confirm_batch_allocation(subject_id, class_id, batch_count, naming_prefix='B',
                             allow_empty_batches=False, allow_ct_reassign=False, actor_id=None):
    """
    Transactionally creates or rebalances practical batch configuration, batches,
    student assignments, version snapshot, and audit log.
    Preserves historical attendance records linked to prior batches.
    """
    preview = preview_batch_allocation(
        subject_id, class_id, batch_count,
        naming_prefix=naming_prefix, allow_empty_batches=allow_empty_batches
    )
    if not preview.get('ok'):
        return False, preview.get('error', 'Validation failed.'), None

    subject = Subject.query.get(subject_id)
    cls = Class.query.get(class_id)
    dept_id = cls.department_id
    cc = CurriculumCourse.query.filter_by(linked_subject_id=subject.id, is_archived=False).first()
    offering = CourseOffering.query.filter_by(subject_id=subject.id, class_id=cls.id, is_active=True).first()
    sem = offering.semester_number if offering else (cls.semester_number or (cc.curriculum.semester if (cc and cc.curriculum) else ((cls.year or 1) * 2 - 1)))
    ay_label = cc.curriculum.academic_year_label if (cc and cc.curriculum) else (cls.academic_year_ref.name if cls.academic_year_ref else '2026-2027')
    ay_id = offering.academic_year_id if offering else (cls.academic_year_id or (cc.curriculum.academic_year_id if (cc and cc.curriculum) else None))
    ps_id = offering.program_semester_id if offering else cls.program_semester_id
    prog_id = cls.program_id or (cc.curriculum.program_id if (cc and cc.curriculum) else None)

    try:
        config = PracticalBatchConfig.query.filter_by(subject_id=subject.id, class_id=cls.id).first()
        is_rebalance = config is not None
        if not config:
            config = PracticalBatchConfig(
                department_id=dept_id,
                program_id=prog_id,
                academic_year_label=ay_label,
                academic_year_id=ay_id,
                program_semester_id=ps_id,
                course_offering_id=offering.id if offering else None,
                semester=sem,
                class_id=cls.id,
                subject_id=subject.id,
                curriculum_course_id=cc.id if cc else None,
                batch_count=preview['batch_count'],
                naming_prefix=preview['naming_prefix'],
                allow_empty_batches=allow_empty_batches,
                allow_class_teacher_reassign=allow_ct_reassign,
                active_version=1,
                created_by_id=actor_id
            )
            db.session.add(config)
            db.session.flush()
        else:
            config.batch_count = preview['batch_count']
            config.naming_prefix = preview['naming_prefix']
            config.allow_empty_batches = allow_empty_batches
            config.allow_class_teacher_reassign = allow_ct_reassign
            config.active_version = (config.active_version or 1) + 1
            config.is_archived = False

            # Archive prior batches & deactivate prior student links (never delete historical attendance!)
            for old_b in config.batches:
                if not old_b.is_archived:
                    old_b.is_archived = True
                    old_b.allocation_status = 'Archived'
            PracticalBatchStudent.query.filter_by(
                config_id=config.id, is_active=True
            ).update({'is_active': False}, synchronize_session=False)

        # Create new batch rows and student assignments
        for grp in preview['batches']:
            batch = PracticalBatch(
                config_id=config.id,
                subject_id=subject.id,
                class_id=cls.id,
                batch_label=grp['batch_label'],
                batch_index=grp['batch_index'],
                student_count=len(grp['students']),
                allocation_status='Allocated',
                is_archived=False
            )
            db.session.add(batch)
            db.session.flush()

            for stu in grp['students']:
                db.session.add(PracticalBatchStudent(
                    batch_id=batch.id,
                    config_id=config.id,
                    subject_id=subject.id,
                    class_id=cls.id,
                    student_id=stu['id'],
                    allocation_version=config.active_version,
                    is_active=True,
                    assigned_by_id=actor_id
                ))

        db.session.flush()
        action_name = 'REBALANCE' if is_rebalance else 'GENERATE'
        summary = f"{'Rebalanced' if is_rebalance else 'Generated'} {preview['batch_count']} batches for {preview['total_eligible_students']} students ({', '.join(map(str, preview['expected_sizes']))})."
        db.session.add(PracticalBatchAllocationVersion(
            config_id=config.id,
            version_number=config.active_version,
            total_students=preview['total_eligible_students'],
            batch_count=preview['batch_count'],
            summary=summary,
            snapshot_json=_snapshot_config(config),
            created_by_id=actor_id
        ))
        db.session.add(AllocationAuditLog(
            config_id=config.id,
            action=action_name,
            details=summary,
            actor_id=actor_id
        ))
        db.session.commit()
        return True, summary, config
    except Exception as e:
        db.session.rollback()
        return False, f"Batch allocation failed: {str(e)}", None


def detect_enrollment_drift(config):
    """
    Detects students who joined or left the division since batches were generated.
    Never auto-reshuffles existing students.
    """
    if not config:
        return {'has_drift': False, 'newly_enrolled': [], 'departed': []}

    eligible = get_eligible_students_for_division(config.class_id)
    eligible_ids = {s.id for s in eligible}
    active_links = PracticalBatchStudent.query.filter_by(config_id=config.id, is_active=True).all()
    assigned_ids = {l.student_id for l in active_links}

    newly_enrolled = [s for s in eligible if s.id not in assigned_ids]
    departed = [l for l in active_links if l.student_id not in eligible_ids]

    return {
        'has_drift': bool(newly_enrolled or departed),
        'newly_enrolled': newly_enrolled,
        'departed': departed
    }


def reconcile_enrollment_changes(config, actor_id=None):
    """
    Incremental reconciliation:
    - Deactivates links for departed students (preserving historical attendance).
    - Assigns newly enrolled students to the smallest active batches without
      reshuffling existing students.
    """
    if not config:
        return False, "No batch configuration found."

    drift = detect_enrollment_drift(config)
    if not drift['has_drift']:
        return True, "No enrollment changes detected; all batches are up to date."

    active_batches = config.active_batches
    if not active_batches:
        return False, "No active batches available to reconcile into."

    try:
        removed_count = 0
        for link in drift['departed']:
            link.is_active = False
            removed_count += 1

        added_count = 0
        for stu in drift['newly_enrolled']:
            # Pick batch with smallest current active student count
            active_batches.sort(key=lambda b: (len(b.active_students), b.batch_index))
            target = active_batches[0]
            db.session.add(PracticalBatchStudent(
                batch_id=target.id,
                config_id=config.id,
                subject_id=config.subject_id,
                class_id=config.class_id,
                student_id=stu.id,
                allocation_version=config.active_version,
                is_active=True,
                assigned_by_id=actor_id
            ))
            db.session.flush()
            added_count += 1

        # Refresh cached counts
        for b in active_batches:
            b.student_count = PracticalBatchStudent.query.filter_by(batch_id=b.id, is_active=True).count()

        config.active_version = (config.active_version or 1) + 1
        summary = f"Reconciled enrollment drift: +{added_count} newly enrolled, -{removed_count} departed (existing allocations preserved)."
        db.session.add(PracticalBatchAllocationVersion(
            config_id=config.id,
            version_number=config.active_version,
            total_students=sum(b.student_count for b in active_batches),
            batch_count=len(active_batches),
            summary=summary,
            snapshot_json=_snapshot_config(config),
            created_by_id=actor_id
        ))
        db.session.add(AllocationAuditLog(
            config_id=config.id,
            action='RECONCILE',
            details=summary,
            actor_id=actor_id
        ))
        db.session.commit()
        return True, summary
    except Exception as e:
        db.session.rollback()
        return False, f"Reconciliation failed: {str(e)}"


def transfer_student_between_batches(config, student_id, target_batch_id, actor_id=None):
    """
    Manually transfers a student to a target batch within the same practical subject & class.
    Enforces single active assignment per student and preserves historical attendance.
    """
    target_batch = PracticalBatch.query.get(target_batch_id)
    if not target_batch or target_batch.config_id != config.id or target_batch.is_archived:
        return False, "Invalid or archived target batch."

    stu = Student.query.get(student_id)
    if not stu or stu.class_id != config.class_id:
        return False, "Student does not belong to this division."

    try:
        current_links = PracticalBatchStudent.query.filter_by(
            subject_id=config.subject_id,
            class_id=config.class_id,
            student_id=student_id,
            is_active=True
        ).all()

        old_label = 'Unassigned'
        affected_batches = {target_batch}
        for l in current_links:
            if l.batch_id == target_batch.id:
                return False, f"{stu.name} is already assigned to {target_batch.batch_label}."
            if l.batch:
                old_label = l.batch.batch_label
                affected_batches.add(l.batch)
            l.is_active = False

        db.session.add(PracticalBatchStudent(
            batch_id=target_batch.id,
            config_id=config.id,
            subject_id=config.subject_id,
            class_id=config.class_id,
            student_id=stu.id,
            allocation_version=config.active_version,
            is_active=True,
            assigned_by_id=actor_id
        ))
        db.session.flush()

        for b in affected_batches:
            b.student_count = PracticalBatchStudent.query.filter_by(batch_id=b.id, is_active=True).count()

        details = f"Transferred {stu.name} ({stu.roll_number or stu.student_id}) from {old_label} to {target_batch.batch_label}."
        db.session.add(AllocationAuditLog(
            config_id=config.id,
            action='TRANSFER',
            details=details,
            actor_id=actor_id
        ))
        db.session.commit()
        return True, details
    except Exception as e:
        db.session.rollback()
        return False, f"Transfer failed: {str(e)}"

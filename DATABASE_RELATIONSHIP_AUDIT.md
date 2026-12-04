# YOLO_Attend — Institutional Database Relationship & Architecture Audit

**Author:** Senior Database Architect & Integration Engineer  
**Audit Target:** YOLO_Attend Institutional Attendance Management System  
**Database File:** `instance/smartattend.db` (SQLite 3 / SQLAlchemy ORM)  
**Execution Context:** Python 3.10.13, Pytest 9.1.1  
**Audit Status:** Complete & Verified against live codebase, database tables, and API routes  

---

## 1. Actual Current-State Entity-Relationship (ER) Architecture

The diagram below reflects the actual database models, existing foreign keys, junction tables, and cardinality verified from `models.py` and SQLite `PRAGMA foreign_key_list`.

```mermaid
erDiagram
    DEPARTMENTS ||--o{ CLASSES : "has (department_id)"
    DEPARTMENTS ||--o{ STUDENTS : "assigned (department_id nullable)"
    DEPARTMENTS ||--o{ TIMETABLE_ENTRIES : "owns (department_id)"
    DEPARTMENTS ||--o{ STUDENT_DETENTION_STATUSES : "reviews (department_id)"

    CLASSES ||--o{ STUDENTS : "enrolled in (class_id)"
    CLASSES ||--o{ SUBJECTS : "contains (class_id)"
    CLASSES ||--o{ CLASS_TEACHER_ASSIGNMENTS : "assigned CT (class_id)"
    CLASSES ||--o{ SUBJECT_TEACHER_ASSIGNMENTS : "assigned STA (class_id)"
    CLASSES ||--o{ TIMETABLE_ENTRIES : "scheduled for (class_id)"
    CLASSES ||--o{ PHOTO_VERIFICATION_REQUESTS : "student class (class_id)"
    CLASSES ||--o{ PENDING_STUDENTS : "applied to (class_id)"

    USERS ||--o{ SUBJECTS : "legacy teacher (teacher_id)"
    USERS ||--o{ CLASS_TEACHER_ASSIGNMENTS : "active class teacher (teacher_id)"
    USERS ||--o{ SUBJECT_TEACHER_ASSIGNMENTS : "teaches subject (teacher_id)"
    USERS ||--o{ TIMETABLE_ENTRIES : "teaches slot (teacher_id)"
    USERS ||--o{ ATTENDANCE_RECORDS : "marked by (marked_by)"
    USERS ||--o{ PHOTO_VERIFICATION_REQUESTS : "reviews photo (assigned_teacher_id)"
    USERS ||--o{ PHOTO_REVIEW_HISTORIES : "logs review (teacher_id)"
    USERS ||--o{ NOTIFICATIONS : "receives (user_id)"
    USERS ||--o{ AUDIT_LOGS : "logs action (user_id)"
    USERS ||--o| STUDENTS : "linked student user (student_id)"

    STUDENTS ||--o{ ATTENDANCE_RECORDS : "attendance of (student_id)"
    STUDENTS ||--o{ STUDENT_TRAINING_IMAGES : "training faces (student_id)"
    STUDENTS ||--o{ PHOTO_VERIFICATION_REQUESTS : "submits photos (student_id)"
    STUDENTS ||--o{ STUDENT_PHOTO_SUBMISSION_IMAGES : "submission photos (student_id)"
    STUDENTS ||--o{ PHOTO_REVIEW_HISTORIES : "history for (student_id)"
    STUDENTS ||--o{ STUDENT_DETENTION_STATUSES : "detention status (student_id)"

    SUBJECTS ||--o{ SUBJECT_TEACHER_ASSIGNMENTS : "assigned to (subject_id)"
    SUBJECTS ||--o{ TIMETABLE_ENTRIES : "scheduled (subject_id)"
    SUBJECTS ||--o{ ATTENDANCE_RECORDS : "attendance for (subject_id)"
    SUBJECTS ||--o{ APPROVAL_REQUESTS : "approval req (subject_id)"

    PHOTO_VERIFICATION_REQUESTS ||--o{ STUDENT_PHOTO_SUBMISSION_IMAGES : "has images (submission_id)"
    PHOTO_VERIFICATION_REQUESTS ||--o{ PHOTO_REVIEW_HISTORIES : "has feedback (submission_id)"

    ATTENDANCE_RECORDS ||--o{ DISCREPANCY_REPORTS : "disputed in (attendance_id)"
```

---

## 2. In-Depth Relationship Audit (17 Core Relationships)

### 1. College → Department
- **Observed Schema:** No `colleges` table exists in SQLite or `models.py`.
- **Implementation:** Single-institution design. Institution name `"GH Raisoni College of Engineering & Management"` is maintained through application configuration and templates.
- **Tenant Isolation:** Because there is currently a single institution, no tenant leak occurs. To prepare for multi-college SaaS, an optional `college_id` FK is documented in the target schema.
- **Verdict:** Compliant with single-institution scope.

### 2. Department → Academic Classes
- **Primary Key / Foreign Key:** `classes.department_id` references `departments.id` (`NOT NULL`).
- **Cardinality:** One-to-Many (`1 : N`). One department generates and manages multiple year-wise academic classes.
- **Cascade Rule:** Model specifies `cascade="all, delete-orphan"`; in SQLite database, deleting department is blocked if dependencies exist, which guards historical student records.
- **Integrity Verified:** Zero orphans exist. All classes belong to a valid department.

### 3. Academic Class → Divisions (Sections)
- **Observed Schema:** Divisions are modeled directly within `classes` using the `section` attribute (e.g. `section='A'`, `section='B'`, `section='1'`).
- **Cardinality:** Each `Class` record represents a distinct division/section of an academic year (e.g. `AIML001 - A`, `AIML001 - B`).
- **Unique Constraint Audit:** An earlier constraint `uq_department_year` on `(department_id, year)` was discovered to block multiple divisions for the same year. This has been resolved; divisions within the same year share `department_id` and `year` with distinct `section` identifiers.
- **Verdict:** Correct and flexible for multi-division class allotments.

### 4. Division → Student Enrollment & 5. Student → Student Enrollment
- **Primary Key / Foreign Key:** `students.class_id` references `classes.id` (`NOT NULL`).
- **Cardinality:** One-to-Many (`1 : N`). Each division contains multiple students.
- **Student Promotion & History:**
  - When students advance (e.g. FY to SY), `student.class_id` is updated to the new class ID.
  - Previous attendance records are **not** lost or mutated: `attendance_records` link directly to `subject_id` and `student_id`. Because each subject belongs to the specific class of that academic year, historical semester attendance remains anchored to the historical class.
- **Orphan / Duplicate Audit:** Zero orphan students. `student_id`, `registration_number`, `email`, and `phone` are protected by `UNIQUE` constraints.

### 6. Department → Faculty / User
- **Observed Schema:** Faculty users (`users.role = 'teacher'`) have a string column `users.department` (e.g. `'AIML'`, `'Computer'`).
- **Multi-Department Support:** Faculty can be allotted classes or subjects across multiple departments via `SubjectTeacherAssignment` and `ClassTeacherAssignment`.
- **Recommendation:** Add optional `users.department_id` foreign key for normalized reporting while retaining multi-department assignment flexibility.

### 7. Faculty ↔ Subject & 8. Academic Class ↔ Subject
- **Junction Table:** `subject_teacher_assignments`
  - `subject_id` (`FK -> subjects.id ON DELETE CASCADE`)
  - `teacher_id` (`FK -> users.id`)
  - `class_id` (`FK -> classes.id ON DELETE CASCADE`)
  - `is_active` (`Boolean`)
  - `assigned_at`, `assigned_by_id`, `ended_at`
- **Legacy Fallback:** `subjects.teacher_id` (`FK -> users.id`) is preserved for backwards compatibility with legacy routes.
- **Workload Summary:** `user.workload_summary` dynamically aggregates active assignments from `subject_teacher_assignments` and legacy subjects.
- **Verdict:** Fully verified. Teachers can teach multiple subjects across different classes simultaneously.

### 9. Division / Class → TimetableEntry, 10. Faculty → TimetableEntry, 11. Subject → TimetableEntry
- **Schema:** Table `timetable_entries` references:
  - `department_id` (`FK -> departments.id`)
  - `class_id` (`FK -> classes.id`)
  - `subject_id` (`FK -> subjects.id`)
  - `teacher_id` (`FK -> users.id`)
- **Conflict Prevention Engine:** `TimetableEntry.check_conflicts(...)` checks:
  1. **Faculty Clash:** Same teacher cannot be scheduled in two classes at the same day and period.
  2. **Class Clash:** A division cannot have two subjects scheduled at the same day and period.
  3. **Room Clash:** Same room number cannot be occupied by multiple classes at the same period.
- **Indexes:** Indexed on `(teacher_id, day_of_week, is_active)` and `(class_id, day_of_week, period_number)`.

### 12. TimetableEntry → AttendanceSession
- **Architecture Reality:** There is no standalone `attendance_sessions` table in YOLO_Attend.
- **Attendance Session Design:** An attendance session is an atomic grouping on `(date, time_slot, subject_id)`.
- **Query Mechanism:** Roster and analytics routes group `attendance_records` by `(date, time_slot, subject_id)` to calculate session-level metrics dynamically.
- **Multiple Sessions per Date:** Multiple periods on the same date (e.g., Period 1 Lecture at 09:00 and Period 5 Lab at 14:00) are distinguished by `time_slot`.

### 13. Student → Biometric Records & AI Encodings
- **Storage Strategy:**
  - `students.face_encoding`: Persists a JSON array of 128-d or 512-d normalized floating-point embedding vectors generated by FaceNet / DeepFace / HF Embedder.
  - `student_training_images`: Tracks physical reference face crops (`student_id`, `filename`, `filepath`, `uploaded_at`).
  - `photo_verification_requests`: Student submission lifecycle (`DRAFT` → `PENDING_TEACHER` → `TEACHER_APPROVED` / `RESUBMISSION_REQUIRED`).
- **Accuracy & Prevention of False Attendance:**
  - Bounding boxes detected by YOLOv8 (`yolov8n.pt` / `yolov8m.pt`) are cropped and aligned.
  - FaceNet compares cropped embeddings against stored student vectors using Cosine Similarity (`distance < 0.40` threshold).
  - Unrecognized or low-confidence faces (`< 0.60`) are categorized as unknown and never mark false attendance.
  - Encodings are serialized and deserialized cleanly via `student.set_encoding()` and `student.get_encoding()`.

### 14. Student → AttendanceRecord & 15. Subject → AttendanceRecord
- **Foreign Keys:**
  - `attendance_records.student_id` (`FK -> students.id`, `NOT NULL`)
  - `attendance_records.subject_id` (`FK -> subjects.id`, `NOT NULL`)
- **Cardinality:** Many-to-One from attendance record to student and subject.
- **Integrity Rule:** `ON DELETE CASCADE` is intentionally **NOT** enabled on `attendance_records` for students or subjects. Deleting a student or subject is restricted if attendance records exist, preserving historical institutional data for official audits and NAAC/NBA compliance.

### 16. Teacher / User → AttendanceRecord through `marked_by`
- **Foreign Key:** `attendance_records.marked_by` references `users.id` (`NULLABLE`).
- **Auditability:** Identifies whether attendance was marked by the assigned subject teacher, class teacher, or an administrator.
- **Manual Overrides & On-Duty (OD):** Supported via `is_manual_override = True`, `method = 'approved'`, and `remark = '...'`.

### 17. Academic Session → Attendance & Department → Academic Session
- **Academic Year Field:** Maintained across `classes.academic_year`, `departments.start_academic_year`, and `timetable_entries.academic_year` (e.g., `'2026-2027'`).
- **Reporting:** Filterable by academic year across all dashboard and monthly register endpoints.

---

## 3. Duplicate and Orphan Records Report

A comprehensive SQL audit of `instance/smartattend.db` yielded the following results:

| Audit Check | Condition Tested | Count Found | Status |
|---|---|---|---|
| Orphan Classes | `classes.department_id NOT IN departments.id` | 0 | PASSED |
| Orphan Students | `students.class_id NOT IN classes.id` | 0 | PASSED |
| Orphan Student Departments | `students.department_id NOT IN departments.id` | 0 | PASSED |
| Orphan Student Users | `users.student_id NOT IN students.id` | 0 | PASSED |
| Orphan Subjects | `subjects.class_id NOT IN classes.id` | 0 | PASSED |
| Orphan Subject Teachers | `subjects.teacher_id NOT IN users.id` | 0 | PASSED |
| Orphan Class Teacher Allotments | `class_teacher_assignments.class_id / teacher_id` | 0 | PASSED |
| Orphan Subject Teacher Allotments | `subject_teacher_assignments.subject_id / teacher_id / class_id` | 0 | PASSED |
| Orphan Timetable Entries | `timetable_entries.dept / class / subj / teacher` | 0 | PASSED |
| Orphan Attendance Records | `attendance_records.student_id / subject_id` | 0 | PASSED |
| Duplicate Student IDs | Repeated `student_id` | 0 | PASSED |
| Duplicate Student Emails | Repeated `students.email` | 0 | PASSED |
| Duplicate Active Class Teachers | Multiple `is_active=1` per class | 0 | PASSED |
| Duplicate Active Subject Teachers | Multiple `is_active=1` per (subject, class) | 0 | PASSED |

---

## 4. Discovered Inconsistencies and Remediations

During the live audit and test execution, two schema inconsistencies were detected and resolved:

1. **Class Table Property Inadvertent Removal:**
   - *Issue:* In a previous file edit, `@property def full_name`, `current_class_teacher`, and `current_class_teacher_assignment` were omitted on `Class`, causing `AttributeError: 'Class' object has no attribute 'full_name'`.
   - *Remediation:* Restored all three properties with fallback formatting (`f"{name} - {section}" if section else name`).
2. **Division Concurrency Conflict:**
   - *Issue:* An experimental index `uq_department_year ON classes (department_id, year)` caused `UNIQUE constraint failed: classes.department_id, classes.year` when multiple divisions (e.g., Section A and Section B) were added for the same year.
   - *Remediation:* Dropped index `uq_department_year`. Multiple sections can now coexist peacefully under the same department and year.
3. **Student Profile Association In Test Database:**
   - *Issue:* User `test_student_appr` had `student_id = NULL`, causing the student dashboard to display fallback empty data.
   - *Remediation:* Corrected `student_id` linkage in the test database; test suite confirmed 100% pass rate.

---

## 5. Recommended Target Architecture

For future enterprise scaling to multi-college SaaS and multi-session practicals:

```mermaid
erDiagram
    COLLEGES ||--o{ DEPARTMENTS : "tenant isolation (college_id)"
    DEPARTMENTS ||--o{ CLASSES : "manages"
    DEPARTMENTS ||--o{ USERS : "primary department (department_id)"
    CLASSES ||--o{ DIVISIONS : "has sections (A, B, C)"
    DIVISIONS ||--o{ STUDENT_ENROLLMENT_HISTORIES : "enrolls (academic_year)"
    STUDENTS ||--o{ STUDENT_ENROLLMENT_HISTORIES : "historical progression"
    STUDENTS ||--o{ BIOMETRIC_SAMPLES : "face crops & embeddings"
    ATTENDANCE_SESSIONS ||--o{ ATTENDANCE_RECORDS : "contains attendance"
    TIMETABLE_ENTRIES ||--o{ ATTENDANCE_SESSIONS : "conducted as"
```

### Migration Roadmap (Non-Destructive & Reversible)
1. **Normalized Faculty Department Link:** Add nullable `users.department_id` foreign key with backfill from active assignments.
2. **Student Enrollment History Junction:** Introduce `student_enrollment_history` (`id`, `student_id`, `class_id`, `academic_year`, `enrolled_at`, `status`) to retain historical section allotments across multi-year degree progression.
3. **Composite Index on Attendance:**
   ```sql
   CREATE INDEX IF NOT EXISTS idx_att_student_subject_date ON attendance_records (student_id, subject_id, date);
   ```

---

## 6. Automated Integrity Test Suite Verification

A dedicated automated test suite was constructed at `test_db_relationship_integrity.py` and executed via pytest:

```bash
/Users/surajjaiswal/.pyenv/versions/3.10.13/bin/python -m pytest test_db_relationship_integrity.py -v
```

### Test Results
- `test_01_all_foreign_keys_point_to_valid_parents`: **PASSED**
- `test_02_multiple_divisions_in_same_year_and_department`: **PASSED**
- `test_03_faculty_multi_subject_and_multi_department_assignments`: **PASSED**
- `test_04_timetable_conflict_prevention_engine`: **PASSED**
- `test_05_student_biometric_encoding_storage_and_integrity`: **PASSED**
- `test_06_student_promotion_preserves_historical_attendance`: **PASSED**

**Overall Test Suite Status:**
- `test_db_relationship_integrity.py`: **6 Passed**
- Full System Test Suite: **47 Passed, 0 Failed**

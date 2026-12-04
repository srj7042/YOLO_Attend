"""
One-time consolidation of duplicate departments into the canonical
department-centric structure (one department per branch/course).

Strategy:
- Backup the live SQLite database file before touching anything.
- Group departments by normalized name.
- For each group with more than one department, keep the lowest-id record as
  the canonical department and reassign dependent records (classes -> students,
  timetable, assignments, subjects) to the canonical equivalents before deleting
  the duplicate rows.
- Attendance records reference students + subjects (not classes), so they are
  preserved automatically by moving the student to the canonical class.
- Finally delete the duplicate department rows.
Idempotent: exits without changes when no duplicates are found.
"""

import os
import re
import shutil
import sqlite3
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, 'instance', 'smartattend.db')


def _normalize(name):
    return re.sub(r'[^a-z0-9]+', '', (name or '').lower())


def run():
    if not os.path.exists(DB_PATH):
        print('No database found at', DB_PATH)
        return

    backup_path = f"{DB_PATH}.backup-{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    shutil.copy2(DB_PATH, backup_path)
    print(f'[Consolidation] Database backup created at {backup_path}')

    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    con.commit()

    depts = con.execute('SELECT * FROM departments ORDER BY id').fetchall()
    groups = {}
    for d in depts:
        groups.setdefault(_normalize(d['name']), []).append(d)

    consolidated_any = False
    for key, members in sorted(groups.items()):
        if len(members) < 2:
            continue
        canonical = min(members, key=lambda d: d['id'])
        canonical_id = canonical['id']
        for dup in members:
            if dup['id'] == canonical_id:
                continue
            dup_id = dup['id']
            dup_code = dup['code']
            for cls in con.execute(
                'SELECT * FROM classes WHERE department_id=? ORDER BY id', (dup_id,)
            ).fetchall():
                target = con.execute(
                    'SELECT * FROM classes WHERE department_id=? AND year=? ORDER BY id LIMIT 1',
                    (canonical_id, cls['year']),
                ).fetchone()
                if target is None:
                    con.execute(
                        "INSERT INTO classes (name, section, year, department_id, is_active, created_at) VALUES (?,?,?,?,?,datetime('now'))",
                        (f"{canonical['code']}{int(cls['year']):03d}", str(cls['year']), cls['year'], canonical_id, 1),
                    )
                    target = con.execute(
                        'SELECT * FROM classes WHERE department_id=? AND year=? ORDER BY id DESC LIMIT 1',
                        (canonical_id, cls['year']),
                    ).fetchone()
                con.execute('UPDATE students SET class_id=?, department_id=? WHERE class_id=?',
                            (target['id'], canonical_id, cls['id']))
                con.execute('UPDATE timetable_entries SET class_id=?, department_id=? WHERE class_id=?',
                            (target['id'], canonical_id, cls['id']))
                con.execute('UPDATE subjects SET class_id=? WHERE class_id=?',
                            (target['id'], cls['id']))
                con.execute('UPDATE class_teacher_assignments SET class_id=? WHERE class_id=?',
                            (target['id'], cls['id']))
                con.execute('UPDATE subject_teacher_assignments SET class_id=? WHERE class_id=?',
                            (target['id'], cls['id']))
                con.execute('DELETE FROM classes WHERE id=?', (cls['id'],))

            con.execute('UPDATE users SET department=? WHERE department=?',
                        (canonical['code'], dup_code))
            con.execute('UPDATE students SET department_id=? WHERE department_id=?',
                        (canonical_id, dup_id))
            con.execute('DELETE FROM departments WHERE id=?', (dup_id,))
            consolidated_any = True
            print(f'[Consolidation] Merged duplicate department {dup["name"]} ({dup_code}) into "{canonical["name"]}" ({canonical["code"]}).')

    con.commit()

    # FK integrity check
    violations = con.execute('PRAGMA foreign_key_check').fetchall()
    if violations:
        print('[Consolidation] WARNING: foreign key violations remain:', [dict(v) for v in violations])

    con.close()
    if not consolidated_any:
        print('[Consolidation] No duplicate departments found. Nothing to do.')


if __name__ == '__main__':
    run()

# Native API contract v1

Base path `/api/v1`. JSON responses; multipart image requests where indicated. Authentication uses the existing Flask-Login session, not hardcoded bearer credentials. Obtain CSRF via `GET /auth/session`; send `X-CSRFToken` for mutations. Unauthenticated access returns JSON 401; forbidden roles/objects return 403 or scoped 404. Errors must not expose stack traces.

Implemented shared contract (`routes/native_api.py`):
- GET `/auth/session`: `{user: null|{id,name,role,username}, csrf_token}`.
- POST `/auth/login`: `{identifier,password}` -> `{user,csrf_token}`.
- POST `/auth/logout`: clears session -> `{user:null,csrf_token}` (new anonymous token).
- POST `/auth/register`: `{name,username,email,password}` -> HTTP 201 `{status:"pending",message:string}`; creates inactive teacher, never auto-signs in. Name 1–120 characters; username 3–80 ASCII letters/digits/underscore/dot/hyphen; email valid basic syntax, max 120; password 8–128 characters. Client role/department fields confer no authority. Duplicate details return 409.
- GET `/dashboard`: `{role,title,metrics:[{label,value}], sections:[{title,rows:[{title,subtitle,status}]}]}`; all data scoped server-side.

## Session and error details

All mutation requests, **including login and registration**, require a session-bound `X-CSRFToken` obtained from `/auth/session`. Preserve Flask session cookies across requests. Tokens rotate on login/logout; replace the cached token with the response token. CSRF is validated even if legacy CSRF is disabled or Flask is testing. Login identifier is 1–120 characters; password 1–1024. User IDs are integers, the remaining user fields are strings. Dashboard metric `value` is always a string; all row fields are strings. Roles: `admin`, `director`, `hod`, `teacher`, `student`.

Errors are `{error:string}`: 400 invalid JSON/fields/CSRF, 401 unauthenticated/inactive/bad credentials, 403 role/permission denied, 404 missing or out-of-scope object, 409 lifecycle conflict, 413 oversized image/request, 500 generic processing failure. Matched API routes do not return browser redirects. Responses use `Cache-Control: no-store`; no embeddings, filesystem paths, or exception traces are serialized. Flask's unmatched URLs/methods retain its global error handling.

Students require an explicit `User.student_id` link; ambiguous legacy roll-number fallback is deliberately not used. HOD sees only their exact department via the existing HOD service. Teachers see active class assignments and explicitly assigned/approved subjects, without the web route's global-subject fallback. Existing granular permission overrides apply to dashboards, student listing/profile/attendance and attendance jobs.

## Student records

- GET `/students`: admin/director (institution), HOD (department), teacher (assigned classes); `{items:[Student],page,per_page,total}`.
- GET `/student/profile`: student only -> `{student:Student}`.
- GET `/student/attendance`: student only -> `{items:[{id,subject_id,subject,date,time,status,finalized}],page,per_page,total}`. `date` is `YYYY-MM-DD`; `time` nullable string, `status` present/absent, `finalized` boolean.
- `Student`: `{id:int,name:string,registration_number:string,roll_number:string|null,class_id:int,class_name:string,training_status:string,photo_status:string}`.
- Paginated lists accept `page` (default 1, minimum 1), `per_page` (default 25, range 1–100). No search or sorting input yet. Student rows order by ID; attendance newest date/ID first.
- Dashboard: student attendance metrics/recent ten records; other roles scoped class/student counts and first twenty classes. These are real persisted summaries, not complete legacy dashboard parity.

## Face-photo lifecycle

- GET `/student/photos` -> `{submission:Submission|null}` (latest version).
- POST `/student/photos`: multipart `photos` repeated 1–5 times, maximum five total photos in an editable submission; HTTP 201 `{submission:Submission}`. JPEG/PNG/WebP, decoded and verified, at most 10 MiB each and 25 million pixels; the existing request-wide 16 MiB limit also applies. Server-generated filenames; existing optimizer and biometric quality validator are used. All photos in the request must pass quality; no partial accepted result.
- DELETE `/student/photos/{image_id}` -> `{deleted:true}`; only own latest DRAFT/RESUBMISSION_REQUIRED photos. Pending and historical/approved images are locked.
- POST `/student/photos/submit`: no payload -> `{submission:Submission}`; requires at least one photo, DRAFT or RESUBMISSION_REQUIRED. Reuses existing submission notifications/audit and current class-teacher assignment. No teacher means pending unassigned review.
- GET `/photos/{image_id}` -> authenticated image binary; owning student or currently assigned class teacher only. Realpath upload-root containment enforced.
- GET `/teacher/photo-reviews`: teacher only; active class-teacher assignments -> `{items:[Submission],page,per_page,total}`, newest ID first. Includes history/status, not only pending requests.
- POST `/teacher/photo-reviews/{submission_id}`: JSON `{action,comments?,flagged_images?}` -> `{submission:Submission}`. Actions `APPROVE`, `REJECT`, `REQUEST_RESUBMISSION`; comments max 2000, minimum five trimmed characters for rejection/resubmission. `flagged_images` array of integer image IDs within this submission. Requires current active class-teacher assignment and latest PENDING_TEACHER version; repeats return 409. Existing handler retains audit/history/notifications and approved training-image synchronization; approval does not itself train embeddings.
- `Submission`: `{id:int,student_id:int,student_name:string,class_id:int,status:string,version:int,assigned_teacher_id:int|null,images:[{id:int,status:string,flag_reason:string|null,url:string}],reviews:[{action:string,comments:string,created_at:string}]}`. URLs are relative API paths; timestamps UTC ISO strings (legacy timestamps lack offset). Statuses: DRAFT, PENDING_TEACHER, RESUBMISSION_REQUIRED, TEACHER_APPROVED, REJECTED. Image statuses: PENDING, APPROVED, REJECTED, NEEDS_RESUBMISSION. Reviews newest first. New upload after approval/rejection starts a new version.

## Classroom attendance jobs

- GET `/teacher/subjects` -> `{items:[{id:int,name:string,class_id:int,class_name:string}]}` for explicitly assigned/approved subjects.
- POST `/teacher/attendance/jobs`: multipart `subject_id`, `date` (`YYYY-MM-DD`), optional `time` (max 20 characters), repeated `photos` (1–5). Same image limits as above. HTTP 202 `{job_id:string,status:"queued"}`. Teacher and mark-attendance permission required, active class and subject assignment checked. Uses the existing `run_attendance_background_job`/recognizer, without copying AI processing.
- GET `/teacher/attendance/jobs/{job_id}` -> `{job_id,status,progress:int,message:string,result:null|{total_students:int,present_count:int,absent_count:int}}`. Status queued/running/completed/failed. Poll until terminal; completion means records persisted. Failure message is sanitized. Only submitting teacher with continuing subject authorization can poll, including when another teacher shares the subject. Legacy jobs are not visible through this API.
- API job IDs are 32-character random hex and ownership is stored with the existing process-local job state. Restart loses job progress; deploy a single process. Existing attendance for a subject/date returns 409, including finalized records; in-flight native duplicates also return 409. This avoids intentionally invoking the legacy worker's overwrite behavior. Concurrent writes through legacy web routes are not serialized with native jobs.

## Incomplete scopes / integration

Retry/deep-scan, manual correction/finalization, result image display, exports, staff/student CRUD, training controls and full admin/HOD/director workflow parity remain pending. No native password-reset endpoint exposes the insecure legacy reset. Legacy endpoints still need their separate security audit; this blueprint does not repair them. Native photo/job processing needs the existing AI dependencies/models installed; mocked tests do not establish recognition accuracy. Process-local jobs are not durable or multi-worker safe.

In `create_app`, after existing blueprint imports/registration, add exactly:
```python
from routes.native_api import native_api_bp
app.register_blueprint(native_api_bp)
```
The blueprint declares `/api/v1` itself. Preserve all existing browser registrations. No schema change or second database is needed.

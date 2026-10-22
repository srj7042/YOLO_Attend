# Architecture

Native Kotlin Compose screens -> ViewModel/StateFlow -> Retrofit/OkHttp -> `/api/v1` Flask blueprint -> existing SQLAlchemy models and services.

No WebView, embedded Python, second database, or replacement AI pipeline. The backend database remains authoritative. Original web blueprints remain mounted.

Use Flask-Login session cookies with a CSRF bootstrap token for native writes. Store any persisted cookie encrypted using Android Keystore; never store credentials. Non-sensitive URL/theme preferences belong in DataStore. Clear sessions when the server changes and on logout/expiry.

Reuse: models, auth identifier lookup/password checking, authorization utilities, image validation, student verification handlers, AttendanceJobManager/worker, training routines, reports and audit logging.
New: JSON authentication/session endpoints, role-scoped dashboard serializers, native-friendly workflow discovery/data responses and guarded adapters for existing mutation handlers.

Production requires a deployed HTTPS Flask backend and persistent database/uploads. A native frontend does not eliminate the server requirement. In-memory jobs currently require a single backend process; durable multi-worker jobs are future infrastructure work, not silently claimed here.

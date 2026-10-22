# SmartAttend native migration

## Checked-out baseline
The existing Android app is a Java WebView wrapper. Flask, SQLAlchemy, Jinja templates, biometric models, migrations and uploads remain the product backend. Existing uncommitted changes must be preserved. The earlier backend audit completed; the interrupted Compose design task made no confirmed changes.

## Milestones and acceptance
- A: Kotlin/Compose/Material 3, Navigation, ViewModel/Flow, Retrofit, secure session handling, configurable server, login/logout/teacher registration.
- B: Real role dashboards with scoped data and original theme tokens.
- C: Student photo submission and assigned teacher verification using existing validation and lifecycle.
- D: Classroom upload, asynchronous job polling, result/retry and manual/finalize operations with server-side ownership.
- E: Admin/HOD/director management, training, reports and exports.
- F: Isolated regression tests, Android build/install/launch, release/security checks.

Implementation is incremental. An unavailable workflow must be marked pending, never represented as functional by a mock button. Build success is not end-to-end acceptance.

## Baseline gaps
The audit found missing HOD templates, inconsistent legacy teacher object authorization, process-local jobs without ownership, an insecure legacy password-reset flow, and development/demo defaults. Preserve existing web behavior; new API boundaries must not inherit these authorization weaknesses. Do not run tests against the user's database.

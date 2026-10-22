# Verification plan

Use a temporary database and upload directory configured BEFORE `create_app`; startup seeds/migrates, so never point automated mutation tests at the user's live database.

Backend: login/logout/session/registration, CSRF, inactive account, all roles' allowed/forbidden access, department/student scoping, bad/oversize image upload, job ownership/poll/results, real pipeline invocation versus mocked tests, web route regression.

Android: compile/lint/debug APK; install and launch only on a confirmed connected device; test configuration, login, theme/navigation, expiry/unreachable server, uploads and job polling. Build a release artifact and report signing state. Never call a simulated AI response real recognition evidence.

Results and remaining coverage will be recorded after commands actually run. Full role/workflow parity is not established by a foundation build.

## Current verification

`python3 -m pytest -q` — 16 passed, 14 existing SQLAlchemy legacy warnings. The `test_accuracy.py` diagnostic is a command-line diagnostic, not a pytest fixture test; its callable is named `run_image_accuracy` so collection does not incorrectly treat its image path as a fixture.

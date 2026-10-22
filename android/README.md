# SmartAttend Android

Native Kotlin/Jetpack Compose client for the `/api/v1` contract. There is no WebView or simulated data.

## Configuration

Set `-PserverUrl=https://your-deployed-server.example` for a release build. Release URLs must be HTTPS and contain only the server origin; the app appends `/api/v1/`. Debug builds additionally permit `http://localhost`, `http://127.0.0.1`, and emulator host `http://10.0.2.2` for local development. No personal address is committed.

The Flask session cookie and CSRF token are deliberately memory-only: credentials and session material are never persisted. The server URL and light/dark/system preference use Preferences DataStore. Closing the process requires signing in again.

## Implemented native flow

- CSRF bootstrap and cookie session for session/login/logout/registration.
- Real role-scoped dashboard rendering from the server response, including empty/error/session-expiry states.
- Material 3 navigation drawer, theme tokens, responsive metric cards and rows.
- HTTPS release network policy and localhost-only cleartext debug policy.

Student photo submission/review and teacher attendance jobs are not represented by placeholder controls. The contract documents those endpoints, but this foundation build keeps them pending until their multipart upload and polling UI are implemented end-to-end.

## Checks

Use JDK 21 and the installed Android SDK:

```sh
JAVA_HOME=/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home \
ANDROID_HOME=/opt/homebrew/share/android-commandlinetools \
./gradlew :app:assembleDebug :app:lintDebug
```

The debug artifact is `app/build/outputs/apk/debug/app-debug.apk`. The current environment emitted an SDK XML compatibility warning while the long Gradle build was still running; rerun the command to obtain a completed receipt after the daemon has finished.

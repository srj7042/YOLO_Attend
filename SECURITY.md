# Security boundaries

New APIs must require active authenticated users and server-side role/object scope. Cookie writes require CSRF validation. Never accept a client's role or department as authority. Validate image size/content/type and use server-generated filenames. Job access must be owned by the submitting user. No credentials, tokens, biometrics or personal server addresses in committed files/logs.

Android: HTTPS release endpoints, no WebView/JS bridge, no cleartext release traffic, Keystore-backed encrypted sessions, DataStore only for nonsensitive settings, no broad storage permissions. No network logging of credentials/cookies. Disable backups for session material.

Known legacy risks from audit: development SECRET_KEY/default accounts, insecure unauthenticated password reset, incomplete legacy CSRF and teacher object authorization, missing HOD templates, process-local jobs. These are deployment blockers unless separately remediated; adding a secure API alone does not secure publicly exposed old routes. Use a production secret, remove demo accounts, disable debug, and audit all legacy endpoints before public deployment.

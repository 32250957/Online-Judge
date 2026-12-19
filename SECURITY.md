# Security configuration

## Required production configuration

- Use local PostgreSQL peer authentication for ojweb. Do not grant the worker a database role.
- Set a long, random `SESSION_SECRET_KEY` and keep it stable between web restarts.
- Set `SESSION_COOKIE_SECURE=1` when the service is reached through HTTPS.
- Provide `OJ_BOOTSTRAP_ADMIN_USERNAME` and a unique `OJ_BOOTSTRAP_ADMIN_PASSWORD` (at least 12 characters) only for the first initialization. Remove both afterward.
- Only the web reverse proxy accepts public application traffic. Permit TCP 9443 exclusively from the judge private address. Keep 5432 and 8000 private.
- Protect /etc/oj/worker-join.json as a credential. It contains the worker bearer token and the pinned certificate. Transfer privately, remove staging copies and rotate on compromise. A trusted worker can access submitted code and tests and report verdicts.
- Use a dedicated Linux judge host. Reserve sandbox IDs 60000–60099 and keep unrelated credentials off the machine. Recheck this allocation before installation.

Example secret generation:

```sh
python -c 'import secrets; print(secrets.token_urlsafe(64))'
```

## Upload limits

Public images are validated by file signature and limited by `MAX_IMAGE_UPLOAD_BYTES` (default 5 MiB). Private school-group application attachments are limited by `MAX_PRIVATE_ATTACHMENT_BYTES` (default 10 MiB) and are downloaded only through an authorized route. Unsafe HTTP requests with a declared body larger than `MAX_REQUEST_BODY_BYTES` (default 20 MiB) are rejected before CSRF form parsing.

## Remaining operational risks

- Add TLS and request-rate limiting at the reverse proxy, especially for `/login` and submission endpoints.
- Keep encrypted, off-host backups. The native snapshot does not contain /etc/oj. Back up service configuration separately.
- Run dependency and OS vulnerability scans in CI and update pinned dependencies regularly.

# Calling the API by hand (Postman, curl)

There is no hand-maintained Postman collection: one would drift from the code. Import the
backend's own OpenAPI document instead. It always matches the running server, every route
included.

## Get the API running

Follow [RUN-LOCALLY.md](../RUN-LOCALLY.md): `make migrate`, `make seed`, `make run`. In
development the API serves:

- `http://127.0.0.1:8000/docs`: try any route in the browser;
- `http://127.0.0.1:8000/openapi.json`: the document to import.

(`DOCS_ENABLED` is off in production, so these exist only on a development server.)

## Import into Postman

1. Postman → **Import** → **Link** → `http://127.0.0.1:8000/openapi.json`.
2. Choose "Generate collection from imported APIs". Folders follow the route tags (Issues, Admin:
   workers, …).
3. In the collection's variables, set `baseUrl` to `http://127.0.0.1:8000`.

Import again after pulling new code; Postman replaces the collection.

## Sign in

Locally, one-time codes are returned in the response (`OTP_ECHO_IN_RESPONSE`, development
only), so no SMS is needed. RUN-LOCALLY.md shows how to create the first admin.

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/auth/send-otp \
  -H 'Content-Type: application/json' -d '{"phone": "+919800000000"}'
# → data.dev_otp is the code (development only)

curl -s -X POST http://127.0.0.1:8000/api/v1/auth/verify-otp \
  -H 'Content-Type: application/json' -d '{"phone": "+919800000000", "code": "123456"}'
# → data.access_token, data.refresh_token
```

In Postman, put the access token in the collection's **Authorization** tab as a Bearer token.
It lasts 60 minutes; get a new pair from `POST /api/v1/auth/refresh` with
`{"refresh_token": "..."}`. Each refresh token works once. Using a refreshed one again after
30 seconds ends every session of that account, so always use the newest.

The `X-Auth-Mode: cookie` header switches a sign-in to httpOnly cookies, for the admin
console. Leave it out by hand: bearer tokens are simpler.

## What answers look like

Everything under `/api/v1` uses one envelope:

```json
{"success": true, "data": {}, "message": "", "errors": null, "request_id": "a1b2c3d4"}
```

Lists put `{items, total, page, size}` in `data` and take `?page=` and `?size=` (at most 100).
A failure has `success: false`, a `message`, and per-field `errors` for validation. Quote
`request_id` (also in the `X-Request-ID` header) when reporting a problem: the server logs it.

## Writes

- Send `Idempotency-Key: <8-100 letters, digits or -_:.>` on an `/api/v1` write you may retry.
  The same key within 24 hours returns the first response instead of doing the write again.
- Photos are `multipart/form-data`. For example, `POST /api/v1/issues/{issue_id}/photos` takes
  one or more `photos` files and `?photo_type=before|after`.
- Photo URLs in responses are signed links that expire; fetch them as they are, unchanged.

## The old paths

Unversioned paths such as `/issues` and `/admin/workers` still answer, for app releases that
call them, and their summaries in `/docs` start with "Legacy: use …". Do not build anything new
on them; they are removed in P6 of [PRODUCTION-READINESS.md](PRODUCTION-READINESS.md).

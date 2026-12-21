# Phase 4: Changes and Testing

## Purpose

This document records what the current Phase 4 implementation contains and
how to check it. The only Phase 4 rate limiter remaining in the repository is
Nginx edge limiting. This is a configuration-based feature, so a Python unit
test cannot prove that Nginx on a server is enforcing it.

## Current scope

| Included in this version | Not included in this version |
| --- | --- |
| Nginx request limits by client IP | FastAPI rate-limiting middleware |
| Nginx simultaneous-connection limits | FastAPI rate-limit tests |
| Nginx 429 response and `Retry-After` header | Host firewall rules or Fail2ban |
| Nginx configuration templates | Automated backup or restore |

The Nginx server template also contains HTTPS, response headers, and scanner
path handling. These are configuration features alongside the rate limits;
they are not evidence that a production server is deployed or protected.

## Source map

| File | What to look at |
| --- | --- |
| [`deploy/nginx/nginx.conf`](../deploy/nginx/nginx.conf#L62) | Named request-rate zones, keyed using the connecting IP. Connection zones and 429 status are at [lines 80-85](../deploy/nginx/nginx.conf#L80). |
| [`deploy/nginx/conf.d/homesense.conf`](../deploy/nginx/conf.d/homesense.conf#L53) | Server-level connection cap and custom 429 response; route-specific rules begin at [line 93](../deploy/nginx/conf.d/homesense.conf#L93). |
| [`app/main.py`](../app/main.py#L95) | FastAPI's CORS configuration exposes the Nginx response headers to browser clients. It does not install a FastAPI limiter. |
| [`.env.example`](../.env.example) | Example app settings; no FastAPI rate-limiter or Redis limiter settings are defined here. |

## Checks you can do on Windows

These steps help you inspect the repository. They do **not** validate a live
Linux Nginx deployment.

1. Open PowerShell in the repository:

   ```powershell
   Set-Location 'D:\University\Semester Three\CS 353 Information Security\Semester Project\HomeSenseBackend'
   ```

2. Read the zone definitions and route rules:

   ```powershell
   Get-Content .\deploy\nginx\nginx.conf
   Get-Content .\deploy\nginx\conf.d\homesense.conf
   ```

3. Confirm the FastAPI entry point has no rate-limiter registration:

   ```powershell
   Select-String -Path .\app\main.py -Pattern 'RateLimitMiddleware|rate_limiter'
   ```

   No output is expected. The FastAPI file still exposes response headers for
   browser access; that is CORS behavior, not rate limiting.

4. Optionally check Python syntax for the app entry point:

   ```powershell
   python -m py_compile .\app\main.py
   ```

   A successful command prints no error. This check does not test Nginx.

## Live validation on a Linux staging server

Only run requests against a server that you own or have explicit permission
to test. Use staging rather than production, especially when testing
authentication, notifications, or expensive image-analysis routes.

### 1. Check Nginx configuration

After safely adapting the templates to the host's existing Nginx layout, run:

```bash
sudo nginx -t
```

Continue only if this reports that the syntax is successful. If it reports an
error, read the file name and line number in the output, fix the configuration,
and run the check again. Do not reload a configuration that fails this test.

### 2. Reload the validated configuration

```bash
sudo systemctl reload nginx
```

Reload asks the existing Nginx process to use its updated configuration. It
does not intentionally stop the service, but a successful reload is not
itself proof that the rate limit was triggered.

### 3. Check basic availability

Set `BASE_URL` to your staging API hostname:

```bash
BASE_URL="https://your-staging-api.example.com"
curl -i "$BASE_URL/health"
```

Expect a successful HTTP response if the Nginx route and FastAPI health
endpoint are available. `/health` is exempt from the request-rate zones in
this template, so use `/` for the general rate-limit demonstration.

### 4. Trigger the general limit in staging

The root path `/` uses the general zone (`10` requests per second with a
burst of `20`). The following sends a batch to the harmless root health
endpoint, with no more than 10 requests running at once. This stays below the
general 20-connection cap so the test is more likely to demonstrate the
request-rate rule rather than the connection rule. It is not a universal
exact-count test: network speed, Nginx settings, and timing affect the result.

```bash
seq 1 60 | xargs -n 1 -P 10 sh -c 'curl -sS -o /dev/null -w "%{http_code}\n" "$1"' _ "$BASE_URL/"
```

Look for one or more `429` status codes among the output. If every request is
successful, do not claim the test passed: confirm you tested the correct
staging Nginx instance and that the route uses the expected configuration,
then repeat a controlled test.

To inspect response headers, issue a request while the test is still
triggering the limit:

```bash
curl -i "$BASE_URL/"
```

For a rejected request, look for `HTTP/1.1 429` (or `HTTP/2 429`),
`Retry-After: 10`, and `X-RateLimit-Tier: nginx-edge`. The next request may be
allowed if enough time has passed for the rate counter to recover.

### 5. Inspect logs

The template writes access logs under `/var/log/nginx/`. For example:

```bash
sudo tail -n 50 /var/log/nginx/homesense_access.log
sudo tail -n 50 /var/log/nginx/homesense_security.log
```

The access log includes the request status. The log formats also record the
Nginx request-limit status. A rejected request-rate check is typically logged
as `REJECTED` in the `limit_req_status` field (shown as `lr` in the standard
access log). Log file names can differ if the host uses a different Nginx
layout.

## Expected evidence

| Check | Evidence to save or show | What it proves |
| --- | --- | --- |
| `sudo nginx -t` succeeds | Terminal output showing successful syntax test | Nginx can parse the active configuration at that moment. |
| Health request succeeds | `curl -i` response for `/health` | Nginx can reach the health route. |
| Controlled `/` test returns 429 | Status output from the staging request batch | The tested Nginx instance rejected excess requests under that test. |
| 429 headers are present | Response headers showing `Retry-After` and `X-RateLimit-Tier` | The custom throttling response was returned. |
| Logs show the test | Relevant access-log lines | Nginx recorded the requests and statuses. |

Keep the evidence truthful: screenshots of configuration files show
implementation intent, while successful commands and live responses show
runtime behavior. Do not describe a template as a deployed control.

## Windows and test-suite limitations

Ordinary Windows PowerShell cannot run the Linux service commands
`systemctl` and `sudo nginx -t`. You may edit and inspect the templates on
Windows, then connect to a Linux staging host with SSH. The repository no
longer has a FastAPI rate-limit test file because that middleware was removed.

# Phase 4 Presentation Dialogue

This is a simple speaking script about the availability controls in Phase 4.
Text in **[square brackets]** is an action for you, not something to read
aloud.

## Before the presentation

From the project root in PowerShell, run:

```powershell
python -m pytest -v tests\test_phase4_rate_limiting.py
```

Expected result: **8 passed**. Do not claim that Nginx was tested in
production unless you actually validated it on the Linux server.

## Where to find the implementation

These links open the relevant code or configuration. Read a few lines around
the link to understand the surrounding logic.

### Application rate limiting

1. [app/main.py - where middleware is registered](../app/main.py#L94)
   This is where the API turns on the rate-limit middleware.
2. [app/main.py - health endpoint](../app/main.py#L126)
   This route lets a monitor check whether the API is responding.
3. [rate_limiter.py - rules and configuration](../app/middleware/rate_limiter.py#L101)
   This code selects which limit applies to each route.
4. [rate_limiter.py - login rule](../app/middleware/rate_limiter.py#L147)
   This rule counts login/signup requests by IP.
5. [rate_limiter.py - trusted client IP](../app/middleware/rate_limiter.py#L412)
   This code checks whether a proxy-provided client address can be trusted.
6. [rate_limiter.py - verified user token](../app/middleware/rate_limiter.py#L447)
   This code reads a user ID only after validating the JWT.
7. [rate_limiter.py - request handling](../app/middleware/rate_limiter.py#L571)
   This is the main flow that counts requests and sends HTTP 429 when a limit
   is exceeded.

### Nginx edge limits

- [Nginx rate zones](../deploy/nginx/nginx.conf#L62) set limits for public
  traffic.
- [Nginx route rules](../deploy/nginx/conf.d/homesense.conf#L93) apply those
  limits to specific API routes.

### Tests and settings

- [Rate-limit tests](../tests/test_phase4_rate_limiting.py#L73) cover user
  limits, invalid-token handling, proxy headers, health checks, and
  concurrency.
- [Rate-limit settings](../.env.example#L30) show the configurable limits and
  trusted-proxy options.

## Opening

**Presenter:**  
"Hello. I am presenting Phase 4 of HomeSenseBackend. This version focuses on
availability: keeping the API usable when traffic gets busy by limiting
excessive requests at the edge and inside the application."

## Explain the problem

**Presenter:**  
"If too many requests arrive at once, the application can become slow or
unavailable. Expensive operations such as image analysis can also consume
too many resources if many of them run at the same time.

"Phase 4 addresses this with request limits at the public entrance and another
check inside the application."

## Explain how it works

**Presenter:**  
"Nginx is the public front door. It can reject excess traffic before it
reaches the Python API. FastAPI then applies route-specific rules. For
example, login requests have a stricter limit, while expensive image-analysis
and raycasting routes also have limits on how many can run at the same time.

"If a caller exceeds a limit, the API responds with HTTP 429, which means 'too
many requests.'"

## Show the proof

**[Run `python -m pytest -v tests\test_phase4_rate_limiting.py`. Show that all
eight tests pass.]**

**Presenter:**  
"These tests check how the application counts requests for users and IP
addresses, how it handles invalid login tokens and untrusted proxy headers,
and whether health checks and concurrent requests behave as intended."

**[If you deployed to your own Linux test server, show `sudo nginx -t`.
Otherwise, show the configuration files and say they are templates, not a
live production test.]**

## Be clear about the scope

**Presenter:**  
"This version of Phase 4 covers availability controls: API rate limits, Nginx,
but does not include host firewall configuration, Fail2ban, or automated
backup and restore functionality.

"The Python tests can run on Windows. Nginx must be validated on the target
Linux server."

## Closing

**Presenter:**  
"To summarize, Phase 4 adds request limits at the Nginx edge and inside the
FastAPI application. The automated tests verify the application
rate-limiting behavior. Thank you."

## Short answers to likely questions

**What does HTTP 429 mean?**  
"The caller sent more requests than the configured limit allows."

**Why are there two rate-limit layers?**
"Nginx can stop excess traffic before it reaches the Python application.
FastAPI can then apply limits that understand the specific API route and
authenticated user."

**What is a concurrency limit?**
"It limits how many expensive requests can be running at the same time."

**Was Nginx tested on Windows?**
"No. The Python tests work on Windows, but Nginx must be checked on Linux."

**Does this version include backup and restore?**
"No. This version of Phase 4 is scoped to availability controls."

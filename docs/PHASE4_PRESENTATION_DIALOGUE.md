# Phase 4 Presentation Dialogue

This script describes the Phase 4 scope that remains: Nginx edge rate limits.
Instructions in **[square brackets]** are actions, not words to read aloud.

## Before the presentation

This version has no automated FastAPI rate-limit tests. If you have a Linux
staging server, validate the Nginx configuration there with:

```bash
sudo nginx -t
```

Only demonstrate live request limits against a server you own or have
permission to test. Do not claim a production deployment was tested unless
you actually validated it.

## Where to find the implementation

- [Nginx rate zones](../deploy/nginx/nginx.conf#L62) define the request limits.
- [Nginx route rules](../deploy/nginx/conf.d/homesense.conf#L93) apply limits
  to routes such as health, login, image analysis, raycasting, and weather.
- [FastAPI application setup](../app/main.py#L95) shows the remaining middleware
  setup; the app no longer registers a rate limiter.

The Nginx configuration is the only Phase 4 rate-limiting implementation
included in this version.

## Opening

**Presenter:**
"Hello. I am presenting the availability part of Phase 4 for
HomeSenseBackend. This version uses Nginx to limit excessive requests before
they reach the Python API."

## Explain how it works

**Presenter:**
"Nginx is the web server in front of the API. It counts requests by source IP
address and applies different limits to routes such as login, image analysis,
raycasting, and weather.

"If a caller sends too many requests, Nginx returns HTTP 429, which means 'too
many requests.' It can also return a Retry-After header to tell the client
when to try again.

"This version has rate limiting at Nginx only. It does not have a second
rate limiter inside FastAPI."

## Show proof

**[If you have a Linux staging server, run `sudo nginx -t`, then show a
controlled request-limit test and the resulting HTTP 429. If not, show the
Nginx configuration as an implementation template and clearly say it has not
been validated on a live server.]**

**Presenter:**
"The configuration defines separate limits for different route groups. A
configuration syntax check confirms Nginx can load the file; a live staging
test is needed to show the limits actually work in deployment."

## Explain the scope

**Presenter:**
"This version includes Nginx edge rate limits only. FastAPI rate-limiting
middleware, host firewall rules, Fail2ban, and backup and restore features are
not included.

"Nginx rate limits also do not replace host or cloud network rules. Direct
access to internal service ports must be controlled separately by the hosting
environment."

## Closing

**Presenter:**  
"To summarize, Phase 4 uses Nginx to apply route-specific request limits
before traffic reaches the application. The configuration returns HTTP 429
when a caller exceeds a limit. Thank you."

## Likely questions

**What does HTTP 429 mean?**
"The caller sent more requests than the configured limit allows."

**Does FastAPI also apply a rate limit?**
"No. This version keeps rate limiting in Nginx only."

**Does an Nginx config file prove the server is protected?**
"Not by itself. It must be validated and tested on the actual Linux server."

**Does Nginx replace the firewall?**
"No. Network rules that restrict direct access to internal service ports must
be configured separately."

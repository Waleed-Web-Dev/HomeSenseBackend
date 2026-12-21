# Phase 4: Nginx Availability Controls

## What Phase 4 currently includes

The Phase 4 control retained in this project is **Nginx request rate limiting
and concurrent-connection limiting at the edge**. "At the edge" means the
control runs in Nginx, before a request is forwarded to the Python API.

This is not a complete disaster-recovery (DR) system. This version does not
include automated backups, a restore process, off-site replication, host
firewall rules, Fail2ban, or a rate limiter inside FastAPI. The Nginx files
also contain related server settings such as HTTPS, security headers, and
scanner-path blocks; those do not turn this into a backup or firewall system.

> **Important:** Files in `deploy/nginx/` are configuration templates. Their
> presence in the repository does not prove that Nginx is installed, that
> these files are active on a server, or that a live request was limited.

For Windows-oriented deployment steps, see
[`PHASE4_IMPLEMENTATION_GUIDE.md`](PHASE4_IMPLEMENTATION_GUIDE.md). For
validation details, see
[`PHASE4_CHANGES_AND_TESTING.md`](PHASE4_CHANGES_AND_TESTING.md).

## The request journey

1. A phone, browser, or other client sends an HTTP request to the API hostname.
2. Nginx receives the request first and identifies the matching route.
3. Nginx counts requests using the connecting client's IP address and checks
   the rate and connection rules for that route.
4. If the request is within the configured limits, Nginx forwards it to the
   FastAPI application at the configured upstream.
5. If the request is over a limit, Nginx responds with HTTP `429 Too Many
   Requests` instead of forwarding that request to FastAPI.
6. The rate-limit error response includes a `Retry-After` header. The value in
   the current template is `10` seconds.

```mermaid
flowchart LR
    Client["Browser / phone / client"] -->|"HTTPS request"| Nginx["Nginx<br/>IP-based request and connection limits"]
    Nginx -->|"allowed request"| API["FastAPI<br/>127.0.0.1:8000"]
    API --> DB[("MongoDB")]
    Nginx -->|"over limit: HTTP 429"| Client
```

### Beginner vocabulary

| Term | Meaning |
| --- | --- |
| Reverse proxy | A server such as Nginx that accepts a request and passes it to another server, here FastAPI. |
| Rate limit | A rule that restricts how quickly requests can arrive. |
| Request zone | A named counter in Nginx that tracks requests, in this configuration by client IP. |
| Burst | A small temporary allowance for requests arriving faster than the average rate. |
| `nodelay` | The current route rules do not queue burst requests to slow them down; requests allowed by the burst are forwarded immediately. Requests beyond the allowance are rejected. |
| Connection limit | A cap on simultaneous connections from one IP. It is different from a requests-per-second limit. |
| HTTP 429 | The standard response status meaning "Too Many Requests." |
| Upstream | The application server Nginx forwards allowed requests to. |

## Configured route limits

The numbers below come from the Nginx templates. `r/s` means requests per
second; `r/m` means requests per minute. A burst is an allowance for short
spikes, not a promise that requests are delayed until later.

| Route group | Matching routes | Average rate | Burst | Simultaneous connections |
| --- | --- | ---: | ---: | ---: |
| Login and signup | `POST /auth/login`, `POST /auth/signup` | 5/minute | 3 | 5/IP |
| Image analysis | `/plants/upload-identify`, `/plants/diagnose` | 10/minute | 4 | 3/IP |
| Raycasting | `/raycast/...`, `/plants/raycast/...`, `/lighting/raycast/...`, `/spatial/raycast/...` | 6/minute | 2 | 2/IP |
| Test weather notification | `POST /notifications/test-weather-relocation` | 5/minute | 2 | General limit: 20/IP |
| Weather | `/weather/...` | 30/minute | 10 | General limit: 20/IP |
| Other API routes | Catch-all `/` location | 10/second | 20 | 20/IP |
| `/health` | `GET /health` | No request-rate rule | — | General limit: 20/IP |
| Root health route | `GET /` | 10/second | 20 | 20/IP |

The special `/health` location does not have a `limit_req` rule, so uptime
checks can call it without consuming one of the request-rate zones. It still
uses the server's general connection limit. The root route `/` is a separate
location and does have the general request-rate rule.

These are per-IP limits, not per-account limits. People sharing one public IP
(for example, people on the same home Wi-Fi) can share the same Nginx counter.
If Nginx is behind a load balancer, CDN, or another proxy, check which IP
Nginx sees. The current rate zones use `$binary_remote_addr`; they do not
automatically trust or interpret arbitrary `X-Forwarded-For` values.

## Where to see the implementation

- [`nginx.conf`](../deploy/nginx/nginx.conf#L62) declares the per-route
  request-rate zones. The connection zones and 429 status are nearby at
  [lines 80-85](../deploy/nginx/nginx.conf#L80).
- [`homesense.conf`](../deploy/nginx/conf.d/homesense.conf#L53) sets the
  general simultaneous-connection limit and custom 429 response. Route rules
  start around [line 93](../deploy/nginx/conf.d/homesense.conf#L93).
- [`app/main.py`](../app/main.py#L95) configures CORS and exposes the
  `Retry-After` and `X-RateLimit-Tier` response headers to browsers. CORS only
  controls which browser code can read response headers; it does not limit
  requests. This file does not register a FastAPI rate-limiting middleware.

## Operating and validating the configuration

The templates target a Linux Nginx deployment. Do not copy the repository's
top-level `nginx.conf` over an existing server configuration without
understanding the server's existing includes, users, paths, and other sites.
The host may use different directories or have additional settings. Adapt and
merge the rate zones and `upstream` into the existing `http {}` block, then put
the server block in a file included by that configuration.

Before enabling it, replace the example hostname and certificate paths in
`homesense.conf`. Confirm FastAPI is reachable from Nginx at the upstream
address, currently `127.0.0.1:8000`. Back up the existing Nginx files and test
on staging before production.

On the Linux host, run the configuration check and reload only if it passes:

```bash
sudo nginx -t
sudo systemctl reload nginx
```

`nginx -t` checks syntax and whether referenced files can be read; it does
not prove that all route limits behave as intended. A controlled staging
request test is needed to demonstrate an actual `429`.

## What is not included

- No FastAPI rate-limiting middleware or automated Phase 4 limiter test suite.
- No host firewall configuration or Fail2ban rules.
- No automated backup, encrypted backup, restore, or off-site replication.
- No guarantee against distributed denial-of-service traffic.
- No protection if clients can bypass Nginx and connect directly to internal
  application or database ports. Restrict those network paths separately in
  the hosting environment.

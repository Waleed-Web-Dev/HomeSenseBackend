# Phase 4: Nginx Availability Controls

> **Scope:** Phase 4 rate limiting is handled by Nginx at the public edge.
> FastAPI rate-limiting middleware, host firewall rules, Fail2ban, and backup
> and restore tooling are not included.

## In plain language

Nginx is the web server that receives public requests before forwarding them
to the FastAPI application. Its configuration limits requests by source IP
address. When a client exceeds a limit, Nginx returns HTTP `429` ("too many
requests") and a `Retry-After` header.

There is **no second rate limiter inside FastAPI** in this version. Any
protection against direct public access to the API or database must be set up
outside this repository in the host or cloud network.

For beginner steps, see
[`PHASE4_IMPLEMENTATION_GUIDE.md`](PHASE4_IMPLEMENTATION_GUIDE.md). For a
presentation script, see
[`PHASE4_PRESENTATION_DIALOGUE.md`](PHASE4_PRESENTATION_DIALOGUE.md).

## Request path

```mermaid
flowchart LR
    Client["Client / Internet"] --> Nginx["Nginx rate limits by IP"]
    Nginx -->|"proxy request"| API["FastAPI application"]
    API --> DB[("MongoDB")]
```

## Nginx route limits

The limits below are defined in the Nginx configuration. A burst allows a
small number of requests above the average rate for a short period. Connection
limits control simultaneous connections, not requests per minute.

| Route group | Request rate | Burst | Connection limit | Example routes |
| --- | --- | --- | --- | --- |
| Login and signup | 5 per minute | 3 | 5 per IP | `POST /auth/login`, `POST /auth/signup` |
| Image analysis | 10 per minute | 4 | 3 per IP | `POST /plants/upload-identify`, `POST /plants/diagnose` |
| Raycasting | 6 per minute | 2 | 2 per IP | `/raycast/*`, `/plants/raycast/*`, `/lighting/raycast/*`, `/spatial/raycast/*` |
| Test notification | 5 per minute | 2 | General per-IP cap | `POST /notifications/test-weather-relocation` |
| Weather | 30 per minute | 10 | General per-IP cap | `/weather/*` |
| Other routes | 10 per second | 20 | 20 per IP | Other API routes |
| Health | Not limited | — | General per-IP cap | `GET /`, `GET /health` |

The health route has no request-rate limit, though the general connection cap
may still apply depending on the Nginx location configuration.

## Main configuration files

- [`nginx.conf`](../deploy/nginx/nginx.conf) defines Nginx rate and connection
  zones.
- [`homesense.conf`](../deploy/nginx/conf.d/homesense.conf) applies those
  zones to routes, configures HTTPS, and blocks common scanner paths.

The configuration contains an example hostname and certificate paths. Replace
them with the values for your own server before deployment.

## Deploy and validate (Linux server only)

These are Linux shell commands, not Windows PowerShell commands. Back up
existing Nginx configuration before replacing it.

```bash
sudo cp deploy/nginx/nginx.conf /etc/nginx/nginx.conf
sudo cp deploy/nginx/conf.d/homesense.conf /etc/nginx/conf.d/homesense.conf
sudo nginx -t
sudo systemctl reload nginx
```

`sudo nginx -t` checks the configuration. Reload only if the check succeeds.
Test the live limits against a staging server you own or are authorized to
test.

## Testing on Windows

Windows can be used to inspect and edit the configuration files, but these
Nginx templates need to be validated on the target Linux host. This version
has no FastAPI rate-limit middleware or Phase 4 rate-limit test suite.

## Scope exclusions

This version does not include application-level rate limits, host firewall
rules, Fail2ban, automated backups, off-site replication, or restore tooling.

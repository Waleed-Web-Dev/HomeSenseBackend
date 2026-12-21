# Phase 4: Nginx Rate Limiting

> **Scope:** Nginx edge rate limits only. FastAPI rate limiting, firewall
> configuration, Fail2ban, and backup/restore features are not included.

## What this does

Nginx receives requests before they reach FastAPI. It counts requests by
source IP address and rejects excess traffic with HTTP `429`. The response
includes a `Retry-After` header to tell the client when it may retry.

This version does **not** apply rate limits inside the FastAPI application.
Nginx is the only rate-limiting layer included in this Phase 4 scope.

## Where the configuration lives

| File | Purpose |
| --- | --- |
| [`nginx.conf`](../deploy/nginx/nginx.conf) | Defines request-rate and simultaneous-connection zones. |
| [`homesense.conf`](../deploy/nginx/conf.d/homesense.conf) | Applies limits to route groups and configures HTTPS, proxying, and scanner-path blocking. |
| [`app/main.py`](../app/main.py) | Defines the FastAPI application and health routes; it does not register a rate-limiting middleware. |

The Nginx configuration uses an example domain and certificate paths. Replace
them with your server's actual values before deployment.

## Request path

1. A client sends a request to Nginx.
2. Nginx counts requests by source IP and applies the matching route limit.
3. If the limit is exceeded, Nginx responds with `429 Too Many Requests`.
4. Otherwise, Nginx forwards the request to FastAPI.

## Testing and deployment

The rate-limit behavior is configured in Nginx and must be tested on the
target Linux server. This repository does not include a FastAPI rate-limit
middleware or automated Phase 4 rate-limit test suite.

On Linux, validate before reloading:

```bash
sudo nginx -t
sudo systemctl reload nginx
```

Then test the route limits against a staging API domain that you own or are
authorized to test. Do not send repeated test requests to an unrelated or
production service.

On Windows, you can review or edit the Nginx files, but Linux deployment
commands such as `nginx -t` and `systemctl` do not run in ordinary PowerShell.

## Important deployment boundary

Nginx rate limits do not replace a host or cloud firewall. This repository
does not include rules that restrict direct access to FastAPI, MongoDB, or
other service ports. Configure network access separately in the hosting
environment.

# Phase 4: Beginner Implementation Guide (Windows + Linux)

This guide explains how to understand and safely prepare the Phase 4 feature
that remains: Nginx request and connection limits. You can edit the files on
Windows, but the templates are intended to run on a Linux Nginx server.

> **Do not copy these templates over a live server's Nginx configuration
> without adapting them.** A server may already have important settings,
> different paths, a different service user, or other websites. Start on a
> staging server and make a backup first.

## 1. Understand what you are implementing

Nginx stands in front of FastAPI. It checks each request before it reaches the
Python app. If a client sends requests faster than the configured rule allows,
Nginx returns HTTP `429 Too Many Requests`.

The current setup:

- counts requests by the IP address Nginx sees;
- uses different rates for login, image analysis, raycasting, weather, and
  other API routes;
- limits the number of simultaneous connections for some routes;
- adds `Retry-After: 10` and `X-RateLimit-Tier: nginx-edge` to the custom 429
  response.

This repository version has **no FastAPI rate limiter**. It also has no
Phase 4 backup/restore feature, host firewall rules, or Fail2ban rules.

### The two main files

| File | Beginner explanation |
| --- | --- |
| [`deploy/nginx/nginx.conf`](../deploy/nginx/nginx.conf) | Declares named counters (zones), such as the general and login request rates. It also sets the response status used when a limit is exceeded. |
| [`deploy/nginx/conf.d/homesense.conf`](../deploy/nginx/conf.d/homesense.conf) | Defines the website/API server and selects which counter applies to each URL route. It also has HTTPS and other server settings. |

The app remains in
[`app/main.py`](../app/main.py#L95). Its CORS setup lets browser code read
selected response headers; CORS does not count or block requests.

## 2. Open and inspect the project on Windows

Open PowerShell and change to the repository folder. This example uses the
current project location:

```powershell
Set-Location 'D:\University\Semester Three\CS 353 Information Security\Semester Project\HomeSenseBackend'
```

Open the two configuration files in VS Code:

```powershell
code .\deploy\nginx\nginx.conf
code .\deploy\nginx\conf.d\homesense.conf
```

If the `code` command is not available, open VS Code normally and use
**File > Open Folder** to select the project folder.

You can print a file in PowerShell with:

```powershell
Get-Content .\deploy\nginx\nginx.conf
Get-Content .\deploy\nginx\conf.d\homesense.conf
```

## 3. Learn the limits before changing anything

The main rates are:

| Route | Rate | Burst | Connection limit |
| --- | ---: | ---: | ---: |
| Login and signup | 5 per minute | 3 | 5 per IP |
| Image analysis | 10 per minute | 4 | 3 per IP |
| Raycasting | 6 per minute | 2 | 2 per IP |
| Test weather notification | 5 per minute | 2 | General 20 per IP |
| Weather routes | 30 per minute | 10 | General 20 per IP |
| Other routes | 10 per second | 20 | 20 per IP |
| `/health` | No request-rate rule | — | General 20 per IP |
| `/` | 10 per second | 20 | 20 per IP |

The values are per IP, not per login account. People sharing the same public
IP may share a counter. If a load balancer or CDN sits in front of Nginx,
verify that Nginx sees the real client IP. Do not configure Nginx to trust
unverified client-supplied forwarding headers.

The `burst` number lets a short spike go above the average rate. In this
configuration, `nodelay` means requests within that allowance are forwarded
immediately rather than being queued. Requests beyond the configured
allowance receive a 429.

## 4. Prepare the template for your server

Do these edits locally on Windows before copying anything to a server:

1. In `homesense.conf`, replace
   `api.homesense.example.com` with the hostname you control.
2. Replace the example TLS certificate and private-key paths with paths that
   actually exist on your Linux server. A private key must remain secret and
   must not be committed to Git.
3. Confirm the FastAPI app will be listening at the upstream address shown in
   `nginx.conf`, currently `127.0.0.1:8000`. If your app uses another address
   or port, the Nginx upstream must match it.
4. Confirm DNS for your hostname points to the server and that TLS
   certificates have been provisioned before enabling the HTTPS server block.
5. Save your changes and review the diff before deployment.

Do not invent certificate paths or copy a private key into the repository.
The repository value is an example, not a certificate issued for your domain.

## 5. Connect from Windows to a Linux staging server

You may use SSH from PowerShell if your account has access:

```powershell
ssh your-user@your-staging-server
```

After connecting, you are typing into the **Linux shell on the remote
server**, not PowerShell. The Linux paths and commands below are to be run
there.

Before changing Nginx, back up the active configuration. These commands create
timestamped copies of the main file and included configuration directory:

```bash
sudo cp -a /etc/nginx/nginx.conf "/etc/nginx/nginx.conf.before-phase4-$(date +%Y%m%d-%H%M%S)"
sudo cp -a /etc/nginx/conf.d "/etc/nginx/conf.d.before-phase4-$(date +%Y%m%d-%H%M%S)"
```

If your server uses different paths, find its actual Nginx configuration
first. Do not run these commands against a system you do not administer.

## 6. Integrate the configuration without overwriting the server

The repository files are templates, not a guaranteed drop-in replacement for
every Linux distribution. In particular:

- Do **not** blindly replace `/etc/nginx/nginx.conf`. The repository template
  may use different service users or filesystem paths from the host.
- `limit_req_zone`, `limit_conn_zone`, and `upstream homesense_backend` must
  be defined inside the active `http {}` context.
- The `homesense.conf` server block must be loaded by an `include` in that
  active configuration. A common location is `/etc/nginx/conf.d/`, but check
  the host's existing `include` lines first.
- The `security_json` log format referenced by the server block must also be
  defined in the active `http {}` context.
- Avoid duplicate server names, duplicate upstream names, or conflicting
  default-site configurations.

A safe high-level approach is to merge the needed `http {}` declarations
from the repository template into the host's existing `http {}` block, then
place the adapted server block in an included file. A system administrator
should review this merge before production.

Before enabling the HTTPS server block, verify the certificate and key files
exist and are readable by Nginx. The current template also redirects HTTP to
HTTPS and leaves an ACME challenge path for certificate renewal.

## 7. Check the FastAPI upstream

On the Linux host, check the API directly from that host:

```bash
curl -i http://127.0.0.1:8000/health
```

The response should come from the FastAPI app. If it fails, fix the API
startup, bind address, port, or upstream value before debugging Nginx.

Keep internal services such as FastAPI and MongoDB inaccessible to the public
internet except through the intended network path. Nginx rate limiting does
not itself provide host firewall rules.

## 8. Validate and reload Nginx

After editing the active configuration, test it:

```bash
sudo nginx -t
```

If the test fails, **do not reload**. Read the reported file and line number,
correct the issue, then run `sudo nginx -t` again. Only after a successful
test, reload Nginx:

```bash
sudo systemctl reload nginx
```

This test checks that Nginx can parse the active configuration. It does not
prove that a limit will trigger on a real request.

## 9. Demonstrate the limit safely

Use only a staging hostname you control or have permission to test. Do not
run a burst test against a production API, another student's server, or an
unrelated service.

First, make sure the staging API is responding:

```bash
BASE_URL="https://your-staging-api.example.com"
curl -i "$BASE_URL/health"
```

Then send a controlled batch to `/`, which uses the general request zone. The
command keeps at most 10 requests active at once, below the general
20-connection cap, so it is more likely to demonstrate request throttling
instead of the separate connection limit:

```bash
seq 1 60 | xargs -n 1 -P 10 sh -c 'curl -sS -o /dev/null -w "%{http_code}\n" "$1"' _ "$BASE_URL/"
```

Some output should show `429` when the test reaches the configured limit.
Exact counts depend on timing and server configuration. If all requests
succeed, do not call the test successful; check that the correct Nginx
instance and route configuration are active.

During the batch, inspect the response headers:

```bash
curl -i "$BASE_URL/"
```

A rejected response should include status `429`, `Retry-After: 10`, and
`X-RateLimit-Tier: nginx-edge`. If you run this after the burst has recovered,
it may return success instead.

Check recent Nginx logs if needed:

```bash
sudo tail -n 50 /var/log/nginx/homesense_access.log
sudo tail -n 50 /var/log/nginx/homesense_security.log
```

The access log's `lr` value or the security log's `limit_req_status` field
should identify rejected requests as `REJECTED`. This is useful evidence that
the request-rate rule (rather than only the connection cap) rejected traffic.

## 10. What counts as proof for a presentation?

Show only evidence you actually collected:

1. **Configuration evidence:** point to the rate zones in
   `nginx.conf` and route rules in `homesense.conf`.
2. **Syntax evidence:** show successful output from `sudo nginx -t` on the
   Linux staging server.
3. **Live behavior evidence:** show the controlled request output containing
   HTTP `429` and the response headers.
4. **Be clear about limits:** if you only have the repository files, say you
   are showing the implementation template, not a live deployment.

On Windows alone, you can inspect and edit the configuration, but ordinary
PowerShell cannot run Linux `sudo`, `systemctl`, or a production Linux Nginx
configuration check.

## Troubleshooting

| Symptom | Beginner checks |
| --- | --- |
| `nginx -t` says a directive is unknown | Confirm the directive is in the correct context and that the installed Nginx build supports the required module. |
| Nginx cannot find a certificate | Confirm the certificate and key paths exist on the server and match the configured hostname. |
| Nginx returns `502 Bad Gateway` | Check whether FastAPI is running and reachable at `127.0.0.1:8000`; confirm the upstream matches. |
| No request returns `429` | Confirm the active config includes the route rule, the requests reach this Nginx host, and the request burst is large/fast enough. Check logs. |
| All clients seem to share one limit | Check whether a proxy or load balancer hides their IP addresses. Configure trusted proxy handling carefully with an administrator. |
| Browser code cannot read `Retry-After` | Check CORS configuration in `app/main.py`; CORS affects browser visibility of headers, not enforcement of the rate limit. |

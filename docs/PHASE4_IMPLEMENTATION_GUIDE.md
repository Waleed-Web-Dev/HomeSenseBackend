# Phase 4: Beginner Guide to Nginx Rate Limits

This guide covers the Phase 4 rate limits that remain: Nginx edge controls.
FastAPI rate-limiting middleware, host firewall rules, Fail2ban, and backup
and restore features are not part of this version.

## Basic terms

- **Nginx:** a web server that receives public requests and forwards them to
  the application.
- **Rate limit:** the maximum number of requests allowed during a time period.
- **HTTP 429:** the server is telling the caller to slow down.
- **Burst:** a small number of extra requests allowed temporarily.
- **Connection limit:** the maximum number of simultaneous connections.
- **FastAPI:** the Python application framework behind the API. It does not
  apply a second rate limit in this version.

## Step 1 - Find the Nginx configuration

The files are:

- `deploy/nginx/nginx.conf`: defines the rate-limit zones.
- `deploy/nginx/conf.d/homesense.conf`: connects limits to API routes and
  contains the example host and TLS settings.

The route limits are based on source IP address. Examples include:

- Login/signup: 5 requests per minute, with a burst of 3.
- Image analysis: 10 requests per minute, with a burst of 4.
- Raycasting: 6 requests per minute, with a burst of 2.
- Other routes: 10 requests per second, with a burst of 20.

When a limit is exceeded, Nginx responds with HTTP `429`.

## Step 2 - Prepare the Linux server configuration

You can inspect and edit these files on Windows. Actual Nginx validation and
deployment must happen on the Linux server.

Before deploying:

1. Replace `api.homesense.example.com` with your real API hostname.
2. Set certificate and private-key paths that exist on the server.
3. Back up the server's existing Nginx configuration.
4. Confirm FastAPI is running at the upstream address expected by Nginx.

## Step 3 - Install and validate Nginx (Linux)

Run these commands in a Linux shell:

```bash
sudo cp deploy/nginx/nginx.conf /etc/nginx/nginx.conf
sudo cp deploy/nginx/conf.d/homesense.conf /etc/nginx/conf.d/homesense.conf
sudo nginx -t
sudo systemctl reload nginx
```

`nginx -t` checks whether the configuration can be loaded. Reload only if the
test succeeds.

## Step 4 - Test in a safe environment

Use a staging server that you own or are authorized to test:

1. Request the health route and confirm it responds.
2. Send requests to a limited route at a controlled rate.
3. Confirm an excess request receives HTTP `429`.
4. Confirm the response includes `Retry-After`.
5. Check the Nginx logs for the expected request and limit status.

Do not test against an unrelated service or repeatedly submit login attempts
to a production account.

## What this repository does not provide

This version has no FastAPI rate limiter, rate-limit-specific Python tests,
host firewall configuration, Fail2ban rules, automated backup, or restore
system. Host or cloud network rules must separately control direct access to
internal service ports.

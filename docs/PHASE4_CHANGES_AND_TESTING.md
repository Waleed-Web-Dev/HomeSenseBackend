# Phase 4: Local Nginx Changes and Testing

## Purpose

This document describes the local Windows demonstration setup: FastAPI runs
on the Windows host, while Nginx runs in Docker Desktop and forwards requests
to the API.

## Configuration map

| File | Purpose |
| --- | --- |
| [`deploy/nginx/nginx.conf`](../deploy/nginx/nginx.conf) | Defines the route-rate zones and connection zones, logs to the container console, and points Nginx to `host.docker.internal:8000`. |
| [`deploy/nginx/conf.d/homesense.conf`](../deploy/nginx/conf.d/homesense.conf) | Listens on HTTP inside the container, applies per-route rules, proxies requests, and formats 429 responses. |
| [`app/main.py`](../app/main.py#L95) | Exposes Nginx response headers to browser code through CORS. |
| [`PHASE4_IMPLEMENTATION_GUIDE.md`](PHASE4_IMPLEMENTATION_GUIDE.md) | Step-by-step Windows, Docker, persistent-container, and demonstration commands. |

## Start-up check

1. Open Docker Desktop and wait for it to report that its engine is running.
2. Start the FastAPI app from the repository root:

   ```powershell
   python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

3. From another PowerShell window, validate the Nginx config in the Docker
   image. Run these commands from the repository root:

   ```powershell
   $nginxConfig = (Resolve-Path .\deploy\nginx\nginx.conf).Path
   $siteConfig = (Resolve-Path .\deploy\nginx\conf.d\homesense.conf).Path
   docker run --rm `
     --mount "type=bind,source=$nginxConfig,target=/etc/nginx/nginx.conf,readonly" `
     --mount "type=bind,source=$siteConfig,target=/etc/nginx/conf.d/default.conf,readonly" `
     nginx:alpine nginx -t
   ```

   Continue only if Nginx reports that the syntax test succeeded.

4. Start the persistent Nginx container:

   ```powershell
   docker run -d --name homesense-nginx-local `
     --restart unless-stopped `
     -p 127.0.0.1:8080:80 `
     --mount "type=bind,source=$nginxConfig,target=/etc/nginx/nginx.conf,readonly" `
     --mount "type=bind,source=$siteConfig,target=/etc/nginx/conf.d/default.conf,readonly" `
     nginx:alpine
   ```

   The config files stay in the repository and are mounted read-only into the
   container. The Nginx host port is published on local loopback only.

## Verify the request path

Run this in PowerShell:

```powershell
curl.exe -i http://127.0.0.1:8080/health
```

The health response should come through Nginx from FastAPI. If it fails,
check that Uvicorn is running on port 8000 and that the Nginx container is
running:

```powershell
docker ps --filter name=homesense-nginx-local
docker logs --tail 50 homesense-nginx-local
```

## Demonstrate HTTP 429

Use the harmless root route (`/`) to test the general request zone. This
PowerShell command uses Python's standard library to send 60 concurrent
requests:

```powershell
@'
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import urlopen

def hit(_):
    try:
        with urlopen("http://127.0.0.1:8080/", timeout=10) as response:
            return response.status
    except HTTPError as error:
        return error.code

with ThreadPoolExecutor(max_workers=10) as pool:
    statuses = list(pool.map(hit, range(60)))

print("HTTP 200 responses:", statuses.count(200))
print("HTTP 429 responses:", statuses.count(429))
'@ | python -
```

One or more 429 responses show that the local Nginx instance rejected excess
requests in this test. The exact counts can vary with timing. A 429 response
should include `Retry-After: 10` and `X-RateLimit-Tier: nginx-edge`.

## Restart and stop

Docker Desktop can restart the Nginx container automatically because it was
created with `--restart unless-stopped`. Enable **Start Docker Desktop when
you sign in to Windows** in Docker Desktop settings for startup after sign-in.

```powershell
docker restart homesense-nginx-local
docker stop homesense-nginx-local
docker start homesense-nginx-local
```

Uvicorn is a separate process and must also be running for requests to reach
the application. If a config file changes, validate and restart Nginx:

```powershell
docker run --rm `
  --mount "type=bind,source=$nginxConfig,target=/etc/nginx/nginx.conf,readonly" `
  --mount "type=bind,source=$siteConfig,target=/etc/nginx/conf.d/default.conf,readonly" `
  nginx:alpine nginx -t
docker restart homesense-nginx-local
```

## Evidence for a demonstration

Show evidence gathered on the local PC:

1. The route zones in `nginx.conf` and route matching in `homesense.conf`.
2. Successful `nginx -t` output from the Docker command.
3. A successful response from `http://127.0.0.1:8080/health`.
4. HTTP 429 counts and response headers from the controlled `/` test.
5. Optionally, Nginx output from `docker logs homesense-nginx-local`.

These results demonstrate behavior on this local setup.

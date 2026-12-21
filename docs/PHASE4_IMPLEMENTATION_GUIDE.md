# Phase 4: Local Nginx Setup Guide (Windows + Docker Desktop)

This guide sets up the local demonstration:

- FastAPI runs on Windows at port `8000`.
- Nginx runs in a Docker Desktop container.
- Nginx is reachable from the same PC at `http://127.0.0.1:8080`.
- Route-specific Nginx limits can be demonstrated with HTTP 429 responses.

The Nginx configuration is in
[`deploy/nginx/nginx.conf`](../deploy/nginx/nginx.conf) and
[`deploy/nginx/conf.d/homesense.conf`](../deploy/nginx/conf.d/homesense.conf).
The configuration is local-only and uses HTTP, not HTTPS.

## 1. Prepare the Windows PC

1. Install and start Docker Desktop.
2. Open Docker Desktop and wait until its engine is running.
3. Open PowerShell in the repository root. Replace the path below if the
   repository is stored in a different folder:

   ```powershell
   Set-Location 'D:\University\Semester Three\CS 353 Information Security\Semester Project\HomeSenseBackend'
   ```

4. Confirm Docker is available:

   ```powershell
   docker version
   ```

   The command should show both Client and Server information.

## 2. Start FastAPI

In the first PowerShell window, activate your Python virtual environment if
you use one, then run:

```powershell
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Keep this window open. The app's required settings and services, including
MongoDB, must be available for it to start correctly.

`0.0.0.0` lets the Nginx container reach the Windows host using
`host.docker.internal`. The API port is not the Nginx demo URL; use
`http://127.0.0.1:8080` for requests through Nginx. Keep this as a trusted,
local demo and do not expose port 8000 externally.

## 3. Check the Nginx configuration

Open a second PowerShell window in the repository root and set variables for
the two configuration files:

```powershell
$nginxConfig = (Resolve-Path .\deploy\nginx\nginx.conf).Path
$siteConfig = (Resolve-Path .\deploy\nginx\conf.d\homesense.conf).Path
```

Run Nginx's syntax test in a disposable container:

```powershell
docker run --rm `
  --mount "type=bind,source=$nginxConfig,target=/etc/nginx/nginx.conf,readonly" `
  --mount "type=bind,source=$siteConfig,target=/etc/nginx/conf.d/default.conf,readonly" `
  nginx:alpine nginx -t
```

Continue only if the output says the syntax is successful. This checks that
the Nginx files can be loaded; it does not yet test a request through FastAPI.

## 4. Start the persistent local Nginx server

Create the Nginx container and bind the local files into it:

```powershell
docker run -d --name homesense-nginx-local `
  --restart unless-stopped `
  -p 127.0.0.1:8080:80 `
  --mount "type=bind,source=$nginxConfig,target=/etc/nginx/nginx.conf,readonly" `
  --mount "type=bind,source=$siteConfig,target=/etc/nginx/conf.d/default.conf,readonly" `
  nginx:alpine
```

The `-p 127.0.0.1:8080:80` option publishes Nginx only on the local PC's
loopback address. `--restart unless-stopped` tells Docker to restart the
container when Docker Desktop restarts. In Docker Desktop settings, enable
**Start Docker Desktop when you sign in to Windows**.

If Docker reports that the name `homesense-nginx-local` or port `8080` is
already in use, inspect existing containers with:

```powershell
docker ps -a
```

Choose another container name or host port if required. For example, replace
`127.0.0.1:8080:80` with `127.0.0.1:8081:80`, then use port 8081 below.

## 5. Confirm Nginx can reach FastAPI

Check the container is running:

```powershell
docker ps --filter name=homesense-nginx-local
```

Request the API health route through Nginx:

```powershell
curl.exe -i http://127.0.0.1:8080/health
```

You should receive the response from FastAPI. If you see `502 Bad Gateway`,
check that Uvicorn is still running on port 8000 and that Docker Desktop is
running. Inspect Nginx logs with:

```powershell
docker logs --tail 50 homesense-nginx-local
```

## 6. Demonstrate the rate limit

The `/` route uses the general limit of 10 requests per second with a burst
of 20. The following test sends 60 requests with up to 10 active at once; it
does not submit login attempts or change application data.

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

One or more `429` responses show Nginx limited excess requests in this local
test. The exact number depends on request timing. A limited response includes
`Retry-After: 10` and `X-RateLimit-Tier: nginx-edge`.

If using a frontend, set its local API base URL to
`http://127.0.0.1:8080` so its API requests go through Nginx.

## 7. Restart, stop, and update

The Nginx files stay in the repository and are mounted read-only into the
container. Changes to them persist on the host. After editing a configuration
file, validate and restart the container:

```powershell
docker run --rm `
  --mount "type=bind,source=$nginxConfig,target=/etc/nginx/nginx.conf,readonly" `
  --mount "type=bind,source=$siteConfig,target=/etc/nginx/conf.d/homesense.conf,readonly" `
  nginx:alpine nginx -t
docker restart homesense-nginx-local
```

Manage the running container with:

```powershell
docker restart homesense-nginx-local
docker stop homesense-nginx-local
docker start homesense-nginx-local
docker logs --tail 50 homesense-nginx-local
```

FastAPI is a separate process. Start it again after a Windows restart before
expecting requests to succeed; Nginx itself will restart through Docker.

## 8. Understand the rate settings

| Route group | Rate | Burst | Simultaneous connections |
| --- | ---: | ---: | ---: |
| Login and signup | 5 per minute | 3 | 5 per IP |
| Image analysis | 10 per minute | 4 | 3 per IP |
| Raycasting | 6 per minute | 2 | 2 per IP |
| Test weather notification | 5 per minute | 2 | General 20 per IP |
| Weather | 30 per minute | 10 | General 20 per IP |
| Other routes | 10 per second | 20 | 20 per IP |
| `/health` | No request-rate limit | — | General 20 per IP |

Zones are declared in `nginx.conf`; matching URL routes are in
`homesense.conf`. The limits use the client IP address Nginx sees. Local
requests from the same PC typically use the same counter.

## Troubleshooting

| Problem | Check |
| --- | --- |
| `docker` is not recognized | Start/install Docker Desktop, then reopen PowerShell. |
| Docker says the engine is unavailable | Open Docker Desktop and wait for it to finish starting. |
| Nginx config test fails | Read the filename and line reported; fix the config, then rerun the `nginx -t` command. |
| `curl` reports connection refused on 8080 | Check `docker ps` and confirm the container publishes port 8080. |
| Nginx returns 502 | Confirm Uvicorn is listening on `0.0.0.0:8000`; inspect `docker logs`. |
| No requests return 429 | Confirm requests use `http://127.0.0.1:8080/`, then repeat the concurrent test. |
| Browser cannot read response headers | Check the CORS `expose_headers` configuration in `app/main.py`. |

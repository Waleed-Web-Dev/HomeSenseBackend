# Phase 4: Local Nginx Availability Demo

## What this setup does

The local Phase 4 demo runs FastAPI on the Windows host and Nginx in a Docker
Desktop container. Nginx accepts local requests, applies route-specific
request and connection limits, and forwards allowed requests to FastAPI.
Excess requests receive HTTP `429 Too Many Requests`.

The Nginx listener is published on `127.0.0.1:8080`, so the demo URL is
available from the same PC. The setup uses plain HTTP for local demonstration.

```mermaid
flowchart LR
    Browser["Browser / curl on Windows"] -->|"http://127.0.0.1:8080"| Nginx["Nginx in Docker Desktop"]
    Nginx -->|"host.docker.internal:8000"| FastAPI["FastAPI / Uvicorn on Windows"]
    FastAPI --> Mongo[("MongoDB")]
    Nginx -->|"over limit: HTTP 429"| Browser
```

## Request path in simple terms

1. A local browser or command sends a request to `http://127.0.0.1:8080`.
2. Docker forwards that connection to Nginx inside the container.
3. Nginx matches the URL to a route rule and checks its request and connection
   counters.
4. If allowed, Nginx forwards the request to `host.docker.internal:8000`,
   which Docker Desktop uses to reach the Windows host's FastAPI process.
5. If the limit is exceeded, Nginx returns HTTP `429` and
   `Retry-After: 10`.

## Local rate limits

The configured rates are defined in
[`nginx.conf`](../deploy/nginx/nginx.conf). The route matching rules are in
[`homesense.conf`](../deploy/nginx/conf.d/homesense.conf).

| Route group | Request rate | Burst | Simultaneous connections |
| --- | ---: | ---: | ---: |
| Login and signup | 5 per minute | 3 | 5 per IP |
| Image analysis | 10 per minute | 4 | 3 per IP |
| Raycasting | 6 per minute | 2 | 2 per IP |
| Test weather notification | 5 per minute | 2 | General limit: 20 per IP |
| Weather routes | 30 per minute | 10 | General limit: 20 per IP |
| Other routes | 10 per second | 20 | 20 per IP |
| `/health` | No request-rate limit | — | General limit: 20 per IP |
| `/` | 10 per second | 20 | 20 per IP |

The `burst` setting allows a brief spike above the average rate. With `nodelay`,
requests within the burst are forwarded immediately. Requests beyond the
allowance receive a 429 response. Limits are keyed by the IP address Nginx
sees; requests made from one local PC typically share that counter.

## Files and responsibilities

- [`nginx.conf`](../deploy/nginx/nginx.conf) defines the limits, logging,
  upstream address, and includes the server configuration.
- [`homesense.conf`](../deploy/nginx/conf.d/homesense.conf) defines the
  local HTTP listener, route rules, proxy headers, and 429 response.
- [`app/main.py`](../app/main.py#L95) configures CORS so browser code can read
  `Retry-After` and `X-RateLimit-Tier` response headers.
- The complete Windows/Docker Desktop procedure is in
  [`PHASE4_IMPLEMENTATION_GUIDE.md`](PHASE4_IMPLEMENTATION_GUIDE.md).

## Local-only boundaries

- Open the demo through `http://127.0.0.1:8080`; do not bind the Nginx host
  port to a public or LAN-facing address.
- FastAPI must listen on `0.0.0.0:8000` so the Docker container can reach it
  through `host.docker.internal`. Keep the machine on a trusted network and
  do not expose the API port externally.
- The demo uses HTTP and is for local demonstration, not Internet-facing use.
- Docker Desktop must be running for the Nginx container to run. Uvicorn and
  the application's required services must also be running for proxied API
  requests to succeed.

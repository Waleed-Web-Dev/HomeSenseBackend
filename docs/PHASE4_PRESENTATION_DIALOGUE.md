# Phase 4 Presentation: Local Nginx Demo

This script demonstrates the local Windows setup: FastAPI runs on the PC and
Nginx runs in Docker Desktop, with rate limits applied before requests reach
the API.

## Before presenting

1. Start Docker Desktop.
2. Start FastAPI in one PowerShell window.
3. Start the persistent Nginx container using the
   [implementation guide](PHASE4_IMPLEMENTATION_GUIDE.md).
4. Check `http://127.0.0.1:8080/health`.
5. Run the guide's controlled test and keep its output available to show.

## Source map

- [`nginx.conf`](../deploy/nginx/nginx.conf) defines rate zones and the
  `host.docker.internal:8000` FastAPI upstream.
- [`homesense.conf`](../deploy/nginx/conf.d/homesense.conf) maps URL routes
  to limits and formats the 429 response.
- [`app/main.py`](../app/main.py#L95) exposes response headers for browser
  clients through CORS.

## Dialogue

### Opening

**Presenter:**
"I am demonstrating the Phase 4 availability control locally. Uvicorn runs
the FastAPI application on this Windows PC. Nginx runs in Docker Desktop and
checks requests before forwarding them to FastAPI."

### Explain the request path

**Presenter:**
"I send requests to `http://127.0.0.1:8080`. Docker forwards them to Nginx.
Nginx checks the URL-specific request limit, and if a request is allowed it
forwards it to FastAPI at port 8000."

"If the request rate is too high, Nginx replies with HTTP 429, meaning 'Too
Many Requests.' The response includes a Retry-After header."

### Show the config

**[Open `deploy/nginx/nginx.conf` and point to the named rate zones.]**

**Presenter:**
"This file defines the request rates, such as 10 requests per second for
general routes and 5 per minute for login and signup."

**[Open `deploy/nginx/conf.d/homesense.conf` and point to the route rules.]**

**Presenter:**
"This file connects each route group to its rate zone. For example, login
uses the authentication limit, and the general rule applies to other routes.
The health route is available for checking the local API."

### Show the running demo

**[Show Docker Desktop or `docker ps`, then run `curl.exe -i
http://127.0.0.1:8080/health`. Show the controlled test output with HTTP 429
responses and, if available, the `Retry-After` header.]**

**Presenter:**
"The health request shows Nginx can reach FastAPI. In the controlled test,
Nginx returned HTTP 429 after the request limit was exceeded. This demonstrates
the behavior on this local PC."

### Closing

**Presenter:**
"To summarize, Nginx runs locally in Docker Desktop, applies route-specific
request limits, and forwards allowed traffic to the FastAPI application.
Thank you."

## Likely questions

**What does HTTP 429 mean?**
"The client sent more requests than the configured limit allows."

**Where is the Nginx container available?**
"On this PC at `http://127.0.0.1:8080`."

**What is `host.docker.internal`?**
"It is the Docker Desktop name Nginx uses to reach the Windows host, where
Uvicorn is listening on port 8000."

**Does Nginx start when Uvicorn starts?**
"No. They are separate processes. Docker Desktop runs the Nginx container;
Uvicorn runs the FastAPI application."

**Does this local demo use HTTPS?**
"No. It uses HTTP on localhost for a local demonstration."

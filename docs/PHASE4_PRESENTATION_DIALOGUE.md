# Phase 4 Presentation: Beginner-Friendly Dialogue

This script describes the Phase 4 feature still included in this version:
Nginx request and simultaneous-connection limits. It does not claim that a
server has been deployed or tested unless you have actually done that.

## Before the presentation

Decide which proof you really have:

- **Repository/configuration only:** you can show where the limit is
  configured, but call it a configuration template, not a live test.
- **Linux staging validation:** you can also show successful `sudo nginx -t`
  output and a controlled request that receives HTTP 429.

The actual Nginx validation commands run on Linux, not in ordinary Windows
PowerShell. Never send a burst test to a server you do not own or have
permission to test.

## Source map to open before presenting

- [Rate zones in `nginx.conf`](../deploy/nginx/nginx.conf#L62): these define
  the rates and identify the client by the IP Nginx sees.
- [Connection zones and 429 status](../deploy/nginx/nginx.conf#L80): these
  define connection counters and the error status used for excess traffic.
- [Server connection cap and error response](../deploy/nginx/conf.d/homesense.conf#L53):
  this sets a connection cap and adds the retry headers to a 429.
- [Route rules in `homesense.conf`](../deploy/nginx/conf.d/homesense.conf#L93):
  this applies the right zone to each route.
- [FastAPI CORS setup](../app/main.py#L95): this lets browser code read
  selected response headers. It is not a rate limiter.

## Suggested presentation

### Opening

**Presenter:**
"Hello. I am presenting the availability control retained for Phase 4 in
HomeSenseBackend: Nginx rate limiting. Nginx sits in front of the Python API
and checks incoming requests before forwarding them."

### Explain it simply

**Presenter:**
"A rate limit is a rule that says how quickly requests can arrive. For
example, the login route has a stricter limit than ordinary routes because
login attempts should not be sent continuously at a high rate."

"Nginx counts requests by the IP address it sees. If the limit is exceeded,
it sends HTTP 429, which means 'Too Many Requests.' The response tells the
client to wait using the Retry-After header."

"A burst is a small allowance for short spikes. It is not unlimited extra
traffic. The connection limit is separate: it caps how many connections can
be active at the same time."

### Show the source code

**[Open `deploy/nginx/nginx.conf` around the rate-zone declarations.]**

**Presenter:**
"This file declares named counters. The general zone is 10 requests per
second per IP. Separate zones have stricter or different rates for login,
image analysis, raycasting, weather, and the test-notification route."

**[Open `deploy/nginx/conf.d/homesense.conf` around the location rules.]**

**Presenter:**
"This second file maps URL routes to those counters. For example, login uses
the authentication zone, and image uploads use the image-analysis zone.
The `/health` route is exempt from the request-rate rules so monitoring can
check the service, but the server's general connection cap still applies."

### Show proof you actually have

#### If you have a Linux staging server

**[Show successful output from `sudo nginx -t`. Then show the controlled
staging request results, including an HTTP 429 and the response headers.]**

**Presenter:**
"I checked the active Nginx configuration on the staging server. Then I sent
a controlled batch of requests to the harmless root health route. The
requests that exceeded the configured limit received HTTP 429 and the
Retry-After header. This proves the behavior on this staging setup; it does
not by itself prove every production deployment is configured the same way."

#### If you only have the repository

**[Show the two Nginx configuration files. Do not show a fabricated response
or claim that Nginx ran.]**

**Presenter:**
"I can show the Nginx configuration template and explain how it applies the
limits. I have not validated it on a live Linux Nginx server, so I am not
claiming a live 429 demonstration."

### Explain what was removed

**Presenter:**
"This project version has no second rate limiter inside FastAPI. It also
does not include Phase 4 backups or restores, host firewall rules, or
Fail2ban. The Nginx configuration is a template and must be adapted to a
real server."

### Closing

**Presenter:**
"To summarize, Nginx applies route-specific request and connection limits
before traffic reaches FastAPI. When a request exceeds the configured
allowance, Nginx can return HTTP 429. Thank you."

## Likely questions and simple answers

**What does HTTP 429 mean?**
"The server is telling the client that it sent too many requests too quickly."

**What is a burst?**
"A small temporary allowance for a short spike above the average rate."

**Does FastAPI also apply a rate limit?**
"No. In this version the rate limiter is in Nginx only."

**Does the Nginx file prove the server is protected?**
"No. It proves the repository contains a configuration template. The active
server must be configured, validated, and tested."

**Does it stop every denial-of-service attack?**
"No. These per-IP rules can control some excessive request patterns. They are
not a complete defense against distributed attacks."

**What if several people share one public IP?**
"They may share the same Nginx rate counter because the current rules are
keyed by IP address."

**Does Nginx replace the firewall?**
"No. The hosting environment must separately restrict direct access to
internal application and database ports."

**Where is the backup system?**
"Backup and restore features were removed from this Phase 4 version."

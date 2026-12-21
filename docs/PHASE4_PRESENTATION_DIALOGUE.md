# Phase 4 Presentation Dialogue

This is a simple speaking script for a short class presentation. Text in
**[square brackets]** is an action for you, not something to read aloud. The
demo uses Windows PowerShell and test data only.

## Before the presentation

From the project folder, make sure these commands work:

```powershell
python -m pytest -v tests\test_phase4_rate_limiting.py tests\test_phase4_backups.py
```

Expected result: `14 passed`.

Also rehearse the safe Windows backup demo in
[`PHASE4_IMPLEMENTATION_GUIDE.md`](PHASE4_IMPLEMENTATION_GUIDE.md), especially
the steps that create a temporary encrypted backup, verify it, and reject a
tampered copy. Use the same PowerShell window for those steps so the temporary
key remains available.

Do not use a production database, production encryption key, or real backup
folder in the classroom demo.

## Where to find each part in the repository

These are clickable links into the source code. Start with the short list
below, in order, if you want to understand how the features are wired
together. The line number opens near the relevant code; read a few lines
above and below it for context.

### Request limits

1. [app/main.py - middleware and health endpoint](../app/main.py#L94)  
   Shows where the rate-limit middleware is added to the API and where
   `/health` is defined.
2. [rate_limiter.py - rules and default settings](../app/middleware/rate_limiter.py#L101)  
   Shows how the application chooses a limit for login, image analysis,
   raycasting, weather, and general requests. The route-specific rules start
   at [the authentication rule](../app/middleware/rate_limiter.py#L146).
3. [rate_limiter.py - trusted client IP handling](../app/middleware/rate_limiter.py#L412)  
   Shows how the application decides whether proxy-supplied IP headers can be
   trusted.
4. [rate_limiter.py - verify the login token](../app/middleware/rate_limiter.py#L447)  
   Shows how a user is identified only after the JWT login token is checked.
5. [rate_limiter.py - check each request](../app/middleware/rate_limiter.py#L571)  
   Shows the main request flow: choose a rule, count the request, return 429
   when it exceeds a limit, and release concurrency slots.
6. [app/main.py - exposed rate-limit response headers](../app/main.py#L94)  
   Shows the response headers a client can read, such as the remaining count
   and `Retry-After`.

### Public web server and firewall

- [Nginx request-rate zones](../deploy/nginx/nginx.conf#L62) define the
  entrance limits.
- [Nginx route rules](../deploy/nginx/conf.d/homesense.conf#L93) show which
  API routes use those limits.
- [UFW firewall rules](../deploy/firewall/ufw-setup.sh#L34) show the default
  inbound policy and which ports are allowed or blocked.
- [Alternative nftables rules](../deploy/firewall/nftables.conf#L27) show the
  other supported firewall option. Do not apply both options without checking
  the server setup.
- [Fail2ban jail definitions](../deploy/firewall/fail2ban/jail.d/homesense.local#L17)
  show which Nginx events can cause an IP address to be temporarily blocked.

### Encrypted backup and recovery

1. [crypto_utils.py - checksums and key generation](../scripts/backup/crypto_utils.py#L52)  
   Shows the file fingerprint helper and the function that creates a random
   test key. Do not display or share a production key.
2. [crypto_utils.py - encrypt a file](../scripts/backup/crypto_utils.py#L150)  
   Shows the AES-GCM encryption code.
3. [backup.py - assemble and save a backup](../scripts/backup/backup.py#L271)  
   Shows the main backup process, including the archive and metadata.
4. [restore.py - safe archive extraction](../scripts/backup/restore.py#L101)  
   Shows the checks that prevent archive contents from being written outside
   the intended restore folder.
5. [restore.py - verify and restore](../scripts/backup/restore.py#L182)  
   Shows the restore flow. The optional database restore uses `mongorestore`;
   it can replace existing database contents, so only demonstrate it in an
   approved test environment.
6. [backup timer - nightly schedule](../deploy/backup/homesense-backup.timer#L7)  
   Shows the Linux systemd schedule. It does not run on Windows.
7. [Phase 4 environment settings](../.env.example#L10)  
   Shows example configuration names. It contains placeholders, not actual
   production secrets.

### Tests that prove the behavior

- [Rate-limit tests](../tests/test_phase4_rate_limiting.py#L73) cover separate
  user limits, invalid-token handling, proxy-header safety, health checks, and
  concurrency limits.
- [Backup tests](../tests/test_phase4_backups.py#L35) cover creating,
  verifying, and restoring a local backup. The
  [tamper test](../tests/test_phase4_backups.py#L96) confirms changed encrypted
  data is rejected.

**Suggested reading order:** `app/main.py` -> `rate_limiter.py` -> Nginx ->
firewall/Fail2ban -> `crypto_utils.py` -> `backup.py` -> `restore.py` -> tests.
You do not need to understand every implementation detail to explain the main
idea of each component.

## Opening

**Presenter:**  
"Hello. My presentation is about Phase 4 of HomeSenseBackend. Phase 4 focuses
on availability and disaster recovery.

"Availability means keeping the service usable when it is busy or under
pressure. Disaster recovery means having a safe way to recover data if the
server or its data is lost."

## Explain the problem

**Presenter:**  
"A web service can become unavailable if too many requests arrive at once, if
an expensive operation uses too much CPU or memory, or if important data is
lost.

"Phase 4 adds two protections. First, it limits excessive requests. Second,
it creates encrypted backups and checks that those backups can be verified and
restored."

## Explain the request protection

**Presenter:**  
"A request first reaches the edge server, Nginx. Nginx is the public front
door: it can reject excessive traffic before it reaches the Python
application.

"If an allowed request reaches the application, FastAPI checks it again. The
application can apply different limits to login, image analysis, raycasting,
weather, and other routes. Some expensive operations also have a limit on how
many can run at the same time.

"A request that exceeds a limit receives HTTP 429. That status means 'too many
requests.' The response can include a Retry-After value telling the client
when to try again."

**[Optional: show the rate-limit test names or the test output. Do not claim a
live production request was tested unless you actually tested one.]**

## Explain the backup and recovery

**Presenter:**  
"The backup process collects selected application data and, in production,
the MongoDB database. It compresses the data, encrypts it, creates checksums,
and copies the backup to a separate destination.

"Encryption protects the backup from being read by someone who does not have
the key. Checksums help detect accidental damage or tampering. The restore
process checks the backup before extracting its contents.

"The key is essential. If the encryption key is lost, the backup cannot be
decrypted, so the real production key must be stored securely with a separate
recovery copy."

## Live Windows proof

**Presenter:**  
"I will now show a local test using temporary sample data. This does not use a
production database or overwrite a real backup."

**[Run the Phase 4 test command.]**

**Presenter:**  
"The test suite reports 14 passing tests. These cover request limiting and
backup behavior, including the handling of tampered data."

**[If time allows, run the temporary backup creation and verify-only steps
from Phase 3 of `PHASE4_IMPLEMENTATION_GUIDE.md`. Show the JSON output.]**

**Presenter:**  
"The backup tool reports success. The verify-only restore reports that it
verified the backup and its file checks. Verify-only means it checks the
backup without replacing a database."

**[If time allows, run the tamper-copy test from the Presentation demo section
of `PHASE4_IMPLEMENTATION_GUIDE.md`. It is expected to return an error.]**

**Presenter:**  
"This error is expected: I changed a byte in a copy of the encrypted archive,
and the program detected that its checksum no longer matched. The original
demo backup was not changed."

## Explain what is not being demonstrated

**Presenter:**  
"This Windows demo proves the local code paths work with sample data. It does
not prove that production MongoDB recovery, cloud storage, or Linux server
configuration has been completed.

"Nginx, the firewall, Fail2ban, and the nightly systemd timer are deployment
components for the Linux server. They need to be validated there. The
15-minute recovery objective is a target, not a result we can claim from a
small local sample. It must be measured in a realistic staging recovery
exercise."

## Closing

**Presenter:**  
"To summarize, Phase 4 helps protect the service from excessive requests and
provides an encrypted, integrity-checked backup and recovery path. The local
tests provide evidence for the application behavior. A full production
readiness claim still requires a Linux deployment and a measured recovery
drill. Thank you."

## Simple answers to likely questions

**What does HTTP 429 mean?**  
"The client sent more requests than the configured limit allows."

**Why have both Nginx and application limits?**  
"Nginx can stop excess traffic before it reaches Python. The application can
apply limits based on the route and, when safe, the authenticated user."

**Why encrypt backups?**  
"A backup can contain private application data. Encryption makes the contents
unreadable without the correct key."

**What does verify-only do?**  
"It checks the backup and its contents without restoring the database or
replacing live files."

**Does `rto_met: true` prove production recovery takes less than 15 minutes?**  
"No. It means that particular test run was under the configured time limit.
A production claim needs a measured end-to-end recovery using realistic data
and infrastructure."

**Were the Linux firewall and Nginx settings tested on Windows?**  
"No. They must be validated on the target Linux host."

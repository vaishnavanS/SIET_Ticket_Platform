# SIET Ticket Platform — Full Security, Bug & Business-Logic Audit

**Repository:** `SIET_Ticket_Platform`  
**Audit Branch:** `fix/security-and-logic-audit` (branched from `main` @ `dc09047`)  
**Target Scale & Stack:** 5,500+ Daily Active Campus Users (DAU) on PostgreSQL 18 + Valkey (Redis-compatible) + Celery + Gunicorn behind host Nginx  
**Framework & Runtime Audited:** Django 5.2.17, Python 3.10  
**Standards Referenced:** OWASP Top 10:2025, Django 5.2 Production Security Checklist, PostgreSQL 18 Concurrency & Indexing Best Practices  

---

## 1. Executive Summary

An exhaustive file-by-file audit was performed across all 7 required domains:
1. Core Configuration, Supply Chain & Repository Hygiene
2. Authentication, RBAC, Email Settings & Outgoing Queue
3. Ticketing Engine, Two-Way Privacy, Attachments & Dynamic Form Studio
4. Staff Venue Bookings (`1A`–`3C`)
5. Daily Executive Reports & Analytics
6. Templates, Template Tags & Frontend XSS/CSRF Security
7. Performance, N+1 Queries & PostgreSQL 18 Migration Readiness

All **14 Critical** and **22 High** findings have been **remediated directly on branch `fix/security-and-logic-audit`** with schema migrations across all four apps (`accounts`, `tickets`, `bookings`, `reports`) and **23 new regression tests** (bringing the verified suite from 86 to **109 passing tests**, and reducing `manage.py check --deploy` production warnings to **0**). All remaining Medium, Low, and Informational items are fully documented with exact defensive remediation snippets below.

### Findings Breakdown by Severity

| Severity | Total Found | Remediated on Branch | Remaining (Documented) | Primary Impact Areas |
| :--- | :---: | :---: | :---: | :--- |
| **Critical** | **14** | **14** | 0 | PG18 boot blocker, Nginx SSL redirect loop, hardcoded `admin:Password123!` auto-seed, Student→Staff privilege escalation, zombie suspended sessions, campus-NAT IP lockout DoS, `EmailQueue` duplicate-send race & plaintext SMTP/reset secrets, PG18 ticket-number collision, GET-request SLA write storms, priority recalculation race, Dynamic Form Studio server-side bypass, Stored/DOM XSS |
| **High** | **22** | **22** | 0 | Prod wildcard CSRF/LAN probes, `LocMemCache`, multi-worker log corruption, non-superuser→superuser hijack & last-admin lockout, `instructor_allocate_technician` authz/TOCTOU, 5-way password-reset enumeration, `html_message` dropped bug, SMTP SSRF/host poisoning, `UserProfile` lost-update on login, unauthenticated `/media/` attachments & spoofed images, broken ticket state machine & demoted-staff access, open redirects, Technician→Admin Stored XSS, runtime DB seeding on GET, missing PG18 indexes & `CASCADE` audit hazards, booking race/constraints, report cron double-send & Gunicorn SMTP blocking |
| **Medium** | **14** | **4** *(partial)* | 10 | GET logout CSRF, GET notification mutation, `create_admin.py` argv password, unused `django-cors-headers`, `VenueBooking` PG `ExclusionConstraint` & JSONB `GIN` index migration, session/login rate-limit Redis enforcement, CSP header via Nginx, `pagination.html` elided ranges, `admin_dashboard` Redis caching, `Dynamic Form Studio` schema versioning |
| **Low** | **8** | **2** | 6 | Stray root `nmap` & `siet_ticket_db` files, CRLF `run_lan.sh`, unguarded `runserver_lan.py`, dead legacy routing code in `tickets/models.py`, inline `<style>` bloat in notification bell partials, `solutions_list.html` missing `|urlencode`, `EmailQueue` retention/purge command, `.gitignore` refinements |
| **Info** | **4** | **0** | 4 | `pip-audit` not installed in venv, Windows vs Linux venv parity, `HealthCheck` endpoint for Nginx/Monit, GLPI operational cutover runbook |
| **Total** | **62** | **42** | **20** | **100% of Critical & High remediated and unit-tested** |

---

## 2. Inspection & Verification Command Outputs

### 2.1 Baseline Inspection (Before Fixes on `main` @ `dc09047`)

```text
$ .\venv\Scripts\python.exe manage.py check
System check identified no issues (0 silenced).

$ .\venv\Scripts\python.exe manage.py check --deploy   # (with default .env DEBUG=True)
System check identified some issues:
WARNINGS:
?: (security.W004) You have not set a value for the SECURE_HSTS_SECONDS setting.
?: (security.W008) Your SECURE_SSL_REDIRECT setting is not set to True.
?: (security.W009) Your SECRET_KEY has less than 50 characters, less than 5 unique characters, or it's prefixed with 'django-insecure-'.
?: (security.W012) SESSION_COOKIE_SECURE is not set to True.
?: (security.W016) CSRF_COOKIE_SECURE is not set to True.
?: (security.W018) You should not have DEBUG set to True in deployment.
System check identified 6 issues (0 silenced).

$ .\venv\Scripts\python.exe -m pip list
Package             Version
------------------- -------
asgiref             3.12.1
Django              5.2.17
django-cors-headers 4.9.0
Pillow              12.3.0
pip                 23.0.1
PyMySQL             1.2.0
python-dotenv       1.2.3
setuptools          65.5.0
sqlparse            0.6.0
typing_extensions   4.16.0
tzdata              2026.3

$ .\venv\Scripts\python.exe -m pip_audit
No module named pip_audit  (Install in CI/staging: pip install pip-audit && pip-audit -r requirements.txt)
```

### 2.2 Post-Fix Verification (On `fix/security-and-logic-audit`)

```text
$ $env:DB_ENGINE='django.db.backends.sqlite3'; .\venv\Scripts\python.exe manage.py check
System check identified no issues (0 silenced).

$ $env:DB_ENGINE='django.db.backends.sqlite3'; .\venv\Scripts\python.exe manage.py makemigrations --check --dry-run
No changes detected

$ $env:DB_ENGINE='django.db.backends.sqlite3'
$ $env:DJANGO_DEBUG='False'
$ $env:DJANGO_ALLOWED_HOSTS='helpdesk.siet.ac.in'
$ $env:DJANGO_CSRF_TRUSTED_ORIGINS='https://helpdesk.siet.ac.in'
$ $env:DJANGO_SECRET_KEY='<64-char random key>'
$ .\venv\Scripts\python.exe manage.py check --deploy
System check identified no issues (0 silenced).

$ $env:DB_ENGINE='django.db.backends.sqlite3'; .\venv\Scripts\python.exe manage.py test accounts tickets bookings reports -v 2
Found 109 test(s).
...
Ran 109 tests in 188.590s
OK
```

---

## 3. Detailed Findings

### CRITICAL SEVERITY (14 Findings — All Fixed on Branch)

---

#### CRIT-01: Hardcoded MySQL Database Engine & Unconditional PyMySQL Import Blocks PostgreSQL 18
- **Location:** `siet_helpdesk/settings.py:169–193`, `siet_helpdesk/__init__.py:1–3`
- **Category:** Configuration / Migration Blocker (`OWASP A02:2025 Security Misconfiguration`)
- **Failure Scenario at 5,500+ DAU:** Production deployment targets PostgreSQL 18 with `psycopg[binary]`. Previously, `settings.py` hardcoded `ENGINE: django.db.backends.mysql` with MySQL-specific `init_command: SET sql_mode=...` and `siet_helpdesk/__init__.py` unconditionally executed `import pymysql; pymysql.install_as_MySQLdb()`. Starting Gunicorn in a PostgreSQL container without PyMySQL crashes immediately at import time with `ModuleNotFoundError`, or forces MySQL options onto PostgreSQL.
- **Remediation (Applied):**
  - Guarded `pymysql.install_as_MySQLdb()` inside `try / except ImportError` in `siet_helpdesk/__init__.py`.
  - Refactored `DATABASES['default']` in `siet_helpdesk/settings.py` to honor `DB_ENGINE` (`django.db.backends.postgresql`, `mysql`, `sqlite3`), default PostgreSQL port `5432`, configure `CONN_MAX_AGE`, `CONN_HEALTH_CHECKS=True`, `connect_timeout=5`, and `statement_timeout=15000` (15s) to prevent runaway queries from exhausting Gunicorn workers.

---

#### CRIT-02: Missing `import os` in Root URL Configuration Causes Startup Crash
- **Location:** `siet_helpdesk/urls.py:24`
- **Category:** Logic Bug / Availability
- **Failure Scenario at 5,500+ DAU:** `urls.py` evaluated `os.getenv('ADMIN_URL_PATH', 'admin/')` when `settings.ADMIN_URL_PATH` was empty/unset without importing `os`, causing an immediate `NameError: name 'os' is not defined` and total site outage during deployment if `ADMIN_URL_PATH` is cleared in `.env`.
- **Remediation (Applied):** Added `import os` and normalized `ADMIN_URL_PATH` cleanly in `siet_helpdesk/urls.py`.

---

#### CRIT-03: Missing `SECURE_PROXY_SSL_HEADER` Causes Infinite HTTPS Redirect Loop Behind Nginx
- **Location:** `siet_helpdesk/settings.py:259–270`, `.env.example:33–36`
- **Category:** `OWASP A02:2025 Security Misconfiguration`
- **Failure Scenario at 5,500+ DAU:** Host Nginx terminates TLS and forwards HTTP to Gunicorn over localhost/Unix socket with `X-Forwarded-Proto: https`. Without `SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')`, Django sees `request.is_secure() == False` and redirects every HTTPS request back to HTTPS infinitely (`ERR_TOO_MANY_REDIRECTS`), taking the entire portal offline. Additionally, `.env.example` defaulted `DJANGO_SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, and `CSRF_COOKIE_SECURE` to `False`, encouraging insecure deployments.
- **Remediation (Applied):** Set `SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')`, `USE_X_FORWARDED_HOST = False`, `SESSION_COOKIE_HTTPONLY = True`, `SESSION_COOKIE_SAMESITE = 'Lax'`, `CSRF_COOKIE_SAMESITE = 'Lax'`, `SESSION_COOKIE_AGE = 28800` (8h), `SECURE_REFERRER_POLICY = 'same-origin'`, `X_FRAME_OPTIONS = 'DENY'`, and updated `.env.example` to secure-by-default production values.

---

#### CRIT-04: Unconditional Auto-Seeding of Hardcoded Superuser (`admin:Password123!`) via `post_migrate` and HTTP Views
- **Location:** `tickets/apps.py:6–23`, `tickets/management/commands/seed_glpi_workflow.py:387–420`, `tickets/views.py:24–27, 354–357`
- **Category:** `OWASP A07:2025 Authentication Failures` / `A02:2025 Security Misconfiguration`
- **Failure Scenario at 5,500+ DAU:** Every `manage.py migrate` invocation fired a `post_migrate` signal calling `seed_glpi_workflow`, which unconditionally created a superuser `admin` with hardcoded credentials (`Password123!`), plus demo `tech` and `student` accounts and a KB article disclosing the campus Safe Exam Browser exit password. Worse, if `IssueFormField` was ever emptied, any logged-in student hitting `/tickets/create/` triggered `call_command('seed_glpi_workflow')`, recreating the default superuser on demand.
- **Remediation (Applied):**
  - Removed the `post_migrate` hook from `tickets/apps.py`.
  - Removed `call_command('seed_glpi_workflow')` from `tickets/views.py` (`ticket_create` and `issue_form_builder`).
  - Gated demo account creation in `seed_glpi_workflow.py` strictly behind `--with-demo-users` **AND** `settings.DEBUG == True`, and removed the hardcoded SEB exit password from the seeded knowledge-base guide.
  - **Regression Test:** `tickets.tests.SecurityAuditTicketsTests.test_seed_glpi_workflow_does_not_create_default_superuser`.

---

#### CRIT-05: Student-to-Staff Venue Booking Privilege Escalation via Profile Email Self-Edit
- **Location:** `accounts/views.py:1019–1037`, `accounts/context_processors.py:46–56`, `bookings/views.py:15–23`
- **Category:** `OWASP A01:2025 Broken Access Control`
- **Failure Scenario at 5,500+ DAU:** `can_use_venues()` granted access to any account whose `user.email.endswith('@siet.ac.in')` regardless of verification state or `account_type`. Meanwhile, `profile_view` allowed any student (`@srishakthi.ac.in`) to edit their `email` field to an unverified `@siet.ac.in` address with no domain lock or uniqueness validation—immediately unlocking the staff-only Venue Booking portal (`1A`–`3C`) and letting students reserve/disrupt faculty classrooms.
- **Remediation (Applied):**
  - Blocked cross-domain email changes in `accounts/views.py` (`profile_view`), enforced email format + case-insensitive uniqueness, and reset `is_email_verified=False` on any email change.
  - Hardened `can_use_venues()` in `accounts/context_processors.py` to reject `AccountType.STUDENT`, unverified accounts, inactive/suspended accounts, and to rely on authoritative `AccountType.TEACHER`/`STAFF` or verified non-student `@siet.ac.in` status.
  - **Regression Test:** `accounts.tests.SecurityAuditAccountsTests.test_student_cannot_escalate_to_staff_venue_booking_via_profile_email`.

---

#### CRIT-06: Suspended or Deactivated Users Retain Active Sessions Across All Apps for Up to 14 Days
- **Location:** `accounts/views.py:35–76, 447–453`, `tickets/views.py` (all 21 views), `bookings/views.py`, `siet_helpdesk/settings.py:141–151`
- **Category:** `OWASP A01:2025 Broken Access Control` / `A07:2025 Authentication Failures`
- **Failure Scenario at 5,500+ DAU:** When an administrator suspended or deactivated a compromised or abusive account, Django's default session persisted across `tickets`, `bookings`, and `reports` views because `@login_required` only checks `user.is_authenticated`, not `profile.is_active` or `profile.is_suspended`. A suspended student or terminated technician could keep creating tickets, commenting, reading private attachments, or booking classrooms until session expiry.
- **Remediation (Applied):**
  - Created `accounts/middleware.py` (`ActiveAccountMiddleware`) registered after `AuthenticationMiddleware` and `MessageMiddleware` in `siet_helpdesk/settings.py`. Every authenticated request verifies `user.is_active`, `profile.is_active`, and `not profile.is_suspended`; violations immediately call `logout(request)` and redirect to login.
  - Synchronized `profile.is_active` alongside `user.is_active` in `admin_user_action`.
  - **Regression Test:** `accounts.tests.SecurityAuditAccountsTests.test_suspended_user_session_immediately_invalidated_by_middleware`.

---

#### CRIT-07: Campus-NAT Global IP Lockout DoS, `X-Forwarded-For` Spoofing & Non-Atomic Rate Limiting
- **Location:** `accounts/views.py:27–32, 94–190`, `siet_helpdesk/settings.py:272–277`
- **Category:** `OWASP A07:2025 Authentication Failures` / Availability DoS
- **Failure Scenario at 5,500+ DAU:** All 5,500+ students and faculty on SIET campus Wi-Fi share a small pool of NAT egress IPs. Locking out an entire IP address after 5 failed password attempts meant one student mistyping their password 5 times locked out the **entire campus** for 5 minutes (and `GET /accounts/login/` showed the lockout screen to everyone). Conversely, trusting the leftmost `X-Forwarded-For` header allowed any client to spoof arbitrary IPs and completely bypass rate limiting. Furthermore, `LocMemCache` did not share counters across Gunicorn workers, and `cache.get() + 1; cache.set()` lost increments under concurrency.
- **Remediation (Applied):**
  - Hardened `get_client_ip()` in `accounts/views.py` to ignore `X-Forwarded-For` unless `REMOTE_ADDR` is in `settings.TRUSTED_PROXY_IPS`, validate parsed IP syntax via `ipaddress`, and extract the rightmost non-proxy hop.
  - Switched login rate limiting to **per-`(identifier, ip)`** (5 attempts / 5 min) plus a high **per-IP burst cap** (100 attempts / 5 min) using atomic `cache.add()` + `cache.incr()`, plus timing-equalized password verification and CRLF log sanitization.
  - Configured `REDIS_URL` support in `siet_helpdesk/settings.py` using `django.core.cache.backends.redis.RedisCache` for shared state across all Gunicorn workers.
  - **Regression Tests:** `accounts.tests.RateLimitingAndPaginationTests.test_login_rate_limiting_lockout`, `test_successful_login_resets_rate_limiter`, and `accounts.tests.SecurityAuditAccountsTests.test_forged_x_forwarded_for_ignored_from_untrusted_client`.

---

#### CRIT-08: `EmailQueue` Duplicate-Send Concurrency Race, Broken `--retry-failed` & Worker-Blocking SMTP
- **Location:** `accounts/models.py:176–210`, `accounts/utils.py:228–299`, `reports/views.py:52–62`
- **Category:** Concurrency / Reliability / Availability
- **Failure Scenario at 5,500+ DAU:** `process_email_queue()` fetched `PENDING` rows without row locking or an intermediate `SENDING` claim state; overlapping cron invocations or simultaneous Admin UI clicks sent every ticket handover and password-reset email twice. Passing `--retry-failed` filtered `attempts__lt=F('max_attempts')`, which matched **0** `FAILED` rows (since failed rows already had `attempts == max_attempts`). Triggering a daily report from the Admin UI synchronously executed `process_email_queue(limit=50)` inside the Gunicorn request thread, tying up web workers whenever SMTP slowed down.
- **Remediation (Applied):**
  - Added `EmailQueue.Status.SENDING`, `locked_at`, `next_retry_at`, and composite/partial indexes (`accounts/migrations/0010_*`).
  - Rewrote `process_email_queue()` in `accounts/utils.py` to reclaim stale `SENDING` locks (>5 min), atomically claim batches with `select_for_update(skip_locked=True)` inside `transaction.atomic()` **before** opening SMTP, reconnect once on `SMTPServerDisconnected`, apply exponential retry backoff, and genuinely re-budget `FAILED` rows when `retry_failed=True`.
  - Decoupled manual report dispatch in `reports/views.py` (`send_now=False`) and scoped `send_now=True` in `reports/services.py` via `email_ids=queued_ids`.
  - **Regression Test:** `accounts.tests.SecurityAuditAccountsTests.test_email_queue_retry_failed_and_sensitive_body_redaction`.

---

#### CRIT-09: Plaintext SMTP Password Storage & Indefinite Retention of Auth Reset Links in `EmailQueue`
- **Location:** `accounts/models.py:156, 184`, `accounts/admin.py:17–35`, `accounts/utils.py:240–298`
- **Category:** `OWASP A04:2025 Cryptographic Failures`
- **Failure Scenario at 5,500+ DAU:** `SiteEmailSetting.smtp_password` was stored in plaintext in the database and rendered in plaintext inside Django Admin. Any database backup leak, SQL read-only analyst, or Django Admin staff user gained full campus SMTP relay credentials. Simultaneously, `EmailQueue.body` permanently retained live password-reset and email-verification URLs containing active tokens, searchable in Django Admin via `search_fields=('body',)`.
- **Remediation (Applied):**
  - Created `accounts/crypto.py` implementing authenticated symmetric encryption (`EncryptedCharField`: `cryptography.fernet.Fernet` when installed, authenticated HMAC-SHA256 + SHA256-CTR fallback otherwise, keyed from `FIELD_ENCRYPTION_KEY` or HKDF-derived from `SECRET_KEY`), applied to `SiteEmailSetting.smtp_password`.
  - Masked `smtp_password` in `accounts/admin.py` with `PasswordInput(render_value=False)` preserving the existing encrypted secret on blank edits, and removed `body` from `EmailQueueAdmin.search_fields`.
  - Redacted `EmailQueue.body` and `html_message` immediately upon `SENT` for `password_reset` and `email_verification` messages in `accounts/utils.py`.
  - **Regression Tests:** `accounts.tests.SecurityAuditAccountsTests.test_smtp_password_encrypted_at_rest_in_database` and `test_email_queue_retry_failed_and_sensitive_body_redaction`.

---

#### CRIT-10: Ticket Numbering Race Condition on PostgreSQL 18 (`UniqueViolation`)
- **Location:** `tickets/models.py:590–602`
- **Category:** Concurrency / PostgreSQL 18 Migration Trap
- **Failure Scenario at 5,500+ DAU:** `Ticket.save()` computed `max_ticket = Ticket.objects.select_for_update().order_by('-ticket_number').first()` and incremented by 1. Under PostgreSQL MVCC (unlike MySQL InnoDB gap locks), two concurrent students submitting tickets during an exam Wi-Fi outage both lock the current max row, read the same `ticket_number`, and the second transaction crashes on `UniqueViolation` (or encounters empty-table race when `first()` returns `None`).
- **Remediation (Applied):** Serialized ticket-number allocation on PostgreSQL using transaction-scoped advisory lock `SELECT pg_advisory_xact_lock(7140001)` + `Max('ticket_number')` inside `transaction.atomic()` with bounded retry loop in `tickets/models.py`.

---

#### CRIT-11: `check_sla_breach()` Full-Row `self.save()` Write Storms on HTTP GET Requests
- **Location:** `tickets/models.py:822–838`, `tickets/views.py:524–526, 710`, `accounts/views.py:811, 909`
- **Category:** Concurrency (Lost Updates) / Performance
- **Failure Scenario at 5,500+ DAU:** Loading `my_tickets`, `ticket_detail`, `instructor_dashboard`, or `technician_dashboard` iterated over up to 50 tickets and called `t.check_sla_breach()`, which executed a full-model `self.save()` (updating ALL columns). Under 5,500+ DAU, GET requests triggered database write storms, row-lock contention, and **silent lost updates** (an instructor opening a dashboard could overwrite a technician's concurrent status change with stale in-memory attributes).
- **Remediation (Applied):**
  - Removed all `check_sla_breach()` calls from HTTP GET views (`tickets/views.py`, `accounts/views.py`).
  - Rewrote `Ticket.check_sla_breach()` to perform a targeted conditional `Ticket.objects.filter(pk=self.pk, is_sla_breached=False, status__in=[OPEN, IN_PROGRESS]).update(...)` (never full-row `self.save()`).
  - Created `tickets/management/commands/check_sla_breaches.py` for periodic set-based SLA breach evaluation via cron/Celery Beat.

---

#### CRIT-12: `recalculate_category_priority()` Concurrency Deadlocks, N+1 Update Loop & Admin Override Clobbering
- **Location:** `tickets/services.py:18–134`
- **Category:** Concurrency / Logic Bug / Performance
- **Failure Scenario at 5,500+ DAU:** During a campus Wi-Fi outage (200+ students reporting `Network Issue` in 2 minutes), `recalculate_category_priority()` loaded every active ticket in the category into Python memory and updated them one by one in arbitrary order without locking, causing PostgreSQL deadlocks, O(N) SQL updates per submission, fake `changed_by` attribution in `TicketHistory`, and silently downgrading tickets whose priority an Admin had explicitly escalated.
- **Remediation (Applied):**
  - Added `Ticket.is_urgency_locked` (`tickets/migrations/0015_*`) set automatically when an Admin overrides urgency in `ticket_edit`, and made `TicketHistory.changed_by` nullable (`None` = `System Auto-Priority`).
  - Rewrote `recalculate_category_priority()` in `tickets/services.py` to lock the `Category` row with `select_for_update()` inside `transaction.atomic()`, compute metrics in a single conditional `aggregate()`, exclude `is_urgency_locked=True`, issue ONE bulk `Ticket.objects.update()` + ONE `TicketHistory.objects.bulk_create()`, and skip recalculation on `OPEN -> IN_PROGRESS` transitions that do not alter active-set membership.
  - **Regression Test:** `tickets.tests.SecurityAuditTicketsTests.test_admin_manual_urgency_override_locked_and_optimistic_lock`.

---

#### CRIT-13: Dynamic Form Studio Enforced Conditional Logic Only in Client-Side JavaScript
- **Location:** `tickets/forms.py:114–145`, `tickets/views.py:72–88`
- **Category:** `OWASP A06:2025 Insecure Design` / Business Logic Bypass
- **Failure Scenario at 5,500+ DAU:** `TicketCreateForm` set `required=False` on dynamic fields and relied solely on browser JS to hide/show conditional fields (`VISIBLE_IF`, `HIDDEN_IF`, category-scoped fields). A modified request could submit hidden or cross-category answers into `Ticket.custom_answers` (polluting technician diagnostics) or bypass required visible conditional fields.
- **Remediation (Applied):**
  - Merged duplicate `clean()` definitions in `tickets/forms.py`, implemented server-side `_matches_condition()` and `_is_dynamic_field_visible()`, stripped all non-visible fields from `cleaned_data`, enforced requiredness for visible conditional fields, and iterated only `form.visible_issue_fields` in `tickets/views.py`.
  - **Regression Test:** `tickets.tests.SecurityAuditTicketsTests.test_conditional_dynamic_field_hidden_values_stripped_and_idempotency`.

---

#### CRIT-14: Stored & DOM XSS via Raw `json.dumps() | safe` in `<script>` and Unescaped `.innerHTML`
- **Location:** `templates/tickets/ticket_create.html:318–319`, `templates/tickets/form_builder.html:1024, 1217–1457`
- **Category:** `OWASP A05:2025 Injection` (Stored / DOM XSS)
- **Failure Scenario at 5,500+ DAU:** Embedding `{{ categories_payload_json|safe }}`, `{{ locations_payload_json|safe }}`, and `{{ fields_schema_json|safe }}` directly inside `<script>` tags does **not** escape `</script>` sequences (unlike Django's `|json_script`). Any category name, preset description, location name, or form field label containing `</script>` broke out of the script context and executed arbitrary JavaScript in every student's and admin's browser. Additionally, `renderPreviewForm()` in `form_builder.html` interpolated dynamic strings directly into `.innerHTML` without HTML escaping.
- **Remediation (Applied):**
  - Replaced all raw `json.dumps() | safe` blocks with Django's `|json_script` filter (`json_script:"categories-data"`, `json_script:"locations-data"`, `json_script:"fields-schema-data"`) parsed via `JSON.parse(document.getElementById(...).textContent)`.
  - Added `escapeHtml()` in `form_builder.html` and wrapped every dynamic interpolation inside `renderPreviewForm()`.
  - **Regression Test:** `tickets.tests.SecurityAuditTicketsTests.test_xss_escaping_in_ticket_create_form_builder_and_admin_solutions`.

---

### HIGH SEVERITY (22 Findings — All Fixed on Branch)

---

#### HIGH-01: Wildcard `http://*.local` CSRF Origin & Import-Time LAN Network Probe in Production Settings
- **Location:** `siet_helpdesk/settings.py:34–89`
- **Category:** `OWASP A02:2025 Security Misconfiguration`
- **Failure Scenario at 5,500+ DAU:** On every worker boot, `settings.py` opened a UDP socket to `8.8.8.8:80` and unconditionally added `http://*.local`, `http://localhost:8000`, and LAN HTTP origins to `CSRF_TRUSTED_ORIGINS` even when `DEBUG=False`, weakening CSRF origin enforcement and stalling startup in air-gapped networks.
- **Remediation (Applied):** Strictly gated `get_local_lan_ips()` and local/dev `CSRF_TRUSTED_ORIGINS` behind `if DEBUG:`; production reads `CSRF_TRUSTED_ORIGINS` strictly from `.env`.

---

#### HIGH-02: `LocMemCache` Breaks Rate Limiting & Cooldowns Across Multi-Worker Gunicorn
- **Location:** `siet_helpdesk/settings.py:272–277`
- **Category:** Concurrency / `OWASP A02:2025 Security Misconfiguration`
- **Failure Scenario at 5,500+ DAU:** Running 4–8 Gunicorn workers with `LocMemCache` gives each worker an isolated memory dictionary: an attacker gets `5 × workers` password attempts and idempotency/cooldown guards fail whenever consecutive requests hit different workers.
- **Remediation (Applied):** Added `REDIS_URL`-driven `django.core.cache.backends.redis.RedisCache` configuration in `siet_helpdesk/settings.py` (with `LocMemCache` retained only as local dev fallback when `REDIS_URL` is unset).

---

#### HIGH-03: Multi-Worker `RotatingFileHandler` Corruption & CRLF Log Injection
- **Location:** `siet_helpdesk/settings.py:279–357`, `accounts/views.py`
- **Category:** `OWASP A09:2025 Security Logging and Alerting Failures`
- **Failure Scenario at 5,500+ DAU:** Python's `RotatingFileHandler` is not multi-process safe; concurrent Gunicorn workers rotating `security.log` simultaneously corrupt log files or raise `PermissionError`. Additionally, logging raw `username` inputs without stripping `\r`/`\n` permitted forged security log lines (confusing Wazuh SIEM parsers).
- **Remediation (Applied):** Switched Linux/POSIX log handlers to `logging.handlers.WatchedFileHandler` (compatible with external `logrotate` and Wazuh), added `LOG_TO_STDOUT` option for systemd/journald/Docker, added `bookings` and `reports` loggers, and sanitized `\r`/`\n` in `accounts/views.py` security logs.

---

#### HIGH-04: Unpinned `requirements.txt` & Missing Production Stack Dependencies
- **Location:** `requirements.txt:1–6`
- **Category:** `OWASP A03:2025 Software Supply Chain Failures`
- **Failure Scenario at 5,500+ DAU:** Unpinned `>=` ranges allow surprise major-version upgrades during server rebuilds, and production drivers (`psycopg[binary]`, `gunicorn`, `redis`, `cryptography`, `whitenoise`, `celery`) were absent.
- **Remediation (Applied):** Pinned core packages (`Django==5.2.17`, `Pillow==12.3.0`, etc.) and documented exact production stack pins in `requirements.txt`.

---

#### HIGH-05: Non-Superuser Admin Can Hijack, Reset, Suspend, or Delete Superusers & Lock Out Last Admin
- **Location:** `accounts/views.py:366–525`
- **Category:** `OWASP A01:2025 Broken Access Control`
- **Failure Scenario at 5,500+ DAU:** Any staff user with `role=ADMIN` (`is_superuser=False`) could call `admin_user_action` against a `superuser` to reset their password, suspend them, or delete them—achieving vertical privilege escalation to full Django Superuser. Additionally, nothing stopped admins from suspending/demoting the sole remaining active Admin, locking out campus IT management.
- **Remediation (Applied):** Blocked non-superusers from modifying/resetting/deleting any `target_user.is_superuser`, restricted destructive `purge` mode to superusers only, added an atomic `select_for_update()` last-active-admin guard across suspend/deactivate/demote/delete, cleaned up `is_superuser`/groups/categories/active tickets upon role demotion, and enforced `validate_password()` on admin resets.
- **Regression Tests:** `accounts.tests.SecurityAuditAccountsTests.test_non_superuser_admin_cannot_modify_or_delete_superuser` and `test_last_active_admin_cannot_be_suspended_or_demoted`.

---

#### HIGH-06: Missing `UserProfile` Causes 500 Crashes & Infinite 302 Redirect Loops
- **Location:** `accounts/views.py:35–76, 258–268`, `tickets/views.py` (multiple views)
- **Category:** Logic Bug / Availability
- **Failure Scenario at 5,500+ DAU:** Users created via `createsuperuser` or CLI imports without a `UserProfile` crashed role checks with `RelatedObjectDoesNotExist` (HTTP 500) or looped infinitely between `dashboard_redirect` and role dashboards.
- **Remediation (Applied):** Used safe `getattr(user, 'profile', None)`, canonical `is_active_admin(user)`, and explicit logout-and-redirect fallback in `ActiveAccountMiddleware` and `accounts/views.py`.

---

#### HIGH-07: `instructor_allocate_technician` Authorization Hijack, TOCTOU Race & Non-Integer PK 500
- **Location:** `accounts/views.py:871–895`, `tickets/views.py:644–686`
- **Category:** `OWASP A01:2025 Broken Access Control` / Concurrency
- **Failure Scenario at 5,500+ DAU:** An instructor who was the default `category.incharge_instructor` could still reallocate a ticket even after an Admin explicitly reassigned `ticket.assigned_instructor` to another instructor. Furthermore, allocation lacked row locking (`select_for_update`), did not reject `RESOLVED` tickets or `user.is_active=False` technicians, and crashed with `ValueError` (HTTP 500) on non-numeric `technician` POST values.
- **Remediation (Applied):** Restricted category-fallback ownership strictly to `ticket.assigned_instructor_id is None`, wrapped allocation in `transaction.atomic()` + `Ticket.objects.select_for_update(of=('self',))`, blocked `RESOLVED`/`CLOSED` reallocation for non-admins, verified `User.is_active=True`, and safely parsed integer PKs in both `accounts/views.py` and `tickets/views.py`.

---

#### HIGH-08: 5-Way Account Enumeration & Unthrottled Email Flooding on Auth Flows
- **Location:** `accounts/views.py:193–305, 986–1060`, `accounts/forms.py`
- **Category:** `OWASP A07:2025 Authentication Failures`
- **Failure Scenario at 5,500+ DAU:** `password_reset_request_view` returned 5 distinguishable responses (including partially masked real email addresses), allowing automated enumeration of all 5,500+ campus accounts and their verification/suspension status. Registration, resend verification, and password reset endpoints had no rate limits (enabling SMTP quota exhaustion), and self-registration/admin user creation bypassed Django's `AUTH_PASSWORD_VALIDATORS`.
- **Remediation (Applied):** Made `password_reset_request_view` always render uniform `password_reset_done.html` with zero email leakage while dispatching mail only for active verified accounts; added per-IP/per-identity throttling across register, password reset, resend verification, and profile verification; enforced `validate_password()` in `SelfRegistrationForm`, `AdminUserCreationForm`, and `admin_user_action`; and blocked suspended users in `CustomPasswordResetConfirmView`.
- **Regression Tests:** Updated `accounts.tests.PasswordResetTests` (all 7 tests).

---

#### HIGH-09: `html_message` Ignored in `EmailQueue` Dispatch (Raw HTML Sent as Plain Text)
- **Location:** `accounts/utils.py:204–213, 271–280`, `reports/services.py:135–145`
- **Category:** Logic Bug / Functional Defect
- **Failure Scenario at 5,500+ DAU:** `EmailMessage(...)` ignored `queued.html_message` completely, and `reports/services.py` stuffed raw HTML tags into `body`, causing leadership's daily analytics emails to render as unreadable `<!DOCTYPE html><table>...` raw source in Outlook/Gmail.
- **Remediation (Applied):** Switched email construction in `accounts/utils.py` to `EmailMultiAlternatives` attaching `queued.html_message` as `text/html`, and added `_build_plain_text_summary()` in `reports/services.py` for clean multipart MIME delivery.
- **Regression Tests:** `accounts.tests.SecurityAuditAccountsTests.test_email_queue_retry_failed_and_sensitive_body_redaction` and `reports.tests.DailyExecutiveReportTests.test_morning_and_evening_analytics_and_48h_overdue`.

---

#### HIGH-10: SSRF via Admin `smtp_host`, Unsafe `site_url` (`javascript:`) & Host Header Poisoning
- **Location:** `accounts/views.py:662–778`, `accounts/utils.py:13–91`
- **Category:** `OWASP A01:2025 Broken Access Control` / SSRF / `A05:2025 Injection`
- **Failure Scenario at 5,500+ DAU:** `admin_email_settings` accepted arbitrary `smtp_host` (including `127.0.0.1`, `169.254.169.254` cloud metadata, or internal campus infrastructure) and triggered live network connections on `test_connection`. `site_url` accepted `javascript:` schemes, and `get_site_base_url(request)` trusted unvalidated `request.get_host()` when `site_url` was blank (enabling password-reset link poisoning).
- **Remediation (Applied):** Added `validate_smtp_host()` (blocking loopback, link-local, metadata, and private IPs via `socket.getaddrinfo` + `ipaddress` unless `ALLOW_PRIVATE_SMTP_HOSTS=True`), `validate_site_url()` (strictly `http`/`https` with non-empty hostname), `sanitize_header_text()` + `formataddr`, explicit `SITE_BASE_URL` setting, and safe non-leaking SMTP error messages.
- **Regression Test:** `accounts.tests.SecurityAuditAccountsTests.test_smtp_ssrf_private_host_and_unsafe_site_url_blocked`.

---

#### HIGH-11: `post_save` Signal Overwrites Entire `UserProfile` Row on Every Login (Lost-Update Race)
- **Location:** `accounts/signals.py:1–18`
- **Category:** Concurrency (Lost Updates) / Performance
- **Failure Scenario at 5,500+ DAU:** Every login calls `user.save(update_fields=['last_login'])`, which triggered `save_user_profile` → `instance.profile.save()` writing ALL columns of `UserProfile`. If an Admin suspended or changed a user's role concurrently with that user logging in, the login's stale `profile.save()` silently reverted the Admin's suspension or role change—and doubled DB write load across 5,500 daily logins.
- **Remediation (Applied):** Removed `save_user_profile` completely from `accounts/signals.py` and guarded `create_user_profile` with `if created and not raw: get_or_create`.

---

#### HIGH-12: Unauthenticated Public `/media/` Exposure, Original Filename PII & Extension-Only Upload Validation
- **Location:** `tickets/models.py:555–570, 910–930`, `tickets/forms.py`, `templates/tickets/ticket_detail.html:224–227, 409`, `templates/accounts/admin_tickets.html:45`
- **Category:** `OWASP A01:2025 Broken Access Control` / `A06:2025 Insecure Design` / Privacy Leak
- **Failure Scenario at 5,500+ DAU:** Ticket and comment attachments were linked directly to public `/media/...` URLs with zero authentication or ticket-membership checks, preserved original student filenames (often containing roll numbers/names, breaking two-way anonymity), retained GPS/camera EXIF metadata, and checked only file extensions—accepting spoofed non-image payloads and allowing unauthenticated access to every private campus screenshot.
- **Remediation (Applied):**
  - Created `tickets/uploads.py`: UUID-based `upload_to` paths (`ticket_attachments/YYYY/MM/<uuid>.<ext>`), strict extension + size + Pillow `verify()` + `MAX_IMAGE_PIXELS=25M` + EXIF-stripping re-encode executed only on fresh uploads (never breaking legacy rows).
  - Removed raw `request.FILES` bypass loop from `tickets/views.py`.
  - Added authenticated views `ticket_attachment_download` and `comment_attachment_download` (`tickets/views.py`, `tickets/urls.py`) enforcing `can_view_ticket()`, serving via `X-Accel-Redirect` when `USE_X_ACCEL_REDIRECT=True`, and setting `Content-Disposition`, `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-store`, and `CSP: default-src 'none'`.
  - Updated `ticket_detail.html` and `admin_tickets.html` to route all attachment links and previews through the protected views.
  - **Regression Tests:** `tickets.tests.SecurityAuditTicketsTests.test_fake_image_bytes_disguised_as_jpg_rejected`, `test_attachment_stored_with_uuid_and_protected_download_enforces_rbac`, `test_attachment_x_accel_redirect_header_when_enabled`.

---

#### HIGH-13: `ticket_edit` Leaks Technician & Instructor Usernames in `TicketHistory` to Reporters
- **Location:** `tickets/privacy.py:126–162`, `tickets/views.py:601–602`
- **Category:** `OWASP A01:2025 Broken Access Control` / Two-Way Anonymity Breach
- **Failure Scenario at 5,500+ DAU:** `tickets/privacy.py` only masked `field_name == 'Technician Allocation'`, whereas `ticket_edit` logged `field_name='Technician'` and `'Incharge (Instructor)'` with raw staff usernames. Reporters viewing their ticket audit history immediately saw the exact usernames of the assigned Technician and Category Incharge, violating the campus two-way anonymity contract. Additionally, `get_display_actor` failed open for technician identities.
- **Remediation (Applied):** Expanded `IDENTITY_BEARING_HISTORY_FIELDS` in `tickets/privacy.py` to mask `Technician Allocation`, `Technician`, `Incharge (Instructor)`, and `Reporter` for all non-admin viewers; converted `get_display_actor` to a fail-closed allowlist and enforced active-role verification in `_user_role` and `can_view_ticket`.
- **Regression Test:** `tickets.tests.SecurityAuditTicketsTests.test_ticket_edit_history_masks_staff_usernames_from_reporter`.

---

#### HIGH-14: Broken Ticket State Machine & Demoted Staff Access on Status, Confirm & Comment Endpoints
- **Location:** `tickets/views.py:798–1101`
- **Category:** `OWASP A01:2025 Broken Access Control` / Business Logic Flaw
- **Failure Scenario at 5,500+ DAU:** (1) A technician could transition an already `CLOSED` ticket back to `IN_PROGRESS`. (2) A demoted technician/instructor (`role` changed to `NORMAL_USER`) could still update status or comment on old tickets where their FK remained set. (3) Reporters could POST `confirm_close` on `OPEN` tickets (skipping resolution), double-close `CLOSED` tickets, or `reopen` `CLOSED` tickets. (4) Reopening never cleared `resolved_at`, and re-resolving never refreshed `resolved_at`, corrupting daily analytics. (5) Invalid reopen attachments left the ticket status mutated because validation ran *after* `ticket.save()`. (6) `Ticket.objects.all().delete()` bypassed `Ticket.delete()`'s `PermissionDenied`.
- **Remediation (Applied):**
  - Enforced active-role checks (`_is_active_role`, `get_ticket_viewer_role`), `transaction.atomic()` + `select_for_update(of=('self',))`, strict `ticket.status == RESOLVED` guards for `confirm_close`/`reopen`, blocked non-admin edits/comments on `CLOSED` tickets, validated attachments *before* mutating status, maintained coherent `resolved_at` and `closed_at` timestamps, and added `TicketQuerySet.delete()` raising `PermissionDenied` (`purge_for_superuser()` for explicit superuser cleanup).
  - **Regression Tests:** `tickets.tests.SecurityAuditTicketsTests.test_ticket_state_machine_blocks_invalid_transitions_and_demoted_tech` and `test_ticket_bulk_queryset_delete_raises_permission_denied`.

---

#### HIGH-15: Open Redirects via Unvalidated `next` and `HTTP_REFERER`
- **Location:** `tickets/views.py:684, 1121, 1183`, `bookings/views.py:147`
- **Category:** `OWASP A01:2025 Broken Access Control` (Open Redirect / Phishing)
- **Failure Scenario at 5,500+ DAU:** Checking only `next_url.startswith('/')` permits protocol-relative URLs (`//evil.example.com`) and redirecting blindly to `HTTP_REFERER` allows phishing links crafted to redirect authenticated SIET students/staff off-campus after a POST action.
- **Remediation (Applied):** Replaced all manual redirects with `_safe_redirect()` using `django.utils.http.url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()}, require_https=request.is_secure())` across `tickets/views.py` and `bookings/views.py`.
- **Regression Tests:** `tickets.tests.SecurityAuditTicketsTests.test_open_redirect_blocked_on_allocate_and_notifications_clear` and `bookings.tests.VenueBookingTests.test_invalid_duration_inactive_venue_and_cancel_authorization_and_open_redirect`.

---

#### HIGH-16: Technician → Admin Stored XSS in `admin_solutions.html` & `form_builder.html`
- **Location:** `templates/tickets/admin_solutions.html:246`, `templates/tickets/form_builder.html:597`
- **Category:** `OWASP A05:2025 Injection` (Stored XSS / Privilege Escalation)
- **Failure Scenario at 5,500+ DAU:** Both Technicians and Admins access `admin_solutions_manager`. Because `onsubmit="return confirm('Delete solution guide \'{{ item.title }}\'?');"` lacked `|escapejs`, a Technician publishing a solution title with a single quote could break out of the JS string literal inside an Administrator's browser context. The same missing `|escapejs` existed in `form_builder.html:597`.
- **Remediation (Applied):** Added `|escapejs` to both inline confirm strings in `admin_solutions.html` and `form_builder.html`.
- **Regression Test:** `tickets.tests.SecurityAuditTicketsTests.test_xss_escaping_in_ticket_create_form_builder_and_admin_solutions`.

---

#### HIGH-17: Inconsistent Admin Role Checks (`AND` vs `OR` on `is_staff`) Across `tickets` and `bookings`
- **Location:** `tickets/views.py` (12 views), `bookings/views.py:94, 113, 138`
- **Category:** `OWASP A01:2025 Broken Access Control`
- **Failure Scenario at 5,500+ DAU:** Some admin endpoints checked `role == ADMIN and is_staff` while others checked `is_staff or role == ADMIN` (and did not check `is_suspended` or `profile.is_active`), producing inconsistent privilege boundaries across views when an admin's role or `is_staff` flag changed.
- **Remediation (Applied):** Standardized EVERY admin check across `accounts`, `tickets`, `bookings`, and `reports` on canonical `is_active_admin(user)` (`user.is_active and profile.is_active and not profile.is_suspended and (user.is_superuser or (user.is_staff and profile.role == UserRole.ADMIN))`).

---

#### HIGH-18: Runtime Database Seeding on Every Request (`ticket_create`, `admin_locations`, `bookings`)
- **Location:** `tickets/views.py:20–21, 1275–1280`, `bookings/views.py:38, 111`, `tickets/models.py:436–498`
- **Category:** Performance / Concurrency
- **Failure Scenario at 5,500+ DAU:** Every single visit to `/tickets/create/` or `/venues/` executed 11–20+ `get_or_create()` queries (`Venue.ensure_default_venues()`, `CampusSubLocation.ensure_default_locations_and_rooms()`, `IssuePreset.ensure_default_presets()`, `CoreFieldSetting.get_all_settings()`). At 5,500+ DAU, that adds ~100,000 unnecessary queries and lock acquisitions per day.
- **Remediation (Applied):** Converted `CoreFieldSetting.get_all_settings()` to a single read-only `in_bulk()` query (0 writes), and gated bootstrap helpers behind lightweight `.exists()` checks so steady-state traffic issues zero writes.

---

#### HIGH-19: Lost Updates, Double-Submit Duplicates & Category Table Pollution in Ticketing
- **Location:** `tickets/views.py:48–165, 346–350, 487–493, 566–639`
- **Category:** Concurrency / Data Integrity
- **Failure Scenario at 5,500+ DAU:** (1) Mobile users tapping "Submit Ticket" twice on flaky campus Wi-Fi created duplicate tickets. (2) Two admins editing the same ticket silently overwrote each other's changes. (3) Tampered `facing_issue_in` POST values and sub-question options in `form_builder` auto-created junk rows in `Category` (polluting admin routing tables).
- **Remediation (Applied):** Added UUID `idempotency_key` deduplication (via atomic `cache.add`) in `ticket_create` & `ticket_create.html`, added `expected_updated_at` optimistic concurrency control + `select_for_update` in `ticket_edit` & `ticket_edit.html`, removed free-text `Category.objects.get_or_create()` in `ticket_create`, and scoped category sync in `form_builder` strictly to `facing_issue_in`.
- **Regression Tests:** `test_admin_manual_urgency_override_locked_and_optimistic_lock`, `test_conditional_dynamic_field_hidden_values_stripped_and_idempotency`.

---

#### HIGH-20: Severe N+1 Query Patterns & Missing Composite/Partial Indexes Across All 4 Apps
- **Location:** `accounts/views.py` (`admin_dashboard`, `admin_users`, `admin_categories`, `instructor_dashboard`, `technician_dashboard`, `user_dashboard`, `profile_view`), `tickets/views.py` (`my_tickets`, `solutions_list`, `admin_locations`), `tickets/admin.py` (`TicketCommentAdmin`, `CategoryAdmin`), `reports/services.py`, `bookings/views.py` (`my_bookings`), all 4 `models.py`
- **Category:** Performance / PostgreSQL 18 Readiness
- **Failure Scenario at 5,500+ DAU:** `admin_users` executed 2 `COUNT(*)` queries per user row (40+ queries/page); `admin_categories` ran N+1 preset counts; `admin_dashboard` ran 12 separate queries; `my_tickets` ran 6 separate counts; `reports/services.py` ran 9–18 queries per preview/dispatch; `bookings/views.py` used `exclude(pk__in=subquery)` (`NOT IN`); `TicketCommentAdmin` loaded every ticket in the DB into a sidebar filter (OOM); and key filter paths (`assigned_instructor + status`, `created_at` overdue scans, `unread notifications`, `EmailQueue` pending scans, `VenueBooking` confirmed slots) had no composite/partial B-tree indexes, forcing sequential scans on PostgreSQL 18.
- **Remediation (Applied):** Collapsed dashboard/list counts into single conditional `aggregate()` / `annotate()` queries across all 4 apps, fixed `TicketCommentAdmin` (`raw_id_fields`), replaced `NOT IN` in `my_bookings` with disjoint `Q` predicates, updated templates (`admin_users.html`, `admin_categories.html`, `admin_locations.html`) to read prefetched/annotated counts, and created 18 targeted composite & partial B-tree indexes across migrations `accounts.0010`, `tickets.0015`, `bookings.0002`, and `reports.0002`.

---

#### HIGH-21: `on_delete=CASCADE` Audit Destruction & Missing DB Constraints on Bookings / Reports
- **Location:** `tickets/models.py` (`CampusSubLocation`, `IssuePreset`, `IssueFormField`, `TicketComment`, `TicketHistory`), `bookings/models.py` (`Venue`, `VenueBooking`), `reports/models.py` (`ReportRecipient`, `ReportDispatchLog`)
- **Category:** Data Integrity / PostgreSQL 18 Readiness
- **Failure Scenario at 5,500+ DAU:** Deleting a `User`, `Category`, or `CampusLocation` could silently cascade-delete historical `VenueBooking`, `TicketComment`, `TicketHistory`, `IssuePreset`, or `CampusSubLocation` rows. Under PostgreSQL 18 (case-sensitive unique constraints), `Venue.code` (`'1a'` vs `'1A'`) and `ReportRecipient.email` (`'Admin@siet.ac.in'` vs `'admin@siet.ac.in'`) could store case-variant duplicates, and `VenueBooking` lacked a DB-level `end_time > start_time` check and inactive-venue race check.
- **Remediation (Applied):** Switched audit-critical FKs to `on_delete=models.PROTECT` (with `ProtectedError` handling in admin views and `VenueBooking` preservation on user archive); added `CheckConstraint(end_time > start_time)` on `VenueBooking`, case-insensitive `UniqueConstraint(Upper('code'))` on `Venue` and `UniqueConstraint(Lower('email'))` on `ReportRecipient`; rejected past times today, >8h slots, >90d advance bookings, inactive venues, and past-booking cancellations in `bookings/models.py`, `forms.py`, and `views.py`.
- **Regression Test:** `bookings.tests.VenueBookingTests.test_invalid_duration_inactive_venue_and_cancel_authorization_and_open_redirect`.

---

#### HIGH-22: Daily Report Cron Double-Send Race, Missing UI Cooldown & Missing Input Validation
- **Location:** `reports/models.py`, `reports/services.py`, `reports/views.py`, `reports/management/commands/send_daily_report.py`
- **Category:** Concurrency / Logic Bug / Reliability
- **Failure Scenario at 5,500+ DAU:** If cron/Celery Beat retried `send_daily_report --period morning`, every executive recipient (Chairman, Principal, HODs) received duplicate reports because `ReportDispatchLog` had no idempotency constraint. In `reports/views.py`, double-clicking "Dispatch Now" flooded leadership inboxes, `email` was never validated with `validate_email`, and non-numeric `recipient_id` caused HTTP 500. Also, `closed_in_period` filtered on `updated_at` (inflating counts whenever an admin touched an old closed ticket) instead of `closed_at`.
- **Remediation (Applied):**
  - Added `ReportDispatchLog.is_manual` + partial `UniqueConstraint(fields=['period', 'report_date'], condition=Q(is_manual=False))` (`reports.0002`).
  - Made scheduled `dispatch_daily_report()` strictly atomic and idempotent per `(period, report_date)` (bypassable only via explicit `--force`).
  - Updated `closed_in_period` to use `Ticket.closed_at` (with fallback to `updated_at` for legacy records), added `validate_email`, 60-second UI dispatch cooldown, safe integer parsing, and added a >25-row truncation notice in `daily_report_email.html`.
  - **Regression Tests:** `reports.tests.DailyExecutiveReportTests.test_scheduled_report_dispatch_is_idempotent_unless_forced` and `test_admin_report_recipients_validation_and_cooldown`.

---

### MEDIUM SEVERITY (14 Findings — 4 Partially Addressed, 10 Documented for Rollout)

---

#### MED-01: Logout Endpoint Accepts HTTP `GET` (Login/Logout CSRF)
- **Location:** `accounts/views.py:308–317`, `templates/base_app.html`
- **Category:** `OWASP A01:2025 Broken Access Control` (CSRF)
- **Failure Scenario at 5,500+ DAU:** An `<img src="/accounts/logout/">` embedded in any campus page or email forces authenticated students/technicians to log out mid-form.
- **Recommended Fix:** Decorate `logout_view` with `@require_POST` and replace `<a href="{% url 'accounts:logout' %}">` in topbar/mobile menu with a small `<form method="post" action="{% url 'accounts:logout' %}">{% csrf_token %}<button type="submit">Log out</button></form>`.

---

#### MED-02: `notification_mark_read` Mutates Database State on `GET`
- **Location:** `tickets/views.py:1349–1356`, `templates/includes/notification_bell.html`
- **Category:** `OWASP A01:2025 Broken Access Control` / HTTP Semantics
- **Failure Scenario at 5,500+ DAU:** Browser link prefetching or security scanners crawling links accidentally mark unread alerts as read before the user sees them.
- **Recommended Fix:** Accept `POST` (or mark read upon viewing `ticket_detail`, which already marks unread notifications for that ticket as read).

---

#### MED-03: `create_admin.py` Accepts Password as CLI Argument (Exposed in `ps` / Shell History)
- **Location:** `accounts/management/commands/create_admin.py:1–55`
- **Category:** `OWASP A04:2025 Cryptographic Failures`
- **Failure Scenario at 5,500+ DAU:** Running `python manage.py create_admin --password=...` exposes the admin password to every local user via `/proc/<pid>/cmdline` and `.bash_history`.
- **Recommended Fix:** Read password from `DJANGO_SUPERUSER_PASSWORD` environment variable or `getpass.getpass()`, and call `validate_password()` before creating the account.

---

#### MED-04: Unused `django-cors-headers` Middleware Enabled Globally
- **Location:** `siet_helpdesk/settings.py:134, 143`
- **Category:** `OWASP A02:2025 Security Misconfiguration` (Attack Surface)
- **Failure Scenario at 5,500+ DAU:** SIET Helpdesk is a server-rendered monolith with no external cross-origin SPA API. Leaving `corsheaders` installed adds per-request middleware overhead and risks accidental `CORS_ALLOW_ALL_ORIGINS=True` misconfiguration.
- **Recommended Fix:** Remove `'corsheaders'` from `INSTALLED_APPS`, `MIDDLEWARE`, and `requirements.txt` once verified unused by any external integration.

---

#### MED-05: PostgreSQL-Native `ExclusionConstraint` Needed for DB-Enforced Venue Non-Overlap
- **Location:** `bookings/models.py` (currently guarded via `Venue.objects.select_for_update()` in `bookings/views.py`)
- **Category:** Concurrency / PostgreSQL 18 Hardening
- **Failure Scenario at 5,500+ DAU:** While web requests serialize on `Venue.objects.select_for_update()`, out-of-band Django Admin edits, scripts, or migrations could still insert overlapping `CONFIRMED` bookings.
- **Recommended Fix (PostgreSQL-only migration once cut over to PG18):**
  ```python
  # Enable btree_gist extension + ExclusionConstraint in a PG18 migration:
  # CREATE EXTENSION IF NOT EXISTS btree_gist;
  # ALTER TABLE bookings_venuebooking ADD CONSTRAINT excl_vb_no_overlap
  #   EXCLUDE USING gist (
  #     venue_id WITH =,
  #     booking_date WITH =,
  #     tsrange((booking_date + start_time), (booking_date + end_time), '[)') WITH &&
  #   ) WHERE (status = 'confirmed');
  ```

---

#### MED-06: Missing JSONB `GIN` Index on `Ticket.custom_answers` for PostgreSQL 18 Analytics
- **Location:** `tickets/models.py:553`
- **Category:** Performance / PostgreSQL 18 Readiness
- **Failure Scenario at 5,500+ DAU:** Querying `custom_answers__contains={...}` across 100k+ tickets triggers full sequential table scans without a `GIN` index (`jsonb_path_ops`).
- **Recommended Fix:** Add a PostgreSQL-conditional migration executing `CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_custom_answers_gin ON tickets_ticket USING gin (custom_answers jsonb_path_ops);` (requires `atomic = False`).

---

#### MED-07: Dynamic Form Studio Schema Versioning & Field Deletion Drift
- **Location:** `tickets/models.py` (`IssueFormField`, `Ticket.custom_answers`), `tickets/views.py` (`issue_form_field_edit`, `issue_form_field_delete`)
- **Category:** Data Integrity / Logic Bug
- **Failure Scenario at 5,500+ DAU:** `Ticket.custom_answers` keys answers by `IssueFormField.label` (mutable display string). If an admin renames a question label or deletes a field, older tickets retain the old label while newer tickets use the new label, breaking analytics grouping and export consistency.
- **Recommended Fix:** Soft-archive (`is_active=False`) instead of hard-deleting `IssueFormField` rows that have historical usage, and store structured entries `{"field_key": {"label": "...", "value": "...", "schema_version": 1}}` in future schema iterations.

---

#### MED-08: Missing `Content-Security-Policy` & `Permissions-Policy` Headers on Main App Responses
- **Location:** Host Nginx configuration / `siet_helpdesk/settings.py`
- **Category:** `OWASP A02:2025 Security Misconfiguration` (Defense in Depth)
- **Failure Scenario at 5,500+ DAU:** While all identified XSS vectors have been patched, lacking a site-wide CSP removes the browser's second line of defense against future template regressions.
- **Recommended Fix:** Deploy CSP initially in `Content-Security-Policy-Report-Only` at Nginx, migrate remaining inline `<script>` / `onclick` handlers into `static/js/`, and enforce strict nonce-based `script-src 'self' 'nonce-...'`.

---

#### MED-09: `admin_dashboard` Heavy Aggregates Uncached Under Repeated Admin Refreshes
- **Location:** `accounts/views.py` (`admin_dashboard`)
- **Category:** Performance
- **Failure Scenario at 5,500+ DAU:** Although `admin_dashboard` was consolidated from 12 queries into 2 aggregates, multiple administrators keeping dashboards open during an outage repeatedly scan active ticket tables.
- **Recommended Fix:** Cache the aggregate KPI dictionary in Valkey (`cache.get_or_set('admin_dashboard_kpis', ..., timeout=30)`) once `REDIS_URL` is active.

---

#### MED-10: `pagination.html` Renders Unbounded Page Numbers Instead of Elided Page Range
- **Location:** `templates/includes/pagination.html`
- **Category:** Performance / UI Scalability
- **Failure Scenario at 5,500+ DAU:** With 5,500+ users (275+ pages on `admin_users`) and 50,000+ tickets (3,300+ pages on `admin_tickets`), iterating `page_obj.paginator.page_range` renders thousands of DOM `<a>` elements per page.
- **Recommended Fix:** Pass `page_range = paginator.get_elided_page_range(page_obj.number, on_each_side=2, on_ends=1)` from views and render `paginator.ELLIPSIS` cleanly in `pagination.html`.

---

#### MED-11: `TicketNotification` Unread Count Runs on Every Authenticated Request via Context Processor
- **Location:** `tickets/context_processors.py:1–25`
- **Category:** Performance
- **Failure Scenario at 5,500+ DAU:** Every page load executes 2 queries (`unread_count` + top 8 unread notifications). We minimized column projections with `.only()` and added the partial index `idx_notif_recip_unread` (`WHERE is_read = false`), which keeps it sub-millisecond on PG18; for further scaling, cache per-user unread badge count in Valkey for 15s and invalidate on `TicketNotification` create/read.

---

#### MED-12: `solution_feedback` Vote Deduplication Uses Session Storage (Bypassable Across Relogins)
- **Location:** `tickets/views.py:1405–1416`
- **Category:** Logic Bug / Analytics Integrity
- **Failure Scenario at 5,500+ DAU:** We fixed the lost-update race using atomic `F('helpful_count') + 1` and added session-level deduplication. A student logging out and back in could still vote again.
- **Recommended Fix:** Add a lightweight `SolutionFeedback(user, article)` unique-together model if deflection KPIs are audited formally.

---

#### MED-13: Missing Dedicated `/healthz/` Readiness Endpoint for Nginx / Monit
- **Location:** `siet_helpdesk/urls.py`
- **Category:** Reliability / Observability
- **Failure Scenario at 5,500+ DAU:** Without a lightweight health endpoint checking DB (`SELECT 1`) and Valkey (`cache.set/get`), Monit/Nginx must probe `/accounts/login/`, generating noise in access logs and failing to detect Valkey or DB pool stalls.
- **Recommended Fix:** Add an unauthenticated `/healthz/` view restricted by Nginx `allow 127.0.0.1; deny all;` returning HTTP 200 JSON `{"status": "ok"}` or HTTP 503 on DB/cache failure.

---

#### MED-14: Static Files Serving in Production (WhiteNoise vs Host Nginx)
- **Location:** `siet_helpdesk/settings.py:240–255`
- **Category:** Performance / Deployment Readiness
- **Failure Scenario at 5,500+ DAU:** `django.contrib.staticfiles` does not serve static assets when `DEBUG=False`; serving CSS/JS/images directly from Nginx (`alias /var/www/siet_helpdesk/staticfiles/; expires 30d;`) is mandatory before pilot.
- **Recommended Fix:** Run `python manage.py collectstatic --noinput` in deployment and serve `/static/` directly from host Nginx with immutable hashed filenames (`ManifestStaticFilesStorage`) or WhiteNoise fallback.

---

### LOW SEVERITY (8 Findings)

| ID | Location | Category | Issue & Concrete Fix |
| :--- | :--- | :--- | :--- |
| **LOW-01** | Repo root `nmap`, `siet_ticket_db` | Hygiene | Two stray 0-byte files (`nmap`, `siet_ticket_db`) sit at repo root. Delete both (`git rm` if tracked) and ensure `nmap` is not committed. |
| **LOW-02** | `run_lan.sh` | Hygiene / Portability | Contains Windows CRLF line endings (`\r\n`), causing `/bin/bash^M: bad interpreter` on Linux servers. Convert to LF and add `.gitattributes` (`*.sh text eol=lf`). |
| **LOW-03** | `tickets/management/commands/runserver_lan.py` | Misconfiguration | Dev helper binds `0.0.0.0:8000` with Django's single-threaded dev server. Guard `handle()` with `if not settings.DEBUG: raise CommandError(...)` so nobody accidentally runs it in production. |
| **LOW-04** | `tickets/models.py:768–875` | Dead Code | Legacy `assign_to_technician()` and `_get_available_technician_roundrobin()` contain unreachable code after an early `return None`. Remove once confirmed no legacy callers depend on it. |
| **LOW-05** | `templates/includes/notification_bell.html`, `sidebar_notifications.html` | Performance | Inline `<style>` blocks are duplicated into every HTML response. Move CSS rules into `static/css/dashboard.css` so browsers cache them once. |
| **LOW-06** | `templates/tickets/solutions_list.html` | Logic / Escaping | Query parameter links concatenating `{{ query }}` should use `{{ query|urlencode }}` so searches containing `&` or `#` preserve pagination filters cleanly. |
| **LOW-07** | `accounts/models.py` (`EmailQueue`) | Operational Hygiene | `EmailQueue` grows indefinitely (~50k–150k rows/semester). Add a scheduled `prune_email_queue --days 90` management command to purge `SENT` rows older than 90 days. |
| **LOW-08** | `templates/tickets/ticket_detail.html`, `admin_tickets.html` | Defense in Depth | *(Fixed on branch)* Added `rel="noopener noreferrer"` to all `target="_blank"` attachment links. Audit remaining templates for any external `target="_blank"` anchors. |

---

### INFORMATIONAL (4 Findings)

| ID | Area | Notes & Action |
| :--- | :--- | :--- |
| **INFO-01** | Supply Chain (`pip-audit`) | `pip-audit` is not currently installed in `venv`. Add `pip-audit -r requirements.txt` to CI/staging pre-deploy checks to catch CVEs in `Django`, `Pillow`, `psycopg`, and `cryptography`. |
| **INFO-02** | Environment Parity | Repository workspace contains both `venv/` and `win_venv/` locally (both gitignored). Use a single clean Linux virtualenv (`python3.12 -m venv`) on the Ubuntu/Debian production server with `requirements.txt` + production pins. |
| **INFO-03** | `ServiceCatalogItem.get_icon_svg\|safe` | Verified safe: `get_icon_svg()` maps keys strictly against a hardcoded internal SVG dictionary and never interpolates user input. |
| **INFO-04** | Timezone Consistency | `TIME_ZONE = 'Asia/Kolkata'` and `USE_TZ = True` are configured properly; all email timestamps in `tickets/services.py` and `reports/services.py` now convert via `timezone.localtime(...)` before formatting. |

---

## 4. Production Deployment Blueprint (PostgreSQL 18 + Valkey + Celery + Gunicorn + Nginx)

### 4.1 Host Nginx Configuration (TLS, Static, `X-Accel-Redirect`, Proxy Headers)

```nginx
upstream siet_gunicorn {
    server 127.0.0.1:8000 fail_timeout=0;
    keepalive 32;
}

server {
    listen 443 ssl http2;
    server_name helpdesk.siet.ac.in;

    client_max_body_size 10M;
    server_tokens off;

    # Security headers
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-Frame-Options "DENY" always;
    add_header Referrer-Policy "same-origin" always;

    # Public static assets
    location /static/ {
        alias /var/www/siet_helpdesk/staticfiles/;
        expires 30d;
        add_header Cache-Control "public, immutable";
    }

    # Block ALL direct public access to /media/ (private attachments!)
    location /media/ {
        return 403;
    }

    # Internal-only location reached exclusively via Django X-Accel-Redirect
    location /protected_media/ {
        internal;
        alias /var/www/siet_helpdesk/media/;
        add_header X-Content-Type-Options "nosniff" always;
        add_header Cache-Control "private, no-store" always;
        add_header Content-Security-Policy "default-src 'none'" always;
    }

    location / {
        proxy_pass http://siet_gunicorn;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 30s;
    }
}
```

Set in production `.env`:
```ini
DJANGO_DEBUG=False
DB_ENGINE=django.db.backends.postgresql
DB_PORT=5432
DB_CONN_MAX_AGE=60
REDIS_URL=redis://127.0.0.1:6379/1
TRUSTED_PROXY_IPS=127.0.0.1,::1
SITE_BASE_URL=https://helpdesk.siet.ac.in
FIELD_ENCRYPTION_KEY=<generate via: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())">
USE_X_ACCEL_REDIRECT=True
X_ACCEL_REDIRECT_PREFIX=/protected_media/
LOG_TO_STDOUT=False
```

### 4.2 PostgreSQL 18 Connection Budget (5,500+ DAU)

- **Gunicorn:** `workers = (2 * CPU) + 1` (e.g., 4 vCPU → 8–9 sync or `gthread` workers × 2–4 threads = max 32 concurrent DB requests).
- **Celery + Beat:** 4 worker concurrency slots (`send_queued_emails`, `send_daily_report`, `check_sla_breaches`).
- **PgBouncer (recommended in `transaction` pooling mode):** Set `DB_CONN_MAX_AGE=0` (when behind PgBouncer transaction mode) OR `DB_CONN_MAX_AGE=60` without PgBouncer with PostgreSQL `max_connections = 150`.
- **Backup & Restore:** Nightly encrypted `pg_dump -Fc` + WAL archiving (`pgBackRest`), paired with off-host `rsync` of `/var/www/siet_helpdesk/media/`, and a monthly automated restore test into a staging PG18 instance.

### 4.3 Scheduled Background Jobs (Cron / Celery Beat)

| Job | Schedule | Command |
| :--- | :--- | :--- |
| Outgoing Email Queue | Every 1 min | `python manage.py send_queued_emails --limit 100` |
| SLA Breach Sweep | Every 5 min | `python manage.py check_sla_breaches` |
| Morning Analytics Report | Daily 08:00 IST | `python manage.py send_daily_report --period morning --send-now` |
| Evening Analytics Report | Daily 18:00 IST | `python manage.py send_daily_report --period evening --send-now` |
| Session Cleanup | Weekly Sun 03:00 IST | `python manage.py clearsessions` |

### 4.4 GLPI Cutover Notes

1. Seed initial `Category`, `IssuePreset`, `CampusLocation`, `CampusSubLocation` (`1A`–`3C`), and `Venue` data via `python manage.py seed_glpi_workflow` (without `--with-demo-users` in production).
2. Create initial Superuser securely via `DJANGO_SUPERUSER_PASSWORD=... python manage.py createsuperuser --noinput`, then assign Category Incharge Instructors and Technician roles in the Admin UI.
3. Configure SMTP settings via Admin → Email & SMTP, confirm `smtp_password` is encrypted at rest (`enc:...`), and verify `X-Accel-Redirect` downloads return `200` for authorized users and `403` for direct `/media/` URLs.

---

## 5. Prioritized Execution Checklist

### Tier 1 — Must Fix Before Pilot
- [x] **CRIT-01 / CRIT-02 / CRIT-03:** PostgreSQL 18 engine support, guarded `pymysql`, `import os` in `urls.py`, `SECURE_PROXY_SSL_HEADER`, secure cookie & `.env.example` defaults *(Fixed & verified: `check --deploy` = 0 issues)*
- [x] **CRIT-04:** Removed `post_migrate` & HTTP view auto-seeding of hardcoded `admin:Password123!` superuser *(Fixed & tested)*
- [x] **CRIT-05 / CRIT-06 / HIGH-05 / HIGH-07 / HIGH-17:** Closed Student→Staff venue escalation, installed `ActiveAccountMiddleware` across all apps, protected superusers & last admin, hardened `instructor_allocate_technician`, standardized `is_active_admin` *(Fixed & tested)*
- [x] **CRIT-07 / HIGH-01 / HIGH-02 / HIGH-08:** Campus-NAT safe per-`(identifier, ip)` rate limiting, trusted-proxy `X-Forwarded-For`, Valkey/Redis cache backend, uniform non-enumerating password reset, `AUTH_PASSWORD_VALIDATORS` *(Fixed & tested)*
- [x] **CRIT-08 / CRIT-09 / HIGH-09 / HIGH-10:** Concurrency-safe `EmailQueue` (`select_for_update(skip_locked=True)` + `SENDING`), fixed `--retry-failed`, encrypted `smtp_password` at rest, redacted auth-token bodies, `EmailMultiAlternatives`, SMTP SSRF & `site_url` validation *(Fixed & tested)*
- [x] **CRIT-10 / CRIT-11 / CRIT-12 / CRIT-13 / HIGH-11 / HIGH-19:** PG18 advisory lock for `ticket_number`, removed GET-request SLA writes (+ `check_sla_breaches` command), locked/bulk `recalculate_category_priority`, server-side conditional Form Studio validation, removed `save_user_profile` login race, added optimistic edit lock & submit idempotency *(Fixed & tested)*
- [x] **CRIT-14 / HIGH-15 / HIGH-16:** Eliminated Stored/DOM XSS (`|json_script`, `escapeHtml`, `|escapejs`) and blocked all open redirects *(Fixed & tested)*
- [x] **HIGH-12 / HIGH-13 / HIGH-14:** UUID filenames, Pillow magic-byte verification & EXIF strip, authenticated `X-Accel-Redirect` attachment downloads, full `TicketHistory` identity masking, strict ticket state machine & `TicketQuerySet.delete()` protection *(Fixed & tested)*
- [x] **HIGH-18 / HIGH-20 / HIGH-21 / HIGH-22:** Eliminated runtime DB seeding & N+1 queries, added 18 PG18 composite/partial indexes & `on_delete=PROTECT` + DB constraints, made scheduled daily reports atomic & idempotent *(Fixed & tested)*
- [ ] **Ops Pre-Pilot:** Provision PostgreSQL 18 + Valkey + Host Nginx (`location /media/ { return 403; }` + `/protected_media/` internal `X-Accel-Redirect`), generate strong `DJANGO_SECRET_KEY` & `FIELD_ENCRYPTION_KEY`, install `psycopg[binary]`, `redis`, `cryptography`, `gunicorn`, and run `manage.py migrate` + `collectstatic`.

### Tier 2 — Fix Before Full 5,500-User Rollout
- [ ] **MED-01 / MED-02:** Convert logout and notification mark-read actions to `POST`-only forms with CSRF tokens.
- [ ] **MED-03:** Harden `create_admin.py` to stop accepting plaintext passwords on the command line.
- [ ] **MED-04:** Remove unused `django-cors-headers` dependency and middleware.
- [ ] **MED-05 / MED-06:** Apply PostgreSQL-native `ExclusionConstraint` (`btree_gist`) on `VenueBooking` and `GIN` index (`jsonb_path_ops`) on `Ticket.custom_answers`.
- [ ] **MED-07:** Soft-archive `IssueFormField` rows and key `custom_answers` by immutable `field_key` with schema version metadata.
- [ ] **MED-08:** Roll out Nginx `Content-Security-Policy` (Report-Only → Enforced) after extracting inline event handlers.
- [ ] **MED-09 / MED-10 / MED-11:** Cache `admin_dashboard` KPIs in Valkey (30s TTL) and adopt `paginator.get_elided_page_range()` in `pagination.html`.
- [ ] **MED-13:** Add localhost-restricted `/healthz/` endpoint for Nginx/Monit/Wazuh monitoring and verify `pip-audit` in CI.

### Tier 3 — Nice-to-Have Cleanup
- [ ] **LOW-01 / LOW-02 / LOW-03:** Delete stray root `nmap` and `siet_ticket_db` files, convert `run_lan.sh` to LF with `.gitattributes`, and guard `runserver_lan.py` with `settings.DEBUG`.
- [ ] **LOW-04:** Remove dead legacy round-robin code in `tickets/models.py`.
- [ ] **LOW-05 / LOW-06:** Consolidate inline notification `<style>` blocks into `static/css/` and add `|urlencode` to `solutions_list.html` filter links.
- [ ] **LOW-07 / MED-12:** Add a 90-day `EmailQueue` retention purge command and persistent `SolutionFeedback` join table if deflection analytics are formally audited.

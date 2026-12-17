# SIET Helpdesk Platform

A campus IT helpdesk, issue ticketing, and classroom venue booking web application built with Django for **Sri Shakthi Institute of Engineering and Technology (SIET)**, designed for 5,500+ students, faculty, and staff.

---

## How It Works

1. **Report an Issue:** Users sign in with their college email (`@srishakthi.ac.in` for students, `@siet.ac.in` for staff) and raise an issue in a few clicks.
2. **Handover to Incharge:** The ticket is routed and emailed to the **Issue Incharge (Instructor)** for that category.
3. **Technician Allocation:** The Incharge assigns an active **Technician** to fix the problem.
4. **Fix & Verification:** The Technician resolves the issue and submits it for verification — Technicians and Incharges **cannot** close tickets.
5. **Close or Reopen:** Only the **original reporter** can confirm and close the ticket, or reopen it (notifying both Incharge and Technician) if the issue persists.

---

## Key Features

- **Two-Way Privacy:** Reporters, Incharges, and Technicians communicate anonymously; only Administrators have full visibility.
- **Zero-Typing Reporting & Form Studio:** Clickable issue presets and campus locations (including Tech Park classrooms `1A`–`3C`), all configurable from the Admin panel.
- **Smart Auto-Priority:** Priority (`Low` to `Critical`) is calculated automatically in the backend based on how many distinct users report the same active issue category.
- **Staff Venue Booking (`1A`–`3C`):** Available exclusively to `@siet.ac.in` staff accounts with conflict detection, booking timings, booker details, and purpose.
- **Daily Analytics Reports:** Automated morning (previous day) and evening (current day) email summaries with raised, resolved, pending, awaiting confirmation, and >48-hour overdue counts.
- **Self-Help Solutions:** Searchable quick-fix guides (Wi-Fi, LAN, SEB, Hardware, Hostel) to solve common problems without opening a ticket.

---

## User Roles

| Role | Access & Responsibilities |
| :--- | :--- |
| **Normal User** | Raise issues, track progress, reply anonymously, confirm closure or reopen tickets. Staff (`@siet.ac.in`) also get Venue Booking. |
| **Incharge (Instructor)** | Receive issues for assigned categories, allocate technicians, track progress, and raise tickets. |
| **Technician** | Resolve allocated tickets, post updates, submit fixes for user verification, manage self-help solutions, and raise tickets. |
| **Administrator** | Full oversight and control over users, roles, categories, locations, dynamic forms, SMTP settings, daily reports, and all tickets. |

---

## Quick Start

```bash
# 1. Create and activate a virtual environment
python -m venv venv
# Windows PowerShell: .\venv\Scripts\Activate.ps1
# Linux / macOS:      source venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Copy environment template and configure database / settings
cp .env.example .env

# 4. Run migrations and start the server
python manage.py migrate
python manage.py runserver
```

---

## Useful Commands

- **Process outgoing email queue:** `python manage.py send_queued_emails`
- **Send daily reports:** `python manage.py send_daily_report --period morning --send-now` (or `--period evening`)
- **Run test suite:** `python manage.py test accounts tickets bookings reports`

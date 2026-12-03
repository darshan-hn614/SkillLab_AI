# Elderly Care and Household Assistance System

## Project introduction

Neighbourly Care is a small web application for elderly people and their
caregivers. Elderly users can request household help, arrange service visits,
and record a daily wellbeing check-in. With the user's permission, the system
can email a designated contact if a check-in remains overdue beyond its grace
period.

## Problem statement

Older adults may need help with routine household tasks and a simple way to
record that they are doing well. Coordinating requests, visits, and check-ins
through separate channels can make it harder for users and their caregivers to
keep track of what needs attention.

## Project objectives

- Provide a clear, accessible interface for common care tasks.
- Store accounts, requests, visits, check-ins, and notification history in
  SQLite.
- Let users track their own requests and visits.
- Give a caregiver access only after the elderly user invites them and the
  caregiver accepts.
- Support consent-based email notifications for overdue check-ins.
- Keep the implementation small enough to demonstrate and extend as a college
  project.

## Technology stack

| Layer | Technology |
| --- | --- |
| Frontend | HTML, CSS, vanilla JavaScript |
| Backend | Python 3.10+, Flask |
| Database | SQLite |
| Password hashing | Werkzeug security utilities |
| Signed acknowledgement links | itsdangerous |
| Automated tests | Pytest, including the existing regression tests |
| Email | Python SMTP client and a configured SMTP provider |

## System architecture

```text
Browser
  HTML templates + responsive CSS + vanilla JavaScript
          │ GET/POST forms, session cookie, CSRF token
          ▼
Flask application
  Input validation, authentication, role and ownership checks
          │ parameterized SQL
          ▼
SQLite database (instance/elderly_care.sqlite3)

Notification worker (separate process)
  Finds overdue check-ins → writes/claims authorized outbox records → SMTP
  Contact acknowledgement links return to a signed Flask endpoint.
```

The Flask app serves pages and handles user actions. It does not run the
periodic email worker automatically. Start `notification_worker.py` separately
when testing configured email alerts. The worker requires SMTP settings and a
stable `SECRET_KEY`. Email delivery does not prove that a contact received or
read an alert.

## Database design

| Table | Purpose |
| --- | --- |
| `users` | User profile, unique email, password hash, and elderly/caregiver role |
| `caregiver_links` | Invitation and acceptance relationship between an elderly user and a caregiver |
| `assistance_requests` | Household service, description, preferred date, status, and assigned caregiver |
| `service_visits` | Requested appointment, instructions, status, and assigned caregiver |
| `checkin_schedules` | Daily check-in time and grace period for each user |
| `checkins` | Scheduled/completed times and pending/completed/overdue state |
| `checkin_events` | History of scheduling, completion, overdue, and resolution events |
| `emergency_contacts` | Designated contact details and explicit email-alert authorization |
| `notifications` | Durable email outbox, send attempts, acknowledgement, and resolution state |

Users own their requests, visits, schedules, check-ins, and designated contacts.
Caregiver access is limited to accepted caregiver links; accepting an assistance
request or visit also assigns it to that caregiver. Notifications reference the
user, contact, and related check-in. A database uniqueness constraint prevents
duplicate notification records for a check-in/contact pair. SQLite foreign keys
protect related records and parameterized queries are used for database
operations.

## Features and modules

- **Accounts:** Registration, login, logout, hashed passwords, session
  authentication, CSRF protection, and elderly/caregiver roles.
- **Assistance requests:** Create and review household requests; caregivers
  manage requests for linked users.
- **Service visits:** Request, view, manage, or cancel visits. Past visits are
  rejected and caregiver time-slot conflicts are checked.
- **Daily check-ins:** Configure a daily time and grace period, confirm a
  check-in, and view the latest status and event history. Late check-ins can
  resolve an overdue status.
- **Designated contacts:** Add a contact and explicitly enable or disable email
  alerts.
- **Notifications:** A separate worker processes overdue check-ins and sends
  authorized alerts. Contacts can acknowledge a sent email using a signed,
  notification-specific link. SMTP retries and delivery state are recorded.
- **Dashboards:** Elderly users see their own care information; caregivers see
  live information only for accepted linked users.
- **Accessible interactions:** Large controls, keyboard focus indicators,
  skip links, clear form feedback, reduced-motion support, responsive layouts,
  and submission loading indicators.

A missed check-in is a status notification, not confirmation of an emergency.
SMS is not implemented.

## Installation

Run these commands in PowerShell from the project directory:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

The project requires Python 3.10 or later. If PowerShell blocks activation, use
the interpreter directly instead:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Run the application

For local development, open PowerShell in the project directory:

```powershell
$env:FLASK_DEBUG = "1"
python app.py
```

Open <http://127.0.0.1:5000>. The SQLite database and tables are initialized
automatically under `instance/`. The development app generates a temporary
secret if `SECRET_KEY` is not set; use a stable, private secret for a longer
running demo or deployment. Do not use Flask debug mode in production.

### Optional: run the email notification worker

Email delivery is disabled until valid SMTP settings are provided. Use a
provider sandbox/test account for demonstrations; never paste credentials into
source files or commit them. Configure these variables in the worker terminal:

```powershell
$env:SECRET_KEY = "use-a-long-random-secret-shared-with-the-app"
$env:SMTP_HOST = "your-test-smtp-host"
$env:SMTP_PORT = "587"
$env:SMTP_USERNAME = "your-test-account"
$env:SMTP_PASSWORD = "your-test-account-password"
$env:SMTP_FROM_EMAIL = "care@example.test"
$env:SMTP_USE_TLS = "1"
$env:PUBLIC_BASE_URL = "http://127.0.0.1:5000"
.\.venv\Scripts\python.exe notification_worker.py
```

The worker must be run separately from Flask and remains active until stopped.
The local URL is suitable only when the contact can reach the same local
machine; use a reachable HTTPS address for a real deployment. `.env.example`
contains placeholders and is not automatically loaded by the application.

## Testing instructions

Run the complete automated suite from the project directory:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The suite includes Flask route/workflow tests, database and migration tests,
authorization checks, overdue-check-in tests, and mocked SMTP delivery/retry
tests. SMTP is mocked in automated tests; those tests do not send real email.
At the last recorded run, all 39 tests and 31 subtests passed. Rerun the command
above before presenting the project to confirm the current environment.

## Screenshots

No screenshot files are currently included. Before submission, capture screenshots
from the running application and save them in a `screenshots/` folder. Suggested
views:

- Home page at desktop width.
- Home page at mobile width.
- Elderly user dashboard with test/demo data.
- Caregiver dashboard with an accepted caregiver link.
- Check-in status and notification history.

Use only fictional demo accounts and contact details in screenshots. Remove or
obscure personal information before sharing them.

## Final project folder structure

```text
elderly-care-system/
├── app.py
├── config.py
├── database.py
├── notification_service.py
├── notification_worker.py
├── requirements.txt
├── README.md
├── .env.example
├── .gitignore
├── templates/
│   ├── _messages.html
│   ├── action_dialogs.html
│   ├── caregiver_dashboard.html
│   ├── dashboard.html
│   ├── error.html
│   ├── index.html
│   ├── login.html
│   ├── notification_acknowledgement.html
│   └── register.html
├── static/
│   ├── css/
│   │   └── style.css
│   ├── js/
│   │   └── script.js
│   └── images/
├── instance/                 # Local SQLite database; git-ignored
└── tests/
    ├── test_app.py
    ├── test_database.py
    ├── test_notifications.py
    └── test_pytest_workflows.py
```

The `.venv/`, generated database files, and local secrets are not part of the
shareable project source.

## College demonstration checklist

- [ ] Run `python -m pytest -q` and confirm all tests pass.
- [ ] Start the Flask app and open the homepage.
- [ ] Show keyboard navigation, the skip link, and the responsive mobile layout.
- [ ] Register and log in using fictional Elderly User and Caregiver accounts.
- [ ] Submit a household assistance request and a future service visit.
- [ ] Show the daily check-in status and update its schedule.
- [ ] Demonstrate overdue handling with test data; explain that overdue does not
  automatically mean an emergency.
- [ ] Show that caregiver access requires an accepted invitation.
- [ ] Show contact consent and notification history. Use mocked SMTP or a
  provider sandbox; do not claim a real message was delivered unless verified.
- [ ] Confirm no personal data, passwords, or SMTP credentials are visible.
- [ ] Capture the screenshots listed above.

## Future enhancements

- SMS alerts with explicit consent and delivery-state tracking.
- Password reset and optional multi-factor authentication.
- A richer calendar view and caregiver availability management.
- Administrative reporting and configurable service locations.
- Deployment behind HTTPS with managed secrets and a production-grade database.
- Browser-based automated visual and accessibility checks.

## Project files

- `app.py` defines Flask routes, authentication, validation, and page rendering.
- `database.py` initializes/migrates SQLite and provides parameterized data
  operations.
- `config.py` reads application and SMTP settings from environment variables.
- `notification_service.py` prepares signed links and sends/retries email.
- `notification_worker.py` periodically processes overdue check-ins and the
  notification outbox.
- `templates/` contains the HTML pages and shared dialogs/messages.
- `static/` contains the responsive stylesheet and vanilla JavaScript.
- `tests/` contains the automated regression and workflow tests.

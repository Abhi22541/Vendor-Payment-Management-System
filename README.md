# Vendor Payment Management & Approval System

A Django REST API for vendor payment requests that go through an approval process. An employee raises a request against a vendor invoice, a manager approves or rejects it, and the finance team processes and pays it. Every step is permission-checked, recorded in an audit log, and announced through notifications.

Built with Python 3.12, Django 5.2 and Django REST Framework, using JWT for authentication. It runs on SQLite with no setup, and PostgreSQL or MySQL can be configured instead.

---

## Running the project

### 1. Requirements

- Python **3.12 or newer** (check with `python3 --version`)
- No database server is needed; SQLite is used by default.

If your system Python is older, one way to get 3.12 without touching it is [uv](https://docs.astral.sh/uv/): `pip install uv && uv venv --python 3.12 .venv`. Then continue from step 3.

### 2. Create a virtual environment

```bash
cd vendor_payment_system
python3.12 -m venv .venv
source .venv/bin/activate           # Windows: .venv\Scripts\activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Create the config file

```bash
cp .env.example .env                # Windows: copy .env.example .env
```

The defaults work as they are. Emails (OTP codes, notifications) are printed in the terminal instead of being sent.

### 5. Set up the database and load demo data

```bash
python manage.py migrate
python manage.py seed_demo
```

`migrate` also creates the permission list and the four default roles. `seed_demo` adds demo users, vendors, and one sample payment request in each status.

### 6. Start the server

```bash
python manage.py runserver
```

Open **http://127.0.0.1:8000/api/docs/**. This is the Swagger UI, where every endpoint can be tried from the browser. The Django admin is at http://127.0.0.1:8000/admin/.

---

## Demo accounts

All demo accounts use the password **`Demo@12345`**.

| Email | Role |
|---|---|
| `admin@vendorpay.local` | Admin: manages users, roles and permissions, sees the audit log. Can also log in to `/admin/`. |
| `employee@vendorpay.local` | Employee: creates and submits payment requests |
| `employee2@vendorpay.local` | Employee: a second employee, to check that employees can't see each other's requests |
| `manager@vendorpay.local` | Manager: approves or rejects requests, views reports |
| `finance@vendorpay.local` | Finance: manages vendors, processes and pays approved requests |

Demo accounts use `.local` addresses, so they get **in-app** notifications but are never emailed. To see real emails, register a user with your own address (see *Registration with email OTP* below) and have an admin give it a role.

---

## Trying the approval flow in Swagger

1. **Log in.** In `POST /api/auth/login/`, click *Try it out* and send:
   ```json
   {"email": "employee@vendorpay.local", "password": "Demo@12345"}
   ```
   Copy the `access` value from the response.
2. Click **Authorize** (top right), paste the token and click *Authorize*.
3. **Create a request** with `POST /api/payment-requests/`:
   ```json
   {
     "vendor": 1,
     "invoice_number": "INV-1001",
     "invoice_date": "2026-12-01",
     "invoice_amount": "5000.00",
     "amount": "5000.00",
     "payment_method": "BANK_TRANSFER",
     "description": "Office supplies"
   }
   ```
   It is created as `DRAFT`. Note the `id`.
4. **Submit it:** `POST /api/payment-requests/{id}/submit/`. The status becomes `PENDING_APPROVAL`.
5. Log in as **manager@vendorpay.local**, click Authorize again with the new token, then:
   - approve with `POST /api/payment-requests/{id}/approve/`, or
   - reject with `POST /api/payment-requests/{id}/reject/` and the body `{"reason": "Invoice missing GST number"}`.
6. Log in as **finance@vendorpay.local**, then:
   - `POST /api/payment-requests/{id}/process/`, then
   - `POST /api/payment-requests/{id}/mark-paid/` with the body `{"transaction_reference": "UTR123456"}`.
7. `GET /api/payment-requests/{id}/history/` shows each status change, the approval decision, and the audit trail.

Things worth checking along the way:

| Try this | Expected result |
|---|---|
| The manager creates a request and approves it themselves | `403`: you can't approve your own request |
| Approve the same request twice | `409`: it has already been approved |
| Reject without a reason | `400` |
| Create a request for vendor `4` (inactive) | `400`: the vendor is inactive |
| Use the same vendor and invoice number twice | `400`: a request already exists for this invoice |
| Edit a request after submitting it | `409`: only drafts can be edited |
| As `employee2`, open employee's request | `404`: employees only see their own requests |

### Registration with email OTP

1. `POST /api/auth/register/`:
   ```json
   {"email": "you@example.com", "first_name": "Your", "last_name": "Name", "department": "Operations",
    "password": "Blue#River42", "confirm_password": "Blue#River42"}
   ```
   The password needs at least 8 characters, can't be all numbers or a common password, and can't be too similar to your email or name. `department` and `last_name` are optional. New users always start as **Employee**.
2. Copy the 6-digit code from the terminal running `runserver` (or from your inbox, if real email is set up).
3. Send it to `POST /api/auth/verify-email/`.
4. Log in.

Forgot password works the same way: `forgot-password/` sends a code, and `reset-password/` accepts it.

### Reports

- `GET /api/reports/dashboard/`
- `GET /api/reports/monthly/`
- `GET /api/reports/vendor-wise/`
- `GET /api/reports/payments/`

All of them accept `date_from` and `date_to` (format `YYYY-MM-DD`). Add `?export=csv` or `?export=xlsx` to download a file.

---

## Running the tests

```bash
python manage.py test apps
```

The suite covers:

- the auth flows: OTP, account lockout, token revocation
- permissions, and every workflow rule
- concurrent approvals: four threads approve the same request at once, and exactly one succeeds
- notifications and email retries
- reports and exports
- the audit log

---

## Features by requirement

**1. Authentication** (`apps/accounts`)
- Registration and login.
- Email OTP verification. The code is stored hashed, expires after 10 minutes, and allows 5 attempts.
- JWT access and refresh tokens. Refresh tokens are rotated, and logging out blacklists them.
- Forgot and reset password.
- Session security:
  - The account locks for 15 minutes after 5 failed logins.
  - Login history is kept.
  - Users can list their sessions, revoke one, or log out everywhere.
  - Changing or resetting the password invalidates existing access tokens.
  - Auth endpoints are rate-limited.

**2. Roles and permissions** (`apps/accounts/rbac.py`)
- Permissions are stored in the database as `module.activity` codes, for example `payments.create`, `approvals.approve` or `reports.export`.
- Admins can:
  - change any role's permissions with `PUT /api/roles/{id}/permissions/`
  - create new roles
  - give a single user extra permissions
- The code never checks role names, only these permission codes.

**3. Vendors** (`apps/vendors`)
- Create, update and delete vendors, with search and filters.
- Activate or deactivate a vendor.
- Payment history per vendor: `GET /api/vendors/{id}/payment-history/`.
- Bank account numbers are write-only, and the API returns them masked.
- An inactive vendor can't be used for new requests, and in-flight requests for it can't move forward.

**4. Payment requests** (`apps/payments`)
- Each request has invoice details, payment amount, payment method, description, and supporting documents (validated by file type and size).
- Edit or cancel is allowed only while the request is a draft.
- Search, filters (status, vendor, method, amount range, date range, mine), sorting and pagination.
- The payment amount can't exceed the invoice amount.
- The same vendor invoice can't be raised twice. This is also enforced by a database constraint.

**5. Approval workflow** (`apps/payments/workflow.py`)

```
DRAFT --submit--> PENDING_APPROVAL --approve--> APPROVED --process--> PROCESSING --mark-paid--> PAID
DRAFT --cancel--> CANCELLED          PENDING_APPROVAL --reject (reason required)--> REJECTED
```

- The person who created a request can't approve, reject or process it.
- Every transition is stored in `PaymentStatusHistory`, and the approval decision in `ApprovalRecord`.
- Duplicate and concurrent approvals are handled by three mechanisms:
  - a row lock
  - a conditional update (`WHERE status=… AND version=…`)
  - a unique constraint allowing one decision per request

  Whoever loses the race gets a `409`.

**6. Status management:** the status can't be edited directly. It changes only through the workflow actions above, and any other move returns `409`.

**7. Notifications** (`apps/notifications`)
- Each event creates an in-app notification, an email, and a push notification (FCM) to each of the person's registered devices:
  - **Submitted:** goes to the managers.
  - **Approved:** goes to the requester and the finance team.
  - **Rejected:** goes to the requester, with the reason.
  - **Processing and Paid:** go to the requester.
- Failed emails and pushes are retried with increasing delays by `python manage.py process_notifications` (run it from cron, or with `--loop`). Admins can see the log and retry from `/api/notifications/deliveries/`.
- Expired device tokens are switched off automatically instead of being retried.
- A notification failure never blocks the workflow.

**8. Dashboard and reports** (`apps/reports`)
- Totals, pending, approved and rejected counts and amounts.
- Monthly and vendor-wise reports.
- Date filtering, and CSV or XLSX export.

**9. Audit logging** (`apps/audit`)
- Records logins and failed logins.
- Records every change to requests, vendors, users and roles, with old and new values, the IP address and the user agent.
- Records approvals, rejections and exports.
- View it at `GET /api/audit-logs/` (admin), with filters for user, action, object and date.

---

## Project layout

```
config/            settings and root urls
apps/core/         shared permission class, pagination, error format, request middleware
apps/accounts/     users, roles, permissions, OTP, JWT, login history
apps/vendors/      vendor master
apps/payments/     payment requests, documents, workflow, status history
apps/notifications/ in-app + email notifications, retry worker
apps/audit/        audit log
apps/reports/      dashboard, reports, export
```

The business rules live in service modules (`payments/workflow.py`, `accounts/services.py`, `notifications/services.py`) rather than in views. The API, the admin and the `seed_demo` command all go through the same code.

---

## Using PostgreSQL instead of SQLite

Create the database:

```bash
createdb vendor_payments
```

Set these values in `.env`:

```bash
DB_ENGINE=postgresql
DB_NAME=vendor_payments
DB_USER=postgres
DB_PASSWORD=postgres
DB_HOST=localhost
DB_PORT=5432
```

Then run `python manage.py migrate`. The PostgreSQL driver is already in `requirements.txt`. For MySQL, run `pip install mysqlclient` and set `DB_ENGINE=mysql`.

---

## Real email and push notifications (optional)

The project runs without either one: emails print in the terminal and push is switched off.

**If you received the credential files separately**, put them in place and restart the server:

```
vendor_payment_system/
├── .env                                  <- replaces the one copied from .env.example
└── secrets/
    └── firebase-service-account.json
```

Then check them with `python manage.py send_test_email --to <your email>` and `python manage.py send_test_push --token <device token>`. Both files are git-ignored on purpose; they are never committed.

To use your own accounts instead, follow the steps below.

### Real email (Gmail example)

1. Turn on 2-step verification on the Google account.
2. Create an **App Password**: Google Account → Security → App passwords. Your normal Gmail password won't work.
3. Put this in `.env`:
   ```bash
   EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
   EMAIL_HOST=smtp.gmail.com
   EMAIL_PORT=587
   EMAIL_USE_TLS=True
   EMAIL_HOST_USER=you@gmail.com
   EMAIL_HOST_PASSWORD=abcdefghijklmnop
   DEFAULT_FROM_EMAIL=Vendor Payments <you@gmail.com>
   ```
4. Check it:
   ```bash
   python manage.py send_test_email --to your.other@email.com
   ```

Other providers (Outlook, Zoho, SendGrid, Mailgun) work the same way with their SMTP host, port and credentials. For port 465, use `EMAIL_USE_SSL=True` instead of TLS.

From then on, OTP codes and every notification go to the users' real inboxes.

### Push notifications (Firebase Cloud Messaging)

1. In the Firebase console, open the project and go to **Project settings → Service accounts → Generate new private key**. This downloads a JSON key file.

   This is *not* `google-services.json`. That file belongs in the Android app and can't send messages.
2. Save the key as `secrets/firebase-service-account.json`. The `secrets/` folder is git-ignored; never commit this key.
3. Put this in `.env`:
   ```bash
   FCM_CREDENTIALS_FILE=secrets/firebase-service-account.json
   ```
4. In the mobile app, after login, get the FCM token and register it:
   ```
   POST /api/notifications/devices/
   {"token": "<fcm token>", "platform": "ANDROID", "device_name": "Pixel 8"}
   ```
   - Call this again whenever FCM gives the app a new token.
   - On logout, call `DELETE /api/notifications/devices/{id}/`.
5. Check it:
   - from the API: `POST /api/notifications/devices/test/` sends a test push to your devices
   - from the terminal: `python manage.py send_test_push --email manager@vendorpay.local`, or `--token <fcm token>`

Each push carries a data payload (`event`, `payment_request_id`, `reference_no`, `notification_id`), so the app can open the right screen when it's tapped.

---

## Assumptions

- **Rejected is a final status.** To fix and resubmit, the employee creates a new request; the same invoice number can be reused once the old request is rejected.
- **Only drafts can be cancelled**, following "edit or cancel before submission".
- **The person who raised a request can't process it either**, as well as not approving it (separation of duties).
- **New sign-ups get the Employee role.** An admin assigns other roles.
- **Emails are sent in-process after commit**, so no Celery or Redis is needed to run the project. In production, the retry command would run under Celery beat or cron.

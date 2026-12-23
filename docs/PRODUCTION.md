# Production: everything needed to take real orders

For a free public trial with test payments, see `docs/FREE_HOSTING.md`.

What has to be true before greeni.app takes real money in Chennai and Coimbatore. `docs/LAUNCH.md` has the
click-by-click steps for each account; this page is the full list, ranked, with what the code already does and
what is still missing. Prices are rough monthly figures from December 2026. Check them when you sign up.
Sources: our own review of the code, plus a ChatGPT production review of `main` (round 4). Its points were
checked against the code before going in here; one of them (test-mode Razorpay keys passing the production
check) is fixed.

Status key: **Code ready** = the app already handles it, only the owner's account or key is missing.
**Gap** = code or process still to build. **Owner** = only you can do it (identity, contracts, money).

---

## A. Accounts and keys (Owner)

The server refuses to start in production until the required keys are set (`app/checks.py`). `flask check`
in the Render shell tests the database, Razorpay and photo storage after each deploy.

| # | What | Env vars the code reads | Status | Rough cost |
|---|------|------------------------|--------|-----------|
| A1 | **Business identity**: a registered entity (sole proprietorship, LLP or Pvt Ltd), PAN, current account. Razorpay KYC and DLT both need it. | `LEGAL_NAME`, `LEGAL_ADDRESS` | Owner | CA fees vary |
| A2 | **Razorpay live account + KYC**. Live keys and a webhook secret (webhook URL `https://<your domain>/webhooks/razorpay`). | `PAYMENT_PROVIDER=razorpay`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` | Code ready. A real server refuses a test key (`rzp_test_...`) | 2% of each payment plus GST on the fee (about 2.36%); no monthly fee |
| A3 | **SMS: MSG91 + DLT.** Register the business and a 6-letter sender ID on a DLT portal, get the OTP template and each alert template approved, add them in MSG91. | `SMS_PROVIDER=msg91`, `MSG91_AUTH_KEY`, `MSG91_OTP_TEMPLATE_ID`, `MSG91_ALERT_TEMPLATE_ID` | Code ready for OTP; **gap for alerts** (E2). No sender-ID variable: the header is set up in DLT/MSG91 | DLT one-time fee; about ₹1,250 + GST per 5,000 SMS |
| A4 | **Photo storage**: a Cloudflare R2 bucket (S3-compatible). Render's disk is wiped on every deploy. Keep it **private** (the app serves photos through short-lived signed links) and use a separate bucket for the demo. | `STORAGE=s3`, `S3_BUCKET`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_REGION` | Code ready | Free up to 10 GB |
| A5 | **Domain and email**: a domain with HTTPS (Render issues the certificate), a support inbox and phone. | `WEBSITE`, `SUPPORT_EMAIL`, `SUPPORT_PHONE` | Owner. The app shows these addresses ; sign-in codes and order alerts go by email with `EMAIL_PROVIDER`, `EMAIL_API_KEY`, `EMAIL_FROM` (Brevo or Resend) | ₹800–1,500 a year; a Google Workspace inbox about ₹160 per user a month |
| A6 | **Error alerts**: Sentry (free tier). | `SENTRY_DSN` | Code ready | Free |
| A7 | **Grievance officer** (a named person in India), with email and phone, shown on every buyer page. | `GRIEVANCE_OFFICER`, `GRIEVANCE_EMAIL`, `GRIEVANCE_PHONE` | Code ready | — |
| A8 | **Admin and secrets**: your phone as the first admin; generated `SECRET_KEY` and `SWEEP_TOKEN`. | `ADMIN_PHONE`, `SECRET_KEY`, `SWEEP_TOKEN` | Code ready (render.yaml generates the two secrets) | — |
| A9 | Optional: phone alerts (web push) and masked calls. | `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_CONTACT`, `CALL_BRIDGE_NUMBER` | Code ready | Masked calls: about ₹1,000+ a month |
| A10 | Later: FSSAI registration before vegetables or fruit. Until it is set, food can't be switched on. | `FSSAI_LICENCE` | Code ready (flowers-only launch) | ₹100 a year (basic registration) |

## B. Legal and compliance (Owner, with a lawyer and a CA)

The app already shows the marketplace identity, seller details, the grievance officer, price history, refund
rules and how ranking works (`docs/COMPLIANCE.md`). What it can't do for you:

1. **Terms, privacy notice and seller/rider agreements reviewed by a lawyer.** The pages say "Draft for legal
   review before launch". Have the privacy notice and the key terms in **Tamil and English**: people consent in
   the language they read.
2. **Consumer Protection (E-Commerce) Rules 2020**: the grievance officer must acknowledge a complaint within
   48 hours and resolve it within a month (the support queue tracks deadlines). Sign off the dark-pattern
   self-audit and set `DARK_PATTERN_AUDIT_DATE`.
3. **DPDP Act 2023**: privacy notice, consent for phone, address and photos, a way to delete an account,
   retention (`services/retention.py` deletes sign-in codes after a day and complaint photos after a year).
   The DPDP Rules came in during November 2025, with most duties phased in over the following months. Ask a
   lawyer which ones apply on your launch date.
4. **GST and income tax**: ask a CA. The questions: Greeni's own fees (delivery fee, the 20% commission) are
   taxable services. Fresh flowers are generally exempt from GST, which affects whether marketplace TCS
   applies. Check also income-tax TDS on payments to growers (section 194-O) and the small-seller exemption.
   Greeni's receipt says it is "a receipt, not a tax invoice"; once Greeni is GST-registered, its own fees
   need a tax invoice.
5. **Shops and establishments registration** in Tamil Nadu for Greeni's office.
6. **Riders**: written rider terms (in the app), accident insurance for riders on a job, and gig-worker welfare
   registration if the Code on Social Security applies. Riders weigh on scales: the rules say a **stamped
   scale** (Legal Metrology). Check each rider's scale at onboarding.
7. **Growers**: home-grown, not "organic" unless certified (the listing rules already say so). Shop names are
   checked for links, phone numbers and "Greeni"/"official"; anything else abusive needs the gap in E6.

## C. Infrastructure

| # | What | Status | Rough cost |
|---|------|--------|-----------|
| C1 | **Web service on a paid plan** (Starter or above; free sleeps after 15 minutes). `render.yaml` runs 1 gunicorn worker × 8 threads (the freshness AI needs the memory), health check `/healthz` (also checks the database). | Code ready | About $7 (₹600) a month |
| C2 | **Paid Postgres with backups.** Free Postgres expires after 30 days and has no backups. **Test one restore** before launch. | Owner | From about $6 (₹500) a month; more for point-in-time recovery |
| C3 | **The sweep** (timeouts, unpaid orders, daily flowers, payouts, retention) every 5 minutes: `.github/workflows/sweep.yml` calls `/internal/sweep` with `SWEEP_TOKEN`. GitHub's scheduler can run late; page visits run it too, at most once a minute. For launch, consider a Render cron job instead. | Code ready | Free (GitHub) or about $1+ (Render cron) |
| C4 | **Staging**: keep `greeni-demo` as the test copy (own database, `OTP_DEV_MODE=true`, test payments). Deploy there first, then production. Never point the demo at the live database. | Partly (demo exists) | Free–$7 |
| C5 | **Uptime check** on `/healthz` from outside (UptimeRobot or Better Stack free tier), alerting your phone. | Owner | Free |
| C6 | **Secrets only in Render's environment**, never in the repo; `.env` stays git-ignored. Rotate any key that was ever pasted into a chat or file. | Code ready | — |
| C7 | **Load test** before launch: 200 buyers browsing and 50 checkouts at the 7 am peak, on the production plan. | Gap | — |

## D. Operations

1. **Staff**: give each person the narrowest role at `/admin/staff` (Support, Operations, Administrator). With
   two or more operations staff, large refunds and money settings need a second person (already built).
2. **Morning routine** (`docs/LAUNCH.md` §7): "Needs attention", `/admin/money`, delivery windows at
   `/admin/windows`.
3. **Payouts runbook**: payouts are **manual UPI** today. Press "Start payment", send by UPI, record the
   reference, or "Failed"/"Not sent". Pay daily at a fixed time so growers trust it. Razorpay Route (automatic
   splits) is a later build (`docs/BLUEPRINT.md` P0.2).
4. **Refunds**: Razorpay refunds reach UPI in about 5–7 working days; tell buyers that in the order screen.
5. **Support hours**: 6 am–9 pm (flowers are bought early), in Tamil and English. One shared support phone.
6. **Incidents**: who is on call, how to pause new orders (close windows at `/admin/windows`), how to message
   affected buyers, and a written note after each incident.
7. **Grower onboarding**: home visit by a rider (the "home checked" badge), UPI name matches the verified name,
   shop name and @handle set before the shop goes live.

## E. Code gaps that block or risk a real launch

1. **Notifications are translated by matching.** Order updates are still built in English in the services; the
   bell and push messages are translated for the reader by matching them against the catalogue
   (`i18n.translate_any`). If you reword a message in a service, change its catalogue key too, or it shows in
   English. `tests/test_i18n.py` covers the main ones; storing a message key would be sturdier.
2. **SMS alerts need fixed DLT templates.** `services/sms.py` sends any text through one template with a
   `{message}` variable. DLT approves fixed wording with short variables, so make one template per alert
   (order accepted, out for delivery, delivered, refund) in Tamil and English.
3. **Tamil and Hindi need a native speaker's read.** `app/i18n_ta.py` and `app/i18n_hi.py` cover every buyer,
   grower, rider and sign-in screen in a formal, app-style register, and an AI review pass has been applied.
   Have two or three Tamil- and Hindi-speaking buyers and growers check them on real phones before launch.
   Legal pages and admin stay English on purpose (the legal pages say so in the reader's language).
4. **Payouts are manual** (fine for launch; slow past about 50 orders a day). Build Razorpay Route later.
5. **@handle at onboarding**: growers pick their @handle after approval at "Name your shop". Until then, their
   shop link is `/seller/<id>`. Ask for it during onboarding instead.
6. **Shop-name moderation**: buyers can't report a shop name, and admin can't rename one (only pause the
   grower). Add a report link and an admin rename with a logged reason.
7. **Load and restore tests** (C2, C7) have never been run.
8. **Email covers sign-in codes and urgent order alerts only.** Receipts, grievance acknowledgements and payout
   notices stay in-app. Fine for launch if support answers the inbox by hand.
9. **`flask check` doesn't send a test SMS.** Send yourself a real sign-in code after each change to MSG91.
10. **Automatic payouts (Razorpay Route)** need real work, not just switching Route on in the dashboard:
    linked accounts for each grower and rider, transfer calls, transfer webhooks, reversals on refunds, and
    reconciliation. Route adds about 0.25% per transfer.

## Go / no-go on launch day

All ten must be true:

1. Razorpay **live** keys set; a real ₹1–₹10 UPI order paid, cancelled and refunded end to end.
2. A real SMS sign-in code arrives on a second phone (DLT templates approved).
3. Photos survive a redeploy (`STORAGE=s3`).
4. Paid Postgres with backups, and one restore tested.
5. `flask check` passes on the production server with no errors; `OTP_DEV_MODE` is false.
6. The sweep has run in the last 10 minutes ("Scheduler last ran" on the admin dashboard).
7. Grievance officer, legal name and address, support phone and email shown on every page; terms and
   privacy reviewed by a lawyer.
8. One order delivered, settled and the grower paid by UPI, with the reference recorded.
9. Sentry and an uptime check alert a phone that someone answers.
10. At least 10 approved growers with stock and 3 riders who can cover both delivery windows in each
    launch area.

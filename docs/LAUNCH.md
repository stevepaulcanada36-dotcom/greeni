# Going live: what only the owner can do

The code for a real launch is in place: Razorpay payments, refunds and webhooks, SMS sign-in codes through
MSG91, private photo storage on Cloudflare R2 (or S3), a scheduler for timeouts and payouts, start-up checks,
security headers, database migrations, grower and rider verification, staff roles with an admin log,
payout reconciliation, support tickets with grievance deadlines and draft policy pages. What is left needs accounts, money or legal paperwork in your
name. A real server **refuses to start** until the required keys are set, so nothing can launch
half-configured.

"Real server" means `OTP_DEV_MODE=false` (codes are sent by SMS). The public demo keeps
`OTP_DEV_MODE=true`: codes on screen and test payments, with only warnings in the log.

## 1. Business and legal (start first: these take days or weeks)

- [ ] Register the business (sole proprietorship or company), PAN, a current bank account, and GST if needed.
- [ ] Legal review of the Consumer Protection (E-Commerce) Rules setup in docs/COMPLIANCE.md. As built: buyers see
      each grower's name, the address the grower chooses to show (a stall or pickup point is allowed) and a
      customer-care number; the grower's ID, GSTIN and MSME number are supplied to Greeni and kept, not displayed.
      Confirm this with the lawyer, plus any later amendments.
- [ ] Have the lawyer review the draft pages at /legal/terms, /legal/privacy, /legal/cancellation, /legal/refunds
      and /legal/grievance. Razorpay asks for these during activation.
- [ ] Appoint a grievance officer (a named person), then set LEGAL_NAME, LEGAL_ADDRESS, SUPPORT_PHONE, SUPPORT_EMAIL,
      GRIEVANCE_OFFICER, GRIEVANCE_EMAIL and GRIEVANCE_PHONE. A real server won't start without most of them.
- [ ] Run the dark-pattern self-audit (/legal/dark-patterns) and set DARK_PATTERN_AUDIT_DATE.

## 2. Razorpay (payments)

- [ ] Sign up at razorpay.com, complete KYC with the business details, and get the account activated.
- [ ] Dashboard > Account & settings > API keys: generate **live** keys. Use test keys first on a staging copy.
- [ ] Dashboard > Webhooks > Add: URL `https://<your-app>/webhooks/razorpay`, a long random secret, and events
      `payment.captured`, `refund.processed`, `refund.failed`.
- [ ] Payment capture: automatic. The app also captures any payment that arrives only authorised.
- [ ] Set on the server: `PAYMENT_PROVIDER=razorpay`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`,
      `RAZORPAY_WEBHOOK_SECRET`.
- Payouts: settled orders create Payout rows (seller, rider, platform, gateway) that you send by UPI for now.
  Automatic split payouts (Razorpay Route) need Route activated on the account; that is the next code step.

## 3. MSG91 (SMS)

- [ ] Register on a DLT portal (Jio, Vodafone Idea, Airtel...) as the principal entity. Register a 6-letter
      sender ID (header) and two templates:
  - sign-in: `##otp## is your Greeni sign-in code. Do not share it with anyone.`
  - alerts (optional): `Greeni: ##message##`
- [ ] In MSG91, add the DLT details and both templates. Note each template's id.
- [ ] Set on the server: `SMS_PROVIDER=msg91`, `MSG91_AUTH_KEY`, `MSG91_OTP_TEMPLATE_ID`, and optionally
      `MSG91_ALERT_TEMPLATE_ID`. Without the alert template, order alerts stay in the app.
- Limits already built in: 3 codes per phone per 10 minutes, 5 tries per code, and `OTP_PER_IP_PER_HOUR`
  (20) codes per network per hour.

## 4. Photo storage (Cloudflare R2, no download fees)

- [ ] Create a Cloudflare account > R2 > a **private** bucket, for example `greeni-photos`.
- [ ] R2 > Manage API tokens: a token with Object Read & Write on that bucket only.
- [ ] Set on the server: `STORAGE=s3`, `S3_BUCKET`, `S3_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com`,
      `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` (`S3_REGION` stays `auto`).
- Photos stay private: the app checks the visitor is signed in, then hands out a link that lasts 10 minutes.

## 5. Hosting (Render) and database

- [ ] A paid web service (Starter or above): the free plan sleeps after 15 minutes, so the first buyer of
      the morning waits about a minute.
- [ ] A paid Postgres plan: the free one expires after 30 days and has no backups. Turn on backups and test
      one restore before launch.
- [ ] Use `render.yaml` (Blueprint): the build runs `flask init-db`, which applies the migrations.
- [ ] Set `SECRET_KEY` (generated), `ADMIN_PHONE` (your number), and the keys from steps 2 to 4.
- [ ] Health check path: `/healthz` (it also checks the database).
- [ ] A custom domain with HTTPS (Render adds the certificate).

## 6. Scheduler (timeouts, unpaid orders, daily flowers, payouts)

- [ ] Set `SWEEP_TOKEN` on the server to a long random value.
- [ ] GitHub repository > Settings > Secrets and variables > Actions: add `SWEEP_URL` (the app's address)
      and `SWEEP_TOKEN` (the same value). `.github/workflows/sweep.yml` then calls the app every 5 minutes.
- [ ] Check the admin dashboard: "Scheduler last ran ... ago".
- Page visits also run the timers at most once a minute, as a backup.

## 7. Staff, monitoring and optional extras

- [ ] Give each staff member the narrowest role at `/admin/staff` (Support, Operations, Administrator). With
      two or more Operations/Administrator staff, large refunds and money settings need a second person.
- [ ] Sentry (sentry.io, free tier): create a Python project and set `SENTRY_DSN`, so errors alert someone.
- [ ] After each deploy, run `flask check` in the Render shell: it tests the database, Razorpay and photo storage.
- [ ] Optional phone alerts: run `flask vapid-keys` once, set `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` and
      `VAPID_CONTACT` (a mailto: address). Never commit the keys.
- [ ] Optional masked calls: rent a number-masking line (Exotel, Knowlarity...) that bridges calls by order
      number, and set `CALL_BRIDGE_NUMBER`. Without it, people use order chat.
- [ ] Each morning, check `/admin/` "Needs attention" and `/admin/money`. To pay someone, press "Start payment"
      first (it reserves those payouts so no one else pays them), send the UPI transfer, then record its reference.
      If the transfer fails, press "Failed" (money may have left: check the bank) or "Not sent". Clear any
      "Payment problems" there too: they are payments or refunds that didn't match an order.
- [ ] Delivery windows: buyers can book tomorrow 7–10 am or 5–8 pm (or today's evening before 2 pm). Each area
      takes "Orders per area in each delivery window" (Settings, default 20). Raise, lower or close a window at
      `/admin/windows` when riders or growers can't cover it. Riders see window orders an hour before the window;
      growers have until 3 hours before it to accept.
- [ ] Payouts: if the bank app shows an error after you pressed send, use "Failed, check bank". The payout stays
      reserved until you check the bank and record it as paid (with the reference) or "Not sent".
- [ ] Food: leave `FSSAI_LICENCE` empty until FSSAI registration is done. Until then vegetables and fruit can't be
      switched on, even from Settings.
- [ ] Delivery problems: riders can report a breakdown, accident, damaged flowers, a wrong address, or a buyer who
      can't show the code. They appear on the admin home page; open the order to decide. Refunding a lost order in
      full needs operations staff, and a second person above the two-person limit.
- [x] Retention: the sweep deletes sign-in codes after 1 day and complaint photos 1 year after the complaint
      (`services/retention.py`); the complaint and order records stay.

## 8. Final checks before the first real order

- [ ] One real ₹1-₹10 test order end to end: pay by UPI, cancel, see the refund arrive.
- [ ] One order delivered and settled; send the Payout by UPI.
- [ ] Sign in on a second phone with a real SMS code.
- [ ] Upload a listing photo, redeploy, and check the photo is still there.

# Greeni upgrade blueprint

What to build next, mapped to the files that change. It starts from the TCP Platform comparison (keep Greeni's
architecture, borrow a few TCP patterns) and checks every claim in it against the code as of commit `fc50ede`.

Ground rules that stay: products first, not social media (stories only as pop-ups, posts only on grower
profiles); flowers and pooja leaves first, vegetables and fruit behind the FSSAI switches; money in integer
paise; every order change goes through `app/services/orders.py`, which writes an `Event` row.

## Status (December 2026)

| Step | State |
|---|---|
| 0 Migrations | Done (`migrations/`, `app/schema.py`) |
| P0.1 Race-safe orders and stock hold | Done (`orders.py` `_move`, `_take_stock`; migration 0002) |
| P0.2 Razorpay | Payments, capture, refunds and webhooks done (`payments.py`, `views/webhooks.py`, `PaymentEvent`). **Route payouts not built**: payouts are sent by hand |
| P0.3 SMS | Done for MSG91 (`services/sms.py`), plus a per-network code limit. Needs DLT registration |
| P0.4 Photo storage | Done (`services/storage.py`: local or S3/R2, private links, pixel limit) |
| P0.5 Scheduler | Done (`POST /internal/sweep`, `JobRun`, `.github/workflows/sweep.yml`) |
| P0.6 Paid database and backups | Owner's decision; `render.yaml` asks for paid plans |
| Hardening | Start-up checks (`app/checks.py`, now also PostgreSQL and the legal identity), security headers, HTTPS proxy handling, health check with database, 413 and 500 pages |
| Production audit, phase 1 (safety) | Done (migration 0004): buyer-not-home needs 2 calls and a wait, then can be disputed; wrong codes lock after 5; rider distance enforced; growers edit stock on hand with a ledger (`StockMove`); refunds go through an outbox (`Refund`, `services/refunds.py`) and are never sent twice; webhooks are stored first and retried (`services/gateway_events.py`); one daily-flower order per morning; settings have limits |
| P1.2 Grower verification | Done: application with garden photos, address to show, care number, ID last 4, GSTIN/MSME, agreement version; admin approves or rejects with a reason; verified names locked. Riders: ID, licence and training ticked at approval |
| P1.7 Staff roles and admin log | Done: support / operations / administrator (`app/permissions.py`), `AdminLog` with before and after values, two-person approval for large refunds and money settings (`Approval`) |
| Money and support | Done: `/admin/money` (owed vs sent with UPI reference, failed refunds, fee differences, daily CSV); support tickets with 48-hour acknowledge and 1-month resolve deadlines, escalation, staff notes |
| E-commerce rules | Done in code, lawyer to review: identity footer, draft policy pages, ranking page, honest "was" prices, receipts naming the grower, dark-pattern self-audit (`docs/COMPLIANCE.md`) |
| Phase 6 (hardening) | Done (migration 0005): per-photo access, database rate limits, request IDs and JSON logs, optional Sentry, problems panel and `flask check`, PostgreSQL CI job with real two-thread race tests |
| P1.3, P1.5, P1.6 and medium items | Done (migration 0006): from/to status on every event, per-flower freshness reviews, order chat with hidden numbers (optional masked call line), SQL filtering and pagination, no per-grower queries, optional Web Push |
| Second review, phase 1 (transaction correctness) | Done (migration 0007): buyer-not-home saved in one commit; sign-in codes used once and older codes replaced, limits counted in fixed windows (`RateCounter`); one complaint per form send (`request_key`) and the order row locked while refunds are decided; wrong-amount, wrong-currency, unknown-order and unmatched-refund webhooks go to a payment problems queue (`PaymentException`) on `/admin/money`, refund webhooks matched by our key when they arrive first, refund lookup reads every page; each daily-flower morning is a `SubscriptionRun` saved with its order (a crash makes it again, two sweeps make it once), pausing cancels tomorrow's unpaid order; approvals claimed once; payouts reserved in a `PayoutBatch` before the bank app is opened; nan/inf and off-step quantities refused; a reopened ticket starts new deadlines; chat rate limit; delivery problems after pickup (`DeliveryIncident`, `services/incidents.py`): carry on, hand to another rider with a code, photo and condition note, confirmed by support when the buyer can't show the code, or refund the buyer in full while the grower is still paid; rider arrival times |
| Next phase (ChatGPT review of eb5b454, checked against the code) | Done (migration 0008): vegetables and fruit can't go on sale until `FSSAI_LICENCE` is set, and their pages and search suggestions are hidden; growers confirm the address shown to buyers is not their home (or agree to show it), and staff see that at approval (the address itself stays shown, as the e-commerce rules require); sign-in codes deleted after 1 day and complaint photos after 1 year (`services/retention.py`); garden updates only as shop pop-ups (no archive on the grower page; post links open the pop-up or the shop); morning and evening delivery windows with a capacity per area, reserved atomically and given back on cancel (`DeliveryWindow`, `services/windows.py`, `/admin/windows`); flower type and colour chosen by growers and filters on home, search and collections |
| Round 2 (ChatGPT review of b7feacc, checked against the code) | Done (migration 0009): window orders reach riders only an hour before their window, and the no-rider timer starts then (`windows.dispatch_from`, `orders.tell_riders_due`); checkout books the exact day the buyer picked or refuses, never the next day silently (`windows.bookable`); growers have until 3 hours before a window to accept instead of 10 minutes; daily-flower forms only pre-fill an address from the buyer's own area; a payout marked "Failed, check bank" stays reserved until it is recorded as paid or not sent, so it can't be paid twice. The cart also offers the next day with space (up to 3 days ahead) when a window is full or closed |
| Not built (deferred by the audit) | Several growers in one checkout, Razorpay Route automatic payouts, live map tracking, forecasting, a store app |

Accounts and keys the owner must set up: [LAUNCH.md](LAUNCH.md).

---

## 1. What the comparison got right and wrong

| Claim | What the code actually has | Action |
|---|---|---|
| Greeni lacks admin-editable settings (P2) | Already there: `Setting` model, `services/settings.py`, `/admin/settings`, logged as an `Event` | Only add per-key change history (P1.7) |
| Needs an `OrderEvent` timeline | `Event` exists and the order page already shows the timeline | Add `from_status` / `to_status` columns, not a new table (P1.3) |
| Needs `SupportTicket` / disputes | `Complaint` with photo, requested amount, auto-refund up to a limit, `disputed` state and admin resolve | Extend `Complaint` with replies; no separate ticket system (P1.6) |
| Ratings should separate delivery from produce | Already split: `Rating.target_role` is seller, rider or buyer, and only allowed after delivery | Add per-item freshness stars (P1.5) |
| Needs a multi-seller cart | True: the cart is one seller (`views/buyer.py` `cart_add`, `orders.create` raises "One seller per order") | P1.1, but `Order` already *is* the per-seller order, so add a parent `Checkout` rather than a new `SellerOrder` |
| Needs stock reservation to stop overselling | True, and worse than described: stock is checked and then written in Python, so two payments at once can both pass | P0.1, done with an atomic update and no new table |
| Rider assignment needs to be atomic | True: `rider_accept` reads `status == 'ready'` and writes; two riders can both "win" | P0.1 |
| Payments are simulated | True (`services/payments.py`) | P0.2 |
| OTP needs real SMS | True: codes are hashed, expire, and are rate-limited already, but nothing sends an SMS | P0.3 |
| Needs background jobs | Partly: `sweep()` runs on requests at most once a minute, and `flask sweep` exists | P0.5: a scheduler calls `flask sweep`, and P0.1 makes repeats harmless |
| Email registration | Phone-only is deliberate for this market | Skip |
| PostGIS / lat-long per listing | Deliberately not: homes stay private; distance is between neighbourhood centres (`areas.py`) | Skip; add a buyer-chosen radius instead (P1.4) |
| Self-pickup at the grower's garden | Conflicts with the privacy rule that home addresses are never shown | P2, only for growers who set a public pickup point |
| Buyer–seller chat (from TCP `Message`) | None | P1.6, but tied to an order and closing after it, never open DMs |
| Copy TCP's Razorpay helper, Celery, roles | TCP returns dummy orders when keys are missing and accepts any signature without a secret; its background tasks are daemon threads | Borrow the ideas only. Never copy those fallbacks |

Missing from the comparison, but it blocks everything else: **there are no database migrations.** The app uses
`db.create_all()`, which never changes an existing table. Every item below that adds a column needs step 0.

---

## 2. Step 0: migrations (done)

- `Flask-Migrate` is in `requirements.txt` and set up in `app/__init__.py`, in batch mode so SQLite can
  alter tables. Migrations live in `migrations/versions`: `0001_baseline` is the schema as of `fc50ede`.
- `app/schema.py:ensure_schema` upgrades to the latest migration. A database made by the old `create_all()`
  (tables but no `alembic_version`) is first marked as `0001_baseline`, so its data is kept.
- `flask init-db` (used by `render.yaml`) and `flask seed-demo` (used by the demo service) both call it, so no
  build command had to change. Development (`python run.py`) upgrades on start. Production never changes
  the schema at start-up, only in the build.
- Tests still use `create_all()` on in-memory SQLite. `tests/test_migrations.py` checks that the migrations
  build exactly what the models describe, and that an old database is adopted with its data kept.
- **For every model change from now on:** `flask --app run db migrate -m "what changed"`, read the generated
  file, then commit it with the model change. The test fails if a migration is forgotten.

---

## 3. P0: must be done before real customers

### P0.1 Race-safe stock, rider assignment and payouts (done)

Built as planned below, with these details:
- `_move` takes a `lost` message ("Another rider took this job.", "This order was already paid out.") and a
  `clash` message for when a database rule refuses the change.
- `complain` claims the order before recording a complaint, so a complaint and a payout can't both happen.
  `resolve` claims the complaint (status `deciding`), so two admins can't both refund it.
- `pickup` checks all weights before claiming the order.
- Migration `0002_race_guards` adds the one-job-per-rider index (SQLite and Postgres) and a unique
  `(order_id, kind)` on `Payout`, so even a missed check can't pay an order twice.
- The sweep skips an order that someone else changed first, instead of stopping.
- Views roll back the database session whenever they show a `FlowError`.
- Daily-flower orders still get 3 hours to pay, so they hold stock that long. Other orders get `pay_minutes`
  (15, editable in admin settings).
- The tests in `tests/test_races.py` don't use threads: SQLite locks its whole file, which turns a real race
  into a "database is locked" error. Instead, the slower request gets an out-of-date copy of the order or
  listing, which is exactly what it holds in a real race, and the database must refuse its change. A
  threaded test on Postgres is still worth adding in CI.

The original plan:

**Problem.** `confirm_payment` checks `qty <= qty_available` and then subtracts it. `rider_accept`, `accept`,
`cancel` and `settle` read the status and then write it. Gunicorn runs 4 threads, and `sweep()` can run in two
requests at once, so the same order can be settled twice (two sets of `Payout` rows) or sold past its stock.

**Change, all in `app/services/orders.py`:**

- New helper `_move(order, from_states, to, **fields)`. It runs
  `UPDATE "order" SET status=:to, ... WHERE id=:id AND status IN (:from_states)`. If no row changed, it raises
  `FlowError('Someone else got there first')`. It then refreshes the object. Use it in `accept`, `decline`,
  `mark_ready`, `rider_accept`, `pickup`, `_delivered`, `cancel`, `resolve` and `settle`. Payout rows are only
  written after `_move` succeeds, so a second `settle` does nothing.
- Stock: `UPDATE listing SET qty_available = qty_available - :q WHERE id=:id AND qty_available >= :q`, one per
  item. If any update fails, roll back and say "{item} just sold out".
- **Reservation without a new table.** Move the stock subtraction from `confirm_payment` to `create`, so a
  `pending_payment` order holds its stock. `cancel` already restocks through `_restock`. `sweep` already
  cancels unpaid orders after 1 hour; shorten that to 15 minutes (a new setting, `pay_minutes`). The hold now
  ends when the payment window does.
- A rider can hold only one job: a partial unique index on `order(rider_id) WHERE status IN ('rider','picked')`
  on Postgres. Keep the `rider_busy` check as the friendly message.

**Tests (`tests/test_races.py`):**
- Two threads pay for 6 and 5 of 10 bunches; exactly one wins and stock ends at 4 or 5, never below 0.
- Two riders accept the same order; one gets it, the other sees the error.
- `settle` called twice writes one set of payouts.
- These need Postgres to be meaningful. Run them when `TEST_DATABASE_URL` is set, in CI with a Postgres service.

### P0.2 Real payments (Razorpay, with Route for payouts)

`app/services/payments.py`: add `RazorpayPayments` next to `SimulatedPayments`, with the same three methods:

| Step | Code | Notes |
|---|---|---|
| Create | `create_order(order)` returns a Razorpay order id; stored as `Order.gateway_order_id` (new column) | Amount is `order.paid_paise`; receipt is `order.code` |
| Checkout | `templates/buyer/pay.html` opens Razorpay Checkout for UPI | Replaces the simulated radio buttons when not in test mode |
| Confirm | `POST /pay/<id>/done` checks the signature, then `orders.confirm_payment` | No signature, no payment, ever |
| Webhook | `POST /webhooks/razorpay` (new `app/views/webhooks.py`, CSRF-exempt) checks the `X-Razorpay-Signature` HMAC | Handles `payment.captured`, `refund.processed` and `transfer.processed` |
| Idempotent | New `PaymentEvent(provider_event_id UNIQUE, kind, order_id, raw, created_at)` | A repeated webhook hits the unique key and is ignored |
| Refund | `refund()` calls the Refunds API and stores the refund id in the order's `Event` | Used by `cancel` and `_refund_complaint` |
| Payout | `settle()` creates Route transfers to the seller's and rider's linked accounts | `Payout.status` goes from `pending` to `paid` on `transfer.processed` |

- **Startup check (`app/__init__.py`):** if `PAYMENT_PROVIDER=razorpay` and either key is missing, refuse to
  start. No dummy fallback.
- **Onboarding:** sellers and riders need Route linked accounts. `views/seller.py:onboard` and
  `views/rider.py:onboard` collect UPI as now, then create the linked account through the API. Payouts wait
  until it is active.
- **Money stays held** until `settle`, which runs only after the complaint window. That rule already exists in
  `orders.py`; Route transfers are created on hold and released at `settle`.
- **Tests:** a fake Razorpay client (`tests/fakes.py`) covers good and bad signatures, a duplicate webhook,
  a refund after a complaint, and transfers on settle.

### P0.3 SMS for sign-in codes and key alerts

- `app/services/otp.py:send_code` and `app/services/notify.py:SmsSender`: one `sms.send(phone, template_id, values)`
  in a new `app/services/sms.py`, using MSG91 or another Indian provider.
- India needs **DLT registration** of the sender ID and every message template before SMS is delivered. Start
  that paperwork early; it takes days.
- Startup check: production with `OTP_DEV_MODE=false` and no SMS key refuses to start, instead of silently not
  sending codes.
- Keep today's rules: hashed codes, 5-minute expiry, 5 tries, 3 codes per 10 minutes. Add a per-IP limit
  (Flask-Limiter) on `/login`.

### P0.4 Photos that survive a deploy

- `app/services/photos.py:save` writes to object storage, such as Cloudflare R2 or S3, through a small
  `storage.put(name, bytes)` / `storage.url(name)`. Local disk stays as the default for development and tests.
- The `/media/<name>` route in `app/__init__.py` redirects to a short-lived signed URL. Keep EXIF stripping.
- Add the checks TCP's `utils/files.py` has: a size limit (`MAX_CONTENT_LENGTH`, about 8 MB) and a pixel
  limit before decoding.

### P0.5 Jobs that run on time

- A scheduler calls `flask sweep` every minute: a Render cron job (paid plan), or a GitHub Actions schedule
  calling a token-protected `POST /internal/sweep`. Keep the request-triggered sweep as a backup.
- P0.1 makes running `sweep` twice harmless, so no lock is needed.
- Add `JobRun(name, started_at, finished_at, changed, error)` so the admin dashboard can show "last sweep 40 s ago".

### P0.6 Production database

- Use the existing `render.yaml` Postgres service, not the demo's SQLite.
- Plan for a paid database: Render's free Postgres is time-limited and has no backups.
- Turn on daily backups and test one restore before launch.

---

## 4. P1: core marketplace upgrades

### P1.1 One checkout, several growers

`Order` is already one grower's order, with its own rider, pickup code, weighing, complaint window and payout.
Keep it, and add a parent.

- **Model:** `Checkout(id, buyer_id, status, total_paise, gateway_order_id, payment_ref, created_at, paid_at)`,
  plus `Order.checkout_id` (nullable for old orders and subscriptions).
- **Cart (`views/buyer.py`):** `cart_add` stops emptying the cart when the grower changes. The session cart
  becomes `{'lines': {...}}` grouped by `seller_id` when shown. `templates/buyer/cart.html` shows one block per
  grower, each with its own delivery fee and minimum order.
- **Service:** `orders.create_checkout(buyer, lines_by_seller, ...)` calls today's `create` once per grower
  inside one transaction and fails as a whole. One payment covers the `Checkout`.
- **After payment:** `confirm_payment` marks each child order `placed`. Each grower accepts, packs and is
  settled on their own. Cancelling one child refunds only that child.
- **Coupons:** apply to the checkout and split across children in proportion to their goods, rounding in paise
  so the parts add up exactly. Add a test.
- **Limit:** at most 3 growers per checkout at launch (a setting), because each child needs its own rider.

### P1.2 Grower verification that fits home gardens

- `User.seller_status`: add `pending` and `rejected` to `none | active | suspended`.
- `views/seller.py:onboard` asks for a garden name, a short description and 2 garden photos, then sets
  `pending`, not `active`.
- **Admin queue:** a new section on `/admin/users` (or `/admin/growers`) with Approve and Reject (with a reason).
  Approval notifies the grower.
- The rider's garden check at first pickup (`home_photo`, `home_checked`) stays as the second step.
- **New columns on `User`:** `garden_name`, `garden_about`, `seller_kind` (home | small_farm). New table
  `GardenPhoto(user_id, photo, created_at)`.
- No documents for home growers. The UPI-name match plus the rider's visit is the check.

### P1.3 Status timeline with real states

- `Event`: add `from_status` and `to_status`, set by `_move` (P0.1).
- The order page (`templates/buyer/order.html`) already draws steps from `orders.STEPS`. It now reads times
  from events instead of the separate `*_at` columns. Keep those columns; reports use them.
- No new states. "Harvested" means nothing for flowers that are picked at dawn before the order. Today's
  states (placed, accepted, ready, rider, picked, delivered, settled, plus cancelled and disputed) already
  match what happens.

### P1.4 Buyer-chosen distance

- `User.radius_km` (nullable): the buyer picks 2, 3 or 5 km on home. It is capped by the admin
  `radius_km` setting.
- `views/buyer.py:_nearby_listings` uses `min(user.radius_km or max, max)`. The sort and filter sheet in
  `home.html` gets the option.
- No PostGIS: the area list is small and fixed.

### P1.5 Reviews of the flowers themselves

- `Rating`: add `listing_id` (nullable) and `freshness` (1-5). After delivery, the order page asks per item:
  "How fresh was the jasmine?"
- `templates/buyer/item.html` shows average freshness for that grower's item.
- Seller and rider ratings stay separate, so a late rider never lowers a grower's flowers.

### P1.6 Order chat and complaint replies (from TCP `Message` and `TicketReply`)

- `OrderMessage(order_id, sender_id, body, created_at, read_at)`. Only the order's buyer, grower and rider can
  read or write. It is open from `placed` until 24 hours after delivery, then read-only.
- Quick replies first ("Can you tie it as a garland?", "Leave it with the watchman"); free text is limited to
  300 characters.
- Phone numbers in messages are masked, matching how addresses are hidden.
- `ComplaintReply(complaint_id, sender_id, body, photo, created_at)`, so the admin and buyer can talk before a
  decision. The admin order page already shows weights, photos, payments and the timeline.
- No open DMs between strangers. That would be social media, which the product rules exclude.

### P1.7 Staff roles and an admin action log (from TCP's role decorators and `ActivityLog`)

- Replace `User.is_admin` with `staff_role` (none | support | manager | admin). Keep `is_admin` as a property
  for the templates.
- In `app/views/common.py`, `PERMS = {'resolve_complaints': {'support','manager','admin'}, 'approve_growers':
  {'manager','admin'}, 'change_settings': {'admin'}, 'ban_users': {'manager','admin'}}`, and a
  `@needs('approve_growers')` decorator that replaces `@admin_required` route by route.
- `AdminLog(actor_id, action, target_type, target_id, before, after, created_at)` is written by every admin
  POST: settings, bans, approvals, refunds and promos. Settings history comes from this log.

---

## 5. P2: later

- **Morning slot capacity:** `slot` already has `now` and `morning`. Add `DeliverySlot(area_key, date, capacity,
  booked)` once morning demand outgrows the riders.
- **Self-pickup:** only from a public pickup point a grower chooses (a temple gate, a shop), never their house.
- **Delivery partner adapter:** a `DeliveryProvider` interface (`create`, `status`, `cancel`) in
  `services/delivery.py`, with our own riders as the first implementation. Add Porter or others only once there
  is an API contract.
- **JWT API:** only when a native app is being built. The web app is already a phone-first PWA.
- **Insights:** repeat buyers, grower fill rate, and rider on-time rate on `/admin/insights`.
- **Festival calendar:** a simple table of dates (Pongal, Navaratri, Karthigai Deepam and others) that nudges
  growers a few days ahead. This comes before any forecasting model.

## 6. P3: AI, once there is data

- Demand forecasting per flower, area and festival, after a season of orders.
- A photo check that a listing photo shows the flower named.
- Never put a model in payment, stock or order-state decisions.

---

## 7. Order of work

| Step | Depends on | Size |
|---|---|---|
| 0 Migrations | nothing | S |
| P0.1 Race-safe changes and stock hold | 0 | M |
| P0.5 Scheduled sweep | P0.1 | S |
| P0.4 Photo storage | nothing | S |
| P0.3 SMS | DLT registration (paperwork) | S code, slow paperwork |
| P0.2 Razorpay and Route | P0.1, business KYC with Razorpay | L |
| P0.6 Paid Postgres and backups | 0 | S |
| P1.7 Staff roles and admin log | 0 | M |
| P1.2 Grower verification | P1.7 | M |
| P1.3 Timeline states | P0.1 | S |
| P1.4 Buyer distance | 0 | S |
| P1.5 Freshness reviews | 0 | S |
| P1.6 Order chat and complaint replies | 0 | M |
| P1.1 Multi-grower checkout | P0.1, P0.2 | L |

P0.4, P0.3 paperwork, and the Razorpay KYC can start at the same time as step 0.

## 8. Decisions needed from the owner

1. **Payment gateway:** Razorpay with Route (assumed here) or Cashfree Easy Split. Either needs the business
   registered for KYC.
2. **SMS provider and DLT sender ID.**
3. **Hosting budget:** a paid Render database and a cron job, or another host.
4. **Photo storage:** Cloudflare R2 (no egress fees) or S3.
5. **Growers per checkout:** a limit at launch (3 suggested).
6. **Seller details shown to buyers:** built as the audit read the rules: the marketplace shows the seller's
   name, an address and a customer-care contact, and keeps ID and tax numbers on file without displaying them.
   Growers choose the address shown (a stall or pickup point is fine). Lawyer to confirm; see docs/COMPLIANCE.md.

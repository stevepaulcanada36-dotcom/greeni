# Greeni

Home-grown fruit, vegetables and flowers from neighbours' gardens, ordered like a food-delivery app and delivered by local riders. The pilot starts in Coimbatore, then Chennai.

One account has three modes: **Buy**, **Sell** and **Ride**. Admins get an extra Admin tab.

## The order workflow

This follows the workflow blueprint, step by step (`app/services/orders.py`):

| # | Step | Who | Rule in the code |
|---|------|-----|------------------|
| 1 | List produce | Seller | Camera photo (location data removed), price per kg / bunch / piece, harvest date. Leafy items and flowers stay listed 48 h, fruit 4 days. |
| 2 | Browse and order | Buyer | Only sellers within 5 km. One seller per order. ₹150 minimum. |
| 3 | Pay | App | Money held until the check window ends. No cash on delivery. |
| 4 | Seller accepts | Seller | 10 minutes, or the order is cancelled and refunded. |
| 5 | Pack | Seller | A rider is called only when the seller taps Ready. The buyer may cancel free if packing takes over 40 minutes. |
| 6 | Rider accepts | Rider | Nearest online rider; one job at a time. No rider in 10 minutes: cancelled and refunded. |
| 7 | Weigh at pickup | Rider | Scale photo required. The bill follows the rider's weight but never goes above the order, and short weight is refunded automatically. A seller's first pickup also needs a garden photo: that's the home check. |
| 8 | Deliver | Rider | The buyer's 4-digit code. Buyer not home: no refund. |
| 9 | 3-hour check | Buyer | Complaint with photo. A buyer's first complaint up to ₹100 is refunded automatically; anything else goes to an admin. |
| 10 | Pay out | App | Seller 80% of goods kept, rider the whole delivery fee, we keep the commission minus the gateway fee. |
| 11 | Rate both ways | Everyone | Only after delivery, once per role. Seller stars show after 5 completed orders. |

Fees and timers can be changed on the admin **Fees and timers** page. Timeouts and payouts run at most once a minute on incoming requests, and `flask --app run sweep` runs them on demand (for a cron job).

## Built on

- **tcp_platform**: Flask application factory, blueprints per role, phone/OTP sign-in, admin approval, audit log, and Render deployment (`postgres://` fix, Procfile, no background worker on the free tier).
- **Delivery-app UX** (the pattern of apps like Swiggy, Zepto and Zomato, with Greeni's own design): location header with sticky search, category circles, horizontal shelves of growers as store cards, product cards with ADD buttons that turn into − / + steppers without reloading, a sticky "View cart" bar, a bottom sheet when you add from a second grower, a bill-details checkout with a sticky pay bar, and a green live-tracking header with the delivery code. Sellers and riders get a dark partner app with on/off switches.
- **Social side**: growers post photos of what is ready, what is growing (with a "ready in N days" date) and garden tips. Buyers see them as a Feed tab (Near you / Following), story bubbles and a "From the gardens" shelf on Home, and can like, comment, report a comment and order straight from a post. Followers are notified of new posts; admins can hide posts and reported comments.
- **Patterns from Swiggy/Zomato designs** (keertipurswani and mayankbansal93 low-level designs, SantoshMane07 zomato-app): a notification manager with pluggable senders (in-app now, SMS logged until connected), rider matching strategies (nearest, or best-rated nearby riders for buyers rated 4.8+), a delivery fee strategy (flat, with an optional per-km admin setting), and a pickup code the seller gives the rider as well as the delivery code the buyer gives.
- **Admin insights** (after the Instamart store-intelligence dashboard): produce sold, average order, cancellation rate, pay-to-door minutes, orders per day, categories against grower ratings, growers, areas and top items.
- **adventurer_meta**: follow-first feed. Growers sit in a row of story bubbles, and the feed switches between Nearby and Following. Also one account with modes, and trust labels shown beside every profile.

## Run it locally

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
copy .env.example .env
.venv\Scripts\flask --app run seed-demo
.venv\Scripts\python run.py
```

Open http://localhost:5000. In test mode the sign-in code appears on screen. The sample accounts are made up: buyer `9000000005`, sellers `9000000001` to `9000000003`, rider `9000000009`, admin `9000000000` (or whatever `ADMIN_PHONE` is set to).

Tests: `.venv\Scripts\python -m pytest -q`

## Not done yet (needed before real customers)

- **Payments are simulated.** No real money moves. A gateway that holds funds and splits payouts (for example Razorpay Route) must be added in `app/services/payments.py`.
- **No SMS.** Codes show on screen when `OTP_DEV_MODE=true`. Connect an SMS provider in `app/services/otp.py` and set it to `false`.
- **Rider ID checks are manual.** An admin approves riders after checking ID, licence and training offline.
- **Masked calling, push notifications and live map tracking** aren't built. Pages refresh every 20–30 seconds instead.
- **Web app, not a store app.** It works in a phone browser and can be added to the home screen. A web page can't force camera-only photos; the camera opens by default.
- **Legal:** before launch, check the e-commerce rules that start on 1 January 2027 (seller name, address and ID display) and FSSAI licensing with a lawyer or CA. Areas, not house addresses, are shown to protect sellers.

## Deploy on Render

`render.yaml` creates the web service and a free Postgres database. Set `ADMIN_PHONE` in the dashboard. Uploaded photos are stored on local disk, which Render's free tier wipes on every deploy, so move uploads to object storage before a real launch.

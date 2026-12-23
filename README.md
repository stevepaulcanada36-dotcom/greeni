# Greeni

Home-grown fruit, vegetables and flowers from neighbours' gardens, ordered like a food-delivery app and delivered by local riders. Greeni launches in Chennai and Coimbatore, with flowers first.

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
- **Flowers first**: Greeni launches with flowers and pooja leaves only, which need no FSSAI food-safety registration. Vegetables and fruit are built in but switched off ("Soon" on the home screen) until an admin turns on `sell_veg` / `sell_fruit` in Settings. Flowers are sold the Tamil Nadu way (jasmine by the mulam, loose flowers per 100 g, roses per piece), tagged by use (pooja, hair, garlands, decoration, gifting) and come off sale at 9 pm on the day they are listed.
- **Products first, not social media**: no feed, likes or comments. Growers post garden photos on their own profile; for 24 hours each post is also a story bubble in the shop that opens in a small pop-up with an ADD button for the linked flower.
- **Live freshness checks**: growers photograph their flowers in the app's own camera; buyers see the photo, the server's time, and an open-source AI's opinion, good or bad. How it works, how accurate it is and what it can't do: [docs/FRESHNESS.md](docs/FRESHNESS.md).
- **Daily pooja flowers**: subscribe to any flower every day or on chosen days (say Tuesday and Friday). At 6 pm the evening before, the order for the 7–10 am slot is made and the buyer gets a payment link (UPI Autopay can replace this once payments are connected). Pause or stop any time.
- **From the Uber Eats clone (Grub)**: coupons (percent, rupees off or free delivery, with minimums, first-order and per-buyer limits, managed by admins and paid from Greeni's commission, never the grower's or rider's share), saved addresses picked at checkout, favourite flowers, a sort and filter sheet (nearest, fastest, freshest, price, top rated, most ordered), an optional grower extra such as "tied into a garland", an Order again row, an order-placed screen, welcome screens on the first visit and dark mode (follows the phone, or set on the Account page).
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

Tests: `.venv\Scripts\python -m pytest -q` (the browser journey in tests/e2e needs `playwright install chromium` once)

Changed a model? Run `.venv\Scripts\flask --app run db migrate -m "what changed"`, check the file it writes in `migrations/versions`, and commit it with the change. `python run.py` and `flask init-db` bring the database up to date.

## Not done yet (needed before real customers)

The code for a real launch is built: Razorpay payments with a refund outbox and retried webhooks; SMS sign-in codes through MSG91; private photo storage on Cloudflare R2 or S3; a scheduler for timeouts and payouts; grower and rider verification; staff roles, an admin log and two-person approval for large refunds; payout reconciliation; support tickets with the legal grievance deadlines; draft policy pages; rate limits, error reporting and a problems panel; database migrations; and race-safe stock and payouts, tested on PostgreSQL. What's left are accounts and paperwork in the owner's name, listed step by step in [docs/LAUNCH.md](docs/LAUNCH.md). A real server (`OTP_DEV_MODE=false`) refuses to start until they're set. The full upgrade plan is in [docs/BLUEPRINT.md](docs/BLUEPRINT.md).

- **Payouts are sent by hand.** `/admin/money` lists what each grower and rider is owed; staff record the UPI reference after paying. Automatic split payouts (Razorpay Route) are not built.
- **ID checks happen offline.** Staff call growers and meet riders, then record the checks in the app.
- **Calls and live tracking.** Buyer, grower and rider talk through order chat. Masked calls need a number-masking line (`CALL_BRIDGE_NUMBER`); phone alerts need Web Push keys (`flask vapid-keys`). There is no live map.
- **Web app, not a store app.** It works in a phone browser and can be added to the home screen. Ordinary photo uploads can come from the gallery; live freshness checks are camera-only.
- **Legal:** docs/COMPLIANCE.md maps the Consumer Protection (E-Commerce) Rules and the dark-pattern guidelines to what the app does. Growers show buyers an address of their choice and a care number; ID and tax numbers are kept, not displayed. The policy pages are drafts for a lawyer to review. FSSAI licensing is needed before food items.

## Deploy on Render

**Free public trial** (email sign-in, lasting data, test payments, no cost): [docs/FREE_HOSTING.md](docs/FREE_HOSTING.md).

`render.yaml` creates the web service and a Postgres database, and its build applies the migrations. Fill in the keys it lists (see [docs/LAUNCH.md](docs/LAUNCH.md)); the service won't start without them. Use paid plans for a real launch: the free web service sleeps and the free database expires after 30 days with no backups.

## Live demo and videos

- Live demo: https://greeni-demo.onrender.com (Render free plan, Singapore). Sign-in codes are shown on screen and payments are simulated. The sample data is rebuilt on every deploy and restart, so testers can't break it for long. The first visit after a quiet spell takes about a minute while the free server wakes.
  Coimbatore: buyer 9000000005, growers 9000000001-4, rider 9000000009. Chennai: buyer 9000000015, growers 9000000011-13, rider 9000000019. Admin 9000000000.
- Videos: `demo/record.py` drives the app in a phone frame, adds an ElevenLabs voiceover (the built-in George voice, or `GREENI_VOICE_ID`), then joins them with ffmpeg. It uses its own fresh database under `demo/out`. Put `ELEVENLABS_API_KEY` in `.env` (`demo/set-key.ps1` does it without showing the key); the key needs Text to Speech access. Narration is cached per line, so re-recording only spends credits on changed lines. `--free` uses a free Microsoft voice instead.

      pip install edge-tts playwright && playwright install chromium
      python demo/record.py intro   # about 70 s
      python demo/record.py demo    # about 4 min walkthrough: buyer, grower, rider, admin

  Each video comes with an `.srt` caption file.
- Photos: the sample shop uses freely licensed photos (CC0, CC BY, CC BY-SA) from Flickr and the WordPress photo directory, found through Openverse. They live in `app/static/photos`, and `credits.json` there names each photographer, licence and source; the app shows them at `/credits` (Account, Photo credits). Real growers upload their own.

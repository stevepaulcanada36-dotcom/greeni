# Greeni on free services

A public trial that costs nothing: people sign in with a code sent to their email, and accounts, orders and
photos last. Payments are tests, and a bar on every page says so. Real money needs `docs/LAUNCH.md`.

| Part | Service | Free limit (December 2026; check when you sign up) |
|---|---|---|
| App | Render, free web service | Sleeps after 15 minutes without visitors; 750 hours a month shared by all your free apps |
| Accounts, orders, photos | Neon Postgres | 1 GB per project (about 6,000 photos), 100 compute hours and 5 GB of traffic a month; does not expire |
| Sign-in and alert emails | Brevo | 300 emails a day |

Why not Render's own free Postgres: it is deleted after 30 days.
Why email and not SMS: Indian SMS needs a registered business (DLT) and is paid.

## Set it up (about 20 minutes)

1. **Neon** (neon.com): create a project in the Singapore region. Copy the *pooled* connection string.
2. **Brevo** (brevo.com): under Senders, add and verify the address emails should come from. Under SMTP & API, create
   an API key. If Brevo limits keys to known IP addresses, turn that off: a free Render app has no fixed address.
   A sender at your own domain reaches inboxes far more reliably than a Gmail address.
   To use Resend instead, set `EMAIL_PROVIDER=resend`; it needs your own domain.
3. **Render**: New > Blueprint > this repository, with `render-free.yaml` as the Blueprint path. Fill in:

   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | Neon's connection string |
   | `EMAIL_API_KEY` | the Brevo key |
   | `EMAIL_FROM` | the address you verified |
   | `ADMIN_EMAIL` | your own email: it becomes the admin when it signs in |
   | `SUPPORT_EMAIL` | where people can write to you |
   | `WEBSITE` | the site's address, starting with `https://` |

   Enter keys only on Render's page. Never put them in a file, a chat or the repository.
4. Open the site, sign in with your `ADMIN_EMAIL`, and open `/admin/`.
5. Sign in on a second device with another address, apply to sell, and approve it at `/admin/people`.

The app refuses to start if a needed value is missing. The Render log names it.

## Good to know

- **Do not set up the 5-minute scheduler** (`sweep.yml`) here. It would keep Render and Neon awake and use up both
  free allowances. Timeouts run when someone opens a page instead, so they can be late when nobody is around.
- **Mobile numbers are typed in, not checked.** Admin pages mark them "number not checked". Call before approving a
  grower or a rider.
- **Order alerts** go by email too, at most 150 a day (`EMAIL_ALERTS_PER_DAY`), so codes still get through.
- **Backups:** Neon's free plan keeps only a short history. Export the data now and then with `pg_dump`.
- **Nearly full?** Move photos to Cloudflare R2 (`STORAGE=s3`) before the database reaches its limit. Photos already
  in the database are not moved automatically.

## From trial to real orders

Keep the same database. Then add Razorpay live keys and the legal details, set `PAYMENT_PROVIDER=razorpay`, remove
`PILOT`, and move to a paid server with database backups. Clear the trial orders first: they were never paid.

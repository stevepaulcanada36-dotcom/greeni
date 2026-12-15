# Compliance map

How Greeni meets the Consumer Protection (E-Commerce) Rules, 2020 (marketplace entity duties), the Guidelines for
Prevention and Regulation of Dark Patterns, 2023, and the Digital Personal Data Protection Act, 2023. This is an
engineering map, not legal advice: a lawyer must review it, and the draft policy pages, before real orders.

## Marketplace identity (shown on every buyer page)

| Duty | Where |
| --- | --- |
| Legal name, principal address, website, contact details | Footer on buyer pages, `/legal/*`, receipts. From env: `LEGAL_NAME`, `LEGAL_ADDRESS`, `WEBSITE`, `SUPPORT_PHONE`, `SUPPORT_EMAIL` |
| Grievance officer name, designation and contact | `/legal/grievance`, `/support`. Env: `GRIEVANCE_OFFICER`, `GRIEVANCE_EMAIL`, `GRIEVANCE_PHONE` |
| A real server refuses to start without them | `app/checks.py` |

## Grievances

| Duty | Where |
| --- | --- |
| Ticket number for every complaint | `Ticket.code` (GT000123), opened from Help or automatically from an order complaint |
| Acknowledge within 48 hours | `Ticket.ack_due`; a staff reply or Acknowledge sets `acknowledged_at` |
| Resolve within one month | `Ticket.resolve_due`; resolving records the outcome the person sees |
| Escalate when late | The sweep (`support.escalate_overdue`) flags late tickets and alerts operations staff |
| Track status | `/support/<id>` for the person; `/admin/tickets` for staff |

## Seller information

| Duty | Where |
| --- | --- |
| Seller name, address, customer-care number shown to buyers | Grower page "Seller details" and the receipt. The grower chooses the address (stall or pickup point allowed) |
| Seller identity supplied to the marketplace | Application at `/sell/start`: ID type and last 4 characters (full ID checked on a call), GSTIN, MSME number. Kept, not displayed |
| Seller agreement | Versioned (`SELLER_AGREEMENT_VERSION`); acceptance time stored on the user |
| Verification before selling | Applications wait at `/admin/people`; approval records who and when. A verified name can't be changed without support |
| Receipt names the seller | `/order/<id>/receipt`: "Sold by" and "Marketplace" side by side, same size |

## Prices, ranking and ads

| Duty | Where |
| --- | --- |
| Total price shown before payment, with delivery and discounts itemised | Cart and pay pages |
| Ranking parameters disclosed | `/legal/ranking`, kept in step with `buyer.sort_items` |
| No paid ranking; ads labelled | No paid placements exist. If added, use the `.badge-ad` "Ad" label |
| No fake discounts | A "was" price shows only if the grower charged that higher price in the last 30 days (`PriceHistory`, `compliance.earlier_price`) |

## Cancellation and refunds

Policies at `/legal/cancellation` and `/legal/refunds` describe the actual code paths in `services/orders.py`.
Refunds go through an outbox (`Refund`) so none is lost when the gateway is down; `/admin/money` shows any stuck.

## Dark patterns

`/legal/dark-patterns` lists the 13 practices and how Greeni avoids each. Re-run the check before each release
that changes checkout, cart, subscriptions or notifications, then update `DARK_PATTERN_AUDIT_DATE`.

## Personal data

Summarised in `/legal/privacy`. Photos sent with seller applications and complaints are visible only to the
uploader, the other party to the order where relevant, and staff (see `/media` access rules in `app/__init__.py`).
Retention periods in the privacy page still need a deletion job; see the launch checklist.

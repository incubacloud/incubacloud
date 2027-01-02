# Billing

!!! info "IncubaCloud SaaS"
    Billing applies to the hosted service. A panel you install yourself has no
    plans or invoices.

## Plans

| Plan | Monthly | Annual (per month) | Production Odoo | Control plane backups |
| --- | --- | --- | --- | --- |
| Free | 0 € | 0 € | 1 | — |
| Starter | 19 € | 15.83 € | 5 | 7 days |
| Pro | 49 € | 40.83 € | 50 | 30 days |
| Agency | 149 € | 124.17 € | 150 | 30 days |

Prices exclude VAT.

- **Production Odoo** is what your plan counts: the Odoo instances you run in
  production.
- **Servers** you [order from us](../hosts/hire.md) do not count towards your
  plan. Servers of your own you can connect: 1 on Free, 5 on Starter, 50 on Pro
  and 100 on Agency.
- When you add a server of your own or a production Odoo and your plan has no
  room left, the panel tells you before the form how to expand it.
- **Control plane backups** are the automatic backups we take of your control
  plane. Your instances' backups keep the retention of their backup destination —
  see [Backups](../backups/index.md#how-long-backups-are-kept).
- On Free, the control plane sleeps when idle and wakes on the next request.
- **Agency** includes its own server for your control plane: a server that runs
  only your control plane, ready within 1 business day of subscribing to Agency
  or changing to it. It is kept for as long as your subscription stays on
  Agency.

!!! tip "Stagings and previews are not counted"

    Only **production** Odoo uses up the allowance. Stagings — the test copies
    you clone from production — and the previews of pull requests run on
    servers you already pay for, so we do not charge a slot for them. Neither
    does the limit on extra Odoo below.

Annual billing is paid once a year and costs ten monthly payments: two months
free. You choose monthly or annual billing at checkout. Changing plans keeps
that billing period.

You can change between monthly and annual billing from your panel or your
customer portal. A change to annual billing takes effect at once: you are shown
the amount and the year is charged that day, and the year starts when the
month you have already paid ends, so your renewal day does not change. A change
to monthly billing takes effect at your next renewal, at the end of the year
you have paid, and until then you can cancel it. When the change to annual
billing is not available, your panel tells you why.

## Extras

If you need more capacity without jumping a tier, add extra production Odoo or
servers of your own from `My account → IncubaCloud → Extras`. Per unit and
month:

| Plan | Extra Odoo | Extra server of your own |
| --- | --- | --- |
| Starter | 1.50 € | 3 € |
| Pro | 1 € | 2 € |
| Agency | Not sold | 1.50 € |

Prices exclude VAT.

Free has no extras. On Agency you can only add servers of your own: its 150
production Odoo are fixed.

- **Adding one** charges your saved card right away for the days left in your
  current billing period: the unit price for your billing period × days left ÷
  days in the period. For example, an extra Odoo on a monthly Starter
  subscription with 12 of its 31 days left costs 1.50 € × 12 ÷ 31 = 0.58 €, plus
  VAT. An amount under 0.50 € is not charged at once: it is added to your next
  renewal invoice. From then on it renews with your plan.
- **Removing one** takes effect at your next renewal: you keep it until then, and
  it is not billed again. Nothing is refunded. One you are still using cannot be
  removed; free the Odoo or the server first.
- The price of extras follows your plan: after a plan change, your extras renew
  at the new plan's price.

## VPS billing

If you [order a VPS](../hosts/hire.md) through the platform with hourly
billing, it is **paid in advance, by the month**, at the monthly price shown in
the order. The price is the provider's list price excluding VAT, plus a management
margin, the same on every plan. Your control plane shows the exact hourly and
monthly price before you order. VAT is added on our invoice.

A month is a month of your subscription, from one renewal to the next. When you
order the server, we charge the days until your next renewal; each renewal then
charges the next month of every such server you have together with your plan,
or its next year if your plan is annual. If you delete a server before the end
of the period you paid for, its unused days are credited to you and deducted
from your next invoice, or refunded to your card if none follows (see
[Cancellation](../hosts/hire.md#cancellation)). A server we charged for and
could not deliver is refunded in full. An ordered VPS does not count against
your plan, so it never adds an extra line.

If you [bring your own VPS](../hosts/connect.md), we bill nothing for the ones
your plan includes. [Your plan](#plans) says how many you can connect, and
[Extras](#extras) what each one more costs.

## Payment

We use [Stripe](https://stripe.com). Payment is by card; the card is saved
(tokenized by Stripe) to charge the recurring subscription.

## Invoices

Invoices are generated automatically and stored under
`My account → Invoices`. They're VAT-compliant for EU customers. What is
charged at once — an upgrade, an extra, or managed backup storage ordered,
reactivated or moved to a bigger tier — gets its own invoice there, with the
same taxes as your subscription invoices.

Prices are shown excluding VAT. Customers in Spain, and customers elsewhere in
the EU without an EU VAT number validated in VIES, are charged Spanish VAT
(21%); businesses elsewhere in the EU with a VIES-validated VAT number are
invoiced under the reverse-charge mechanism; customers outside the EU are not
charged VAT. Enter your VAT number in the billing address at checkout; we check
it in VIES, and while the check is pending you are charged VAT. After your
first order it can only be changed by us: contact us, and the change applies
from your next invoice.

## Support

Support covers the management platform only — not Odoo functional consulting
or custom-code support. Email support is at
[support@incubacloud.io](mailto:support@incubacloud.io), and the times are to
our first reply:

| Plan | Support |
| --- | --- |
| Free | Documentation |
| Starter | Email, first reply within 3 business days |
| Pro | Priority email, first reply within 1 business day |
| Agency | Email, first reply the same business day, plus live chat |

- **Live chat** (Agency) opens from your customer portal,
  `My account`, during business hours.
- **Business days** are Monday to Friday, except public holidays in Barcelona
  (Spain). **Business hours** are 9:00 to 18:00, Madrid time.

## Changing plans

`My account → IncubaCloud → Change plan`, or from your control plane.

- **Upgrading** — takes effect immediately: limits are raised on the spot, and
  your control plane is usually unavailable for about 2 minutes while the new
  plan is applied. Before applying it we show you what it costs, and your saved card is charged
  the price difference between the two plans for the days left in your current
  billing period: (new price − current price) × days left ÷ days in the period,
  with the same taxes as your subscription invoices. For example, moving from
  Starter to Pro on a monthly subscription with 12 of its 31 days left
  costs (49 € − 19 €) × 12 ÷ 31 = 11.61 €. An amount under 0.50 € is not charged
  at once: it is added to your next renewal invoice. From your next renewal the
  subscription bills the new plan's price. If the payment fails, your plan does
  not change and you are told so; update your card under
  `My account → IncubaCloud → Payment method` and try again. The price of
  extras follows your plan: after a plan change, your extras renew at the new
  plan's price.
- **From Free** — moving from Free to a paid plan goes through checkout: the new
  plan applies once that payment goes through.
- **Downgrading** — scheduled for the start of your next billing cycle, if your
  usage fits then; you keep the higher tier until then. You can cancel a pending
  downgrade at any time before it applies. Nothing is refunded when you
  downgrade, remove or cancel something: you keep what you paid for until your
  next renewal, and the change applies then. The exception is a change
  [on hold](#change-on-hold).

!!! warning "Downgrading with too many resources"
    A downgrade is refused while you use more production Odoo than the target
    plan allows; towards a paid plan you can choose instead to keep the excess
    as paid extras. A move to Free is also refused while you still have an
    on-demand VPS, active managed backup storage or extras: release, cancel or
    remove them first.

### A change that does not fit at the renewal { #change-on-hold }

Your usage can grow after you schedule a downgrade. Your panel and your customer
portal say so while it does not fit, and we email you 7, 3 and 1 days before the
renewal (also 15 days before, on an annual plan). You can remove what is over,
keep it as extras at the price shown, or cancel the change. We never add extras
you have not accepted.

If it still does not fit on the day of your renewal:

- Your current plan renews for another period, monthly or annual, and the change
  stays **on hold**.
- We check your usage every day and apply the change as soon as it fits. We tell
  you by email at each renewal it is still on hold.
- We then credit you the difference between the two plans for the days left in
  that period, as credit balance: it is deducted from your next invoice or, if
  there is no further invoice, as when you move to Free, refunded to your card
  within 1–2 business days.

Removing an extra you are still using follows the same rule.

## Credit balance

When you delete a server before the end of the period you paid for, or a smaller
plan that was on hold is applied, the days left are credited to you as credit
balance, with a credit note. It is deducted from your next invoice. Your portal
and the **Plan** page of your panel show it with each credit note: why, when and
how much.

You can also have it refunded to your card at any time: open **Plan** in your
panel, or your account page, and press **Refund to my card**. The refund goes to
the card you paid with and usually takes 5 to 10 business days to appear on your
statement, depending on your bank. No new invoice is issued.

The button is not offered while you have an unpaid invoice, which your balance
pays first, while one of your payments is not confirmed or while your account is
set to close. What was not paid by card we refund by bank transfer.

## If a payment fails

We retry and notify you. If the subscription stays unpaid, the platform steps in
progressively, counting from the day the payment was found overdue:

- **After ~7 days** — on-demand VPS and managed backup storage are released. A
  VPS is destroyed once a snapshot of its disk is taken; managed backup storage
  keeps its bucket, but your access to it is revoked.
- **After ~14 days** — your control plane is suspended: stopped, with its data
  kept.
- **After ~30 days** — your control plane is deleted, together with those VPS
  snapshots and storage buckets. We keep one copy of the control plane for 30
  days: see [Coming back](#coming-back).

Paying before the deletion brings your control plane back and gives you access
to your managed backup storage again. A released VPS is not rebuilt for you:
once you have paid, open it in your panel and use **Restore server** to bring
its disk back from the snapshot. Servers you connected yourself are not touched
at any step.

## An unused Free control plane

A Free control plane nobody uses for 14 days is suspended; we email you three
days before. You can reactivate it with one click from
`My account → IncubaCloud`. If it stays suspended for 30 days it is deleted,
with a reminder a week before.

Free includes no backups you can recover. We keep daily recovery copies of the
control plane for 3 days, only for failures on our side, and they are deleted
with it.

## Cancellation

You can cancel at any time from `My account → IncubaCloud → Cancel
subscription`; only the owner of the account can. Before you confirm, the page
lists what your account has — instances, servers, managed backup storage and
extras — so that you can download what you need first.

- **A paid plan whose current period is paid** — your subscription is not
  renewed: you keep the service until the last day you paid for, and nothing is
  refunded. Until then you can undo the cancellation from the same page; while
  it is scheduled you cannot change your plan or buy anything. The next day we
  delete your control plane and its instances, every VPS you
  [ordered through the platform](../hosts/hire.md) (without a snapshot), your
  managed backup storage and every backup we hold of them, and we keep no copy.
  The storage over your tier up to that day, the hours of any VPS not yet paid
  in advance, and any amount carried to your next renewal, are invoiced then and
  charged to your saved card; that invoice stays due if the charge fails. Any
  credit balance you have is applied first to that invoice, and we refund the
  rest to your card within 1–2 business days.
- **Delete now** — the same page can delete everything straight away; you type
  your subdomain to confirm. You give up the rest of the period you paid for and
  nothing is refunded for it, which includes the days already paid for your
  servers, except on an annual plan: there, the unused days of your servers with
  hourly billing are credited, applied to your final invoice if there is one, and
  the rest is refunded to your card within 1–2 business days. The hours of any
  VPS not yet paid in advance and any amount carried to your next renewal are
  invoiced, and we refund any credit balance you have to your card within 1–2
  business days.
- **Free, an unpaid period, or a control plane not running yet** — there is no
  paid period to keep, so your account is closed and deleted at once. Any unpaid
  invoice stays due.

If you contracted as a consumer, you can withdraw within 14 days. After the free
month of Starter, you can ask for a full refund of the first charge within 7
days of it. See the [Terms](https://www.incubacloud.io/terms), Section 5.

Servers you connected yourself, and backups you send to storage of your own,
are not touched. A deletion you ask for cannot be undone, and nothing can be
recovered afterwards. We email you when it is done.

### Coming back

After a cancellation you asked for, nothing is kept: sign in and pick a plan
whenever you like to start again with a new, empty control plane.

When we remove the control plane of a paid plan for another reason — after
non-payment, for example — we keep **one copy of it for 30 days**. The disk
snapshot of a VPS released with it, the server's IPv4 address (when it could be
held) and its firewall are kept for the same 30 days, then deleted. If you come
back within that window, signing in and picking a plan offers you two paths:

- **Recover my data** — we redeploy your control plane and restore that copy
  into it. Your subdomain, data and settings come back as they were at the
  moment of removal. Recovering needs a paid plan: Free has no backup service to
  restore the copy with. A VPS released with the removal is not rebuilt for you:
  open it in your panel and use **Restore server** to bring it back from its
  disk snapshot, with the same IP address when it could be held.
- **Start from scratch** — a new empty control plane on the same subdomain. The
  copy is deleted, so this one asks you to type your subdomain to confirm.

After the 30 days the copy is destroyed and cannot be recovered. Free has no
copy you can recover, so coming back always means starting fresh.

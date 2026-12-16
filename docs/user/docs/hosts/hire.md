# Order a VPS through the platform

!!! info "IncubaCloud SaaS — paid plans"
    On-demand VPS ordering is available on the hosted service, on paid plans
    (Starter and up). Self-hosted deployments and Free-plan accounts
    [connect their own VPS](connect.md) instead.

Order a Hetzner Cloud or OVHcloud Public Cloud VPS without leaving
IncubaCloud. The platform creates the server, locks SSH down to the platform,
installs Docker and the proxy, and registers it as a host ready to receive
instances.

## Pricing

The order shows the server's provider, region, size, price and billing before
you pay. The price is the provider's list price excluding VAT, plus a management
margin, the same on every plan; VAT is added on our invoice.

With hourly billing, the server is **paid in advance, by the month**, at the
monthly price shown in the order. A month is a month of your subscription, from
one renewal to the next, not a calendar month:

- **When you order it**, we charge the days from that day until your next
  renewal, in proportion to the monthly price. If that charge fails, the server
  is not created. Ordering a server and deleting it on the same day costs one
  day.
- **Each renewal** then charges, together with your plan and your backup
  storage, the next month of every such server you have, or its next year if
  your plan is annual.
- **If its provider raises its price**, we may apply the new price from your
  next renewal, telling you at least 30 days before. The price of a server does
  not change during the period you have paid.

Monthly billing, where the order offers it, is set out in the Terms of Service
(Section 4A).

An ordered VPS does not count against your plan, so it never adds an extra
(see [Billing → Extras](../billing/index.md#extras)).

## Walkthrough

### 1. Open your Hosts dashboard

In your control plane, go to `/cloud/hosts` and click **Order VPS**.

### 2. Pick provider, location and size

The form goes in that order. The provider comes first, Hetzner or OVHcloud:
one comes chosen; change it if you prefer the other. The locations and sizes
then are those the provider has in stock right now, read from it when the form
opens and each time you change provider, so nothing you pick is already out of
stock.
Choose a location in the region you want, close to your users. Each size shows
the exact hourly and monthly price for that location, before VAT, and that is
what you will pay.

If the provider has nothing in stock, the form says so in plain words and
orders nothing; try again later or choose another provider.

Each size also says how many users at once it is **recommended for**, or that
it is for tests only. Type the number of people who will work in Odoo at the
same time in **How many people will use Odoo at once?**, and once a location is
chosen the cheapest size recommended for them is picked for you; a smaller one
says so under the list. The figure follows Odoo's own formula, explained in
[From zero to Odoo](../getting-started/zero-to-odoo.md#2-choose-the-server).

### 3. Choose the hostname

If the platform manages your DNS, the new host gets a name like
`vps1.<your-subdomain>.incubacloud.io` automatically. You can point your own
DNS at it later for custom domains.

### 4. Confirm

If the panel has no backup destination yet, **Set up managed backup storage next** is
ticked under the size: a production instance cannot be deployed without one.
Once the server is ordered, the next window offers the
[managed backup storage](../backups/index.md#managed-backup-storage) with each
tier's price, and none chosen. Choose one and confirm it to order it, and it
becomes the panel's default destination; **Skip** orders nothing.

Provisioning takes a couple of minutes end to end:

1. Create the server at the provider.
2. Generate an SSH keypair and lock SSH to key-only access, firewalled to the
   platform.
3. Harden the host, then install Docker and Traefik (Full Setup).
4. Run the health probe.

When the job ends in green, the host shows up in your list, ready for deploys.

**Monitoring.** The server sends its metrics to the platform on port 9443. If you
restrict its outbound traffic, allow that port.

## Cancellation

Open the host, and delete/release it from the host actions. If you delete a
server with hourly billing before the end of the period you paid for, the days
after the day you delete it are credited to you, in proportion to what you paid,
with a credit note. That balance is deducted automatically from your next
invoice; if deducting it would leave less than 0.50 € to pay, it waits for the
following one. If your subscription ends without a next invoice (because you
close your account, move to the Free plan or your Starter trial ends), we refund
the balance to your card within 1–2 business days.

On an annual plan, the server is paid with the plan: when you order it, we
charge the days until your next renewal, and each renewal charges the following
year. If you delete it before the end of the period, its unused days are
credited to you at the price you paid, with nothing recalculated and no
penalty. As your next invoice may be up to a year away, you can ask us at any
time, by writing to support@incubacloud.io, to refund that balance to your card
instead, and we do so within 1–2 business days.

No balance arises from a server we delete for non-payment, at the end of a
Starter trial or together with your account. See
[Billing → Cancellation](../billing/index.md#cancellation) for what happens to
your servers when you close your account.

## Troubleshooting

??? note "Ordering is refused on my plan"
    The Free plan cannot order on-demand VPS. Upgrade to a paid plan or
    [connect your own server](connect.md). On a paid plan, ordering needs a card
    saved for your subscription and no unpaid invoices: add the card under
    `My account → IncubaCloud → Payment method`, or pay the invoice under
    `My account → Invoices`, and order again.

??? note "The order is refused: out of stock"
    The provider ran out of a size in that location after the form read its
    stock. The form reads it again and offers only what is left; pick another
    location or size and order again. A failed provision offers **Retry in
    another location**, listing only locations in stock for that size. If we
    charged you for a server and it cannot be delivered, because the order fails
    or is cancelled before the server is ready, we refund the whole amount to
    your card within 1–2 business days.

??? note "Provisioning failed: rate limit"
    Hetzner enforces creation rate limits. Wait 5 minutes and retry.

??? note "I want extra storage or a snapshot service"
    Out of scope today. Use the host's local disk plus [backup destinations](../backups/index.md)
    pointed at S3-compatible storage or an SFTP server — same outcome, portable across providers.

## See also

- [Connect your own VPS](connect.md) if you already have infrastructure.
- [Hosts overview](index.md).

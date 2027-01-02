# Try Starter free for a month

!!! info "IncubaCloud SaaS"
    The free month is offered on the hosted service at incubacloud.io. A panel
    you install yourself has no plans.

The monthly Starter plan, with its first month free: the plan, its managed
backup storage and a server, at no cost. You give a card, which your bank checks
without charging anything, and you can cancel at any time before the first
charge. The full conditions are in the
[Terms of Service](https://www.incubacloud.io/terms), Section 4B.

## What is included

- **Starter**, as any Starter account: see [Plans](../billing/index.md#plans).
- **Managed backup storage** of Starter's tier, set up as your panel's backup
  destination. Storage beyond your tier is not charged that month.
- **A server** with 2 vCPU and 8 GB of RAM on OVHcloud, in the EU. The payment
  step, your panel's home page and Hosts show its provider, size and region
  before you add it.

Anything else you buy during the free month (extras, more backup storage, other
servers or a higher plan) is charged when you buy it, for the days left until
the first charge. Annual billing is not available during the free month.

## What you need

- **A card.** Your bank checks it when you start, and nothing is charged.
- **An account that has not had it.** The free month is offered once per
  account and once per card, to new accounts and to Free accounts. An account
  with an unpaid invoice has to pay it first.

## Start your free month

### With a new account

1. On [the pricing page](https://www.incubacloud.io/pricing), click
   **Start my free month**.
2. Choose how you sign in, **GitHub** or **Google**, then the subdomain of your
   panel, and accept the Terms: see
   [Create your account](signup.md#2-choose-your-subdomain-and-sign-in).
3. Fill in your billing address.
4. The payment step shows **Your first month is free**: **Today** with nothing
   to pay, then the date of the first charge and what it charges, line by line.
   The total comes without the free server and with it, as you pay for that
   server only if you add it. The step also says where it will be.
5. Enter your card, accept the Terms and click **Start my free month**.

The confirmation says that nothing has been charged. The month starts when your
panel is ready: we email you then, **Your free month of Starter has started**,
with the date and amount of the first charge and a link to cancel.

### From a Free account

Click **Try Starter free for a month** in your customer portal
(`My account → IncubaCloud`), or on the first steps or Hosts of your panel.
Then fill in the billing address and the payment step as above. Your account
moves to Starter, and the month starts then.

## Your free server

The server is not created by itself. On **Projects**, the
[first steps](index.md#the-first-steps-list) offer
**Add your free server**; Hosts has the same button. The server is free until
the first charge; from then it is billed with your plan, a month in advance, at
the monthly price shown when the free month began.

**A server with no instance is removed.** If no instance has been deployed on it
7 days after it was created, we take a snapshot and remove it, and we email you
2 days before. Your free month goes on. For 7 days you can open the server in
your panel and use **Restore server**: it comes back as it was, on a new IP
address, free until the first charge. An account gets one free server: a removed
one is not replaced.

**When all the free servers are taken**, the text next to the button says
**All the free trial servers are taken right now. Try again tomorrow, or order a
server now.** Your free month runs meanwhile: Starter and its backups work as
usual. Try again the next day, or [order a server](../hosts/hire.md), which is
charged.

## Before the first charge

- Your panel's home page and your customer portal show the date and the amount of
  the first charge, before VAT, throughout the free month.
- We email you **7 and 2 days before**, with the amount, the date and the card we
  will charge, and a link to cancel. If you have added your free server, the
  email also has **Change server**.
- **The first charge** is made on the same day of the following month, or on the
  last day of that month if it is shorter. One invoice charges, in advance, the
  next month of Starter, of your backup storage and of each of your servers. We
  email you **Your first payment has been charged**. From then on your
  subscription continues as any other paid plan.

If that charge fails, we email you and try again once a day for 3 days; saving a
new card from the email tries again within minutes. Your servers keep running.
If it is still unpaid after the third day, the invoice is cancelled with a credit
note, you owe nothing, and the free month ends as if you had cancelled it.

## Cancel

You can cancel at any time before the first charge, with **Cancel the free
month**, which asks you to confirm. It is in:

- the band on your panel's home page;
- your customer portal;
- our emails: the one that says the free month has started, and those 7 and 2
  days before the first charge.

Everything keeps working until the day of the first charge, but you cannot buy
anything while the cancellation is pending. Until that day, **Keep Starter**
undoes it. On that day, with no invoice and no charge:

- the servers you rented, including those bought during the free month, are
  removed after a snapshot. For 7 days you can restore them on a paid plan, as a
  new server. A server with monthly billing is removed too, and its paid month is
  not refunded;
- your managed backups are kept for 30 days, then deleted;
- the extras you added are removed;
- your account moves to Free, even with more servers or instances than Free
  allows;
- any credit balance from servers you deleted earlier is refunded to your card
  within 1–2 business days.

## Refund of the first charge

Within 7 days of the first charge, write to
[support@incubacloud.io](mailto:support@incubacloud.io) and we refund the whole
invoice to your card within 1–2 business days, without asking why. Your free
month then ends at once, as if you had cancelled it: see [Cancel](#cancel).

If you contract as a consumer, you also have 14 days from the day you start the
free month to withdraw, by writing to
[hello@incubacloud.io](mailto:hello@incubacloud.io): the free month costs you
nothing and you pay only for what you bought during it. See the Terms,
Section 5.

## Change server

**Change server**, on the server's page in Hosts (and, during the free month,
in the band of the home page), moves your instances to another server from our
list: any provider, size and region, as when you
[order a VPS](../hosts/hire.md). It works during the free month and after it,
for any server you rent from us.

The assistant asks whether to **Keep this server** or **Move to another
server**, then the new server, then shows **What will happen**: the amount
charged now, and that your instances move one at a time, each usually unavailable for a
few minutes, with the same addresses. Your own domains have to be pointed at the
new server's address afterwards. Tick the box and click
**Pay … and change server**. If anything fails, your instances keep running
where they are.

- **During the free month**, the new server is billed by the hour, paid in
  advance: we charge now from today until the first charge. Starter and your
  backups stay free until then. The free server is removed once your instances
  have moved; its remaining free days are lost and it is not replaced by another
  free one. Change before the day of the first charge and that server's month is
  never charged.
- **After the first charge**, the new server is charged from today until your
  next renewal, by the hour or by the month where the order offers it. The days
  already paid for the server you leave stay as balance for your next invoice;
  if it has monthly billing, the calendar month already begun is paid in full,
  and what you paid beyond it stays as balance.

## Frequently asked questions

??? note "Can I have the free month on an annual plan?"
    No: it is monthly Starter only, and annual billing is not available during
    the free month. After the first charge you can switch to annual billing from
    your panel.

??? note "My card was refused for the free month"
    **This card has already been used for a free month.** Each card gets one. You
    can buy Starter with it, or start again with another card. An account that
    already had its free month is told **This account has already had its free
    month.**

??? note "Can my Odoo send mail from the free server?"
    Outgoing port 25 is closed on the free server, and port 587 is open: point
    the [mail relay](../instances/mail-relay.md) at your provider's SMTP server
    on port 587.

??? note "I cancelled by mistake"
    Click **Keep Starter** in the band of your panel's home page, in your
    customer portal or on the page of the email's link, at any time before the
    day of the first charge.

??? note "Can I close my account during the free month?"
    Yes: nothing is charged for the free month, and your account is closed and
    deleted at once. See [Billing → Cancellation](../billing/index.md#cancellation).

??? note "What does the first charge cost?"
    It depends on what you have that day: Starter, your backup storage and your
    servers. The amount, before VAT, is on the payment step, in your panel, in
    your customer portal and in the emails before the charge. Prices are on
    [the pricing page](https://www.incubacloud.io/pricing).

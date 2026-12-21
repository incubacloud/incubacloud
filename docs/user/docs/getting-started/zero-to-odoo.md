# From zero to Odoo in production

This guide is for you if you want your company's Odoo running on the internet,
under your own name, and you have never set up a server, a domain or a mail
account for an application. It goes in order, from nothing to an Odoo your
team signs in to, and explains each word the first time it comes up.

The other guides in **Get started** go faster and assume you know these
things. If you already have a server and a domain, start with
[Create your first project](first-project.md).

## What you will end with

- **An Odoo in production**: the copy of Odoo your company works in.
- **Its address**: a name under the panel's own domain to begin with, and your
  own, such as `erp.example.com`, when you want it.
- **Backups every night**, encrypted, kept off the server.
- **Mail that leaves Odoo**: invoices, quotations, password resets.

Plan for about an hour, most of it waiting: for the server to be created, for
the first deploy, and for a DNS change to be seen everywhere.

## Words you will meet

| Word | What it is |
|---|---|
| **Server** (or *VPS*, *host*) | A computer in a data centre, rented by the month or by the hour, where Odoo runs. In the panel it is a *host*. |
| **Domain** | Your name on the internet, such as `example.com`. You rent it from a *registrar*, usually for a year at a time. |
| **DNS** | The internet's address book: it turns a name such as `erp.example.com` into the address (*IP*) of a server. You change it where your domain is managed. |
| **DNS record** | One line of that address book. An **A** record sends a name to an IP address; a **TXT** record holds text that mail services read. |
| **Backup destination** | Storage outside the server where the nightly backups go. Without one, a production instance cannot be deployed. |
| **Instance** | One running Odoo. **Production** is the one your company uses; a **staging** is a copy for trying things without risk. |
| **SMTP server** | The service that delivers the mail Odoo sends. Your mail provider has one. |

## 1. Get your panel

!!! info "IncubaCloud SaaS"
    [Create your account](signup.md) on incubacloud.io and pick a paid plan:
    ordering a server and the managed backup storage, used below, need one.
    Your panel opens at `https://<your-subdomain>.incubacloud.io`.

On a panel you install yourself, follow
[INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md)
and open `/cloud`.

## 2. Choose the server

The size of the server depends on how many people will use Odoo at the same
time. Odoo's own [deployment
guide](https://www.odoo.com/documentation/19.0/administration/on_premise/deploy.html#worker-number-calculation)
sizes a server by its *workers*, the processes that answer people's clicks:

- at most two workers for each vCPU, plus one: (vCPU × 2) + 1;
- about 325 MB of memory each, on average: Odoo counts 80% of light requests
  at about 150 MB and 20% of heavy ones at about 1 GB;
- about 6 users at once for each worker, with one worker left for the
  scheduled actions (the crons), as in Odoo's own example.

A server runs as many workers as both its vCPUs and its memory allow, after
2 GB kept for the system, the database and the proxy. For the usual sizes:

| vCPU | RAM | Recommended for up to |
|---|---|---|
| Any | Under 4 GB | Tests only |
| 2 | 4 GB | 24 users at once |
| 2 | 8 GB | 24 users at once |
| 4 | 8 GB | 48 users at once |
| 4 | 16 GB | 48 users at once |
| 8 | 16 GB | 96 users at once |
| 8 | 32 GB | 96 users at once |
| 16 | 32 GB | 192 users at once |
| 16 | 64 GB | 192 users at once |

Users at once are the people working in Odoo at the same moment, not everyone
with an account: a team of 40 where about a dozen work in Odoo at the same
time needs a server for 12. A staging on the same server shares those
workers. It is a starting point: heavy reports, large imports or many websites
ask for more. You can move an instance to a bigger server later, with **Move
to host** on the instance.

!!! info "IncubaCloud SaaS: order it from the panel"
    Go to **Hosts** and press **Order new VPS**. In **How many people will use
    Odoo at once?** type how many of you will work at the same time, then
    choose the **Location**: the size recommended for you is picked, and every
    size says how many users at once it is recommended for and its price. The
    DNS is done for you: the platform creates the server's record under its
    own domain, and you do not need a domain to start. While the panel has no backup destination, the order of
    the managed backup storage opens once the server is ordered: step 3
    explains it. See [Order a VPS](../hosts/hire.md).

With your own server, rent one with Ubuntu 22.04 or newer from any provider,
of the size above, and follow [Connect your own VPS](../hosts/connect.md). It
needs a DNS record before the first deploy: step 6 says how.

## 3. Set up the backups

A production instance is not deployed without a backup destination: the
backups of your company's data have to have somewhere to go before there is
data.

!!! info "IncubaCloud SaaS: managed backup storage"
    When the panel has no backup destination yet, **Order VPS** offers
    **Set up managed backup storage next**, ticked. Once the server is ordered, the
    next window shows the storage tiers with their prices: choose one and
    confirm it, and it becomes the panel's default destination. Nothing more
    to configure. Skipped, you can order it later under **Backup
    destinations**. See [Managed backup storage](../backups/index.md#managed-backup-storage).

Otherwise, create a bucket at an S3-compatible storage provider, or a folder on an SFTP server, and register it
under **Backup destinations → New destination**, as
[Backup destinations](../backups/index.md#backup-destinations) explains, and
choose it in **Settings → General → Default backup destination**.

Either way, each instance encrypts its backups with a **passphrase** of its
own, which the panel generates and never shows: there is nothing to type.
Without it nobody can read them; [Encryption](../backups/index.md#encryption)
says where it is kept and how to read the backups without the panel. Instances
that existed before the update keep their destination's passphrase, so the
copy you saved still reads their backups; the ones created afterwards have a
passphrase of their own.

## 4. Create the project

A project holds your company's Odoo: its production and its stagings. On
**Projects**, press **New Project**, give it a name, and save. You do not need a
Git repository: without one, Odoo comes with the modules you pick from the
catalog. See [Create your first project](first-project.md).

## 5. Deploy Odoo

1. In the project's side menu, press **+** next to **Production**.
2. Give the instance a name, choose the server of step 2 as its host, and pick
   the modules you want to start with (Sales, Invoicing, Inventory…). You can
   add more later.
3. Press **Create Instance**, and then **Deploy**.

The first deploy takes a few minutes; you can follow it in **Recent activity**.
When it ends in green, the instance's address, a name under the server's
domain, opens Odoo's sign-in page. Details in
[Deploy your first instance](first-deploy.md).

Every instance starts with the limits of a small team: Odoo with 2 workers,
2 GB of memory and 2 CPUs, and its database with 1 GB. Two workers serve about
12 users at once. Above that, raise them: on the instance's **Resources** tab (under **More**),
the **Memory limit** and **CPUs** of Odoo and of the database, and on its
**Odoo Config** tab, `workers` (Odoo's rule of thumb: two for each CPU, plus one). They apply on the next
**Deploy** or, on a deployed instance, **Rebuild**. See [Memory and resources](../instances/resources.md).

## 6. Your own domain

You can work with the address the panel gave the instance. To use your own,
such as `erp.example.com`:

1. **Find the server's IP address**: on **Hosts**, open the server; it is its
   **IP address**.
2. **Open your domain's DNS** where it is managed: usually your registrar's
   website, in a section called *DNS*, *DNS zone* or *DNS records*. If your
   domain uses another DNS service, the registrar says which.
3. **Add an A record**:

    | Type | Name | Value |
    |---|---|---|
    | A | `erp` | the server's IP address |

    The **Name** is the part before your domain: `erp` for `erp.example.com`.
    Some providers ask for the whole name instead. Leave the TTL as it is.

4. **Wait until it is seen.** Usually a few minutes, sometimes an hour. A DNS
   lookup website, or `dig +short erp.example.com` in a terminal, shows the
   IP address once it is.
5. **Add the name to the instance**: **Networking → Domains**, **+ Add
   domain**, `erp.example.com`, and press **Rebuild**. The certificate for HTTPS
   is requested by itself, which is why the record must be in place first.

!!! note "Your own server"
    A server you connect yourself needs one more record before its first
    deploy: a **wildcard** record, `*` (or `*.odoo` for names under
    `odoo.example.com`), pointing to its IP address. It is the domain you give
    the host in **Wildcard domain**, and each instance gets a name under it.

More choices, such as certificates you already have, in
[Custom domains and certificates](../instances/index.md#custom-domains-and-certificates).

## 7. Mail that leaves Odoo

Odoo sends invoices, quotations and password resets by mail. In production, it
delivers them through the SMTP server you set on the instance: **Email**,
fields **SMTP host**, **SMTP port**, **SMTP encryption**, **SMTP user** and
**SMTP password**. A staging never sends mail to anybody
([why](../instances/index.md#email-on-staging)).

1. **Get the values from your mail provider.** Its help pages give the SMTP
   server, the port (usually 587, with STARTTLS) and how to sign in. Many
   providers ask for an *app password* or a sending account instead of your
   own password. With Microsoft 365, the mail relay can sign in with OAuth2
   instead of a password: see
   [OAuth2 with Microsoft 365](../instances/mail-relay.md#oauth2-with-microsoft-365).
2. **Fill in the fields** and press **Rebuild**, which applies them to the
   deployed instance.
3. **Add the records your provider gives you** to your domain's DNS, as in
   step 6: usually an **SPF** record (TXT) and a **DKIM** record (TXT or
   CNAME). Without them, much of what Odoo sends ends in spam.
4. **Try it**: in Odoo, send a quotation to an address of yours outside the
   company.

## 8. Before you open it to the team

- [x] The instance shows **Running** and opens at your address with HTTPS.
- [x] The instance's **Backups** tab shows a first backup the morning after
      the deploy; **Create Backup** takes one at once
      ([Set up backups](../backups/index.md)).
- [x] You know how your backups are read without the panel
      ([Encryption](../backups/index.md#encryption)): on a self-hosted panel,
      its own backups and a copy of its encryption key are kept away from it.
- [x] A test mail arrived, and not in spam.
- [x] Your colleagues are invited: Odoo's own users are created in Odoo,
      under *Settings → Users*.

## Coming from another Odoo?

If your company already works in Odoo somewhere else, do steps 1 to 4, and
then follow [Migrations](../migrations/index.md) instead of step 5: the
project and the production instance are made from what you already have.

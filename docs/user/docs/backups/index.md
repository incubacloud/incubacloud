# Backups

Backups go to **your own storage**: an S3 bucket (AWS, MinIO, Backblaze B2,
Wasabi or any S3-compatible service) or an SFTP server. You hold the keys. We
run the schedule and the encryption.

## How it works

1. You register a **backup destination** (your S3 bucket or SFTP server, and its access).
2. You attach the destination to a project (or set it as the global default).
3. The platform runs a nightly backup on every production instance and
   uploads the encrypted bundle to your destination.
4. Manual backups are available any time from the instance detail.

The backup format is the standard Odoo dump (`dump.sql + filestore/`) wrapped
in an encrypted archive.

See the nightly backups, a manual one, and a restore to any minute: [watch it in 105 seconds](https://youtu.be/vwApGdz59aA).

## Backup destinations

A backup destination is a bucket or an SFTP server, and the way in. A production instance cannot be deployed without one.

### S3-compatible storage or SFTP

A destination is **S3 compatible** (AWS S3 or any service that speaks its API)
or **SFTP** ([below](#sftp)). The type is chosen when the destination is
created and does not change. **Azure Blob Storage, a local disk and FTP are not
destinations.**

Each instance's backups are made on its host, by a backup container that runs
[duplicity](https://duplicity.us/). The panel also reads the destination, to list
the backups and measure their size, so the endpoint must be reachable **from
the hosts and from the panel**.

The backup container keeps the name it was given at the instance's first
build: duplicity records it in every backup, and a new domain, server or name
does not change it, so the backups go on in the same chain.

### Create one

1. Create the bucket at your provider: the panel does not create it.
2. Create a key that can **list the bucket, and read, write and delete
   objects** in it: backups write, the panel lists, the retention and the end
   of an instance delete.
3. In the panel, **Backup destinations → New destination**: a **Name** on the
   **General** tab, then the **Storage** tab:

    | Field | What to put |
    |---|---|
    | **Bucket** | The bucket's name, nothing else. |
    | **Path** | A prefix inside it, `backups` by default. Each instance writes under `<path>/<project folder>/<instance>/`. |
    | **Endpoint URL** | Empty for AWS S3; the provider's S3 endpoint otherwise (below). |
    | **Region** | The bucket's region as the provider names it, for instance `eu-west-par`: continuous recovery signs its requests with it. Empty for Cloudflare R2, and for AWS S3 in `us-east-1`. |
    | **Access key ID**, **Secret access key** | The key of step 2. |

4. **Test Connection**. It names what is wrong: the key (*403*), a bucket that
   is not there (*404*), or an endpoint other than the bucket's (*301*).

### Examples

| Provider | Endpoint URL | The key |
|---|---|---|
| **Cloudflare R2** | `https://<account id>.r2.cloudflarestorage.com` | An R2 API token with **Object Read & Write**, limited to the bucket. Its *Access Key ID* and *Secret Access Key* go in the two fields. |
| **Backblaze B2** | `https://s3.<region>.backblazeb2.com`, as the bucket's page shows it (for instance `https://s3.us-west-004.backblazeb2.com`) | An application key with **Read and Write** access, limited to the bucket: *keyID* is the Access key ID, *applicationKey* the secret. |
| **MinIO** | The address of its S3 API, for instance `https://minio.example.com:9000` — not its web console's | A user or access key with the policy below. |

A MinIO policy that gives a key exactly what backups need, on the bucket
`odoo-backups`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": ["arn:aws:s3:::odoo-backups"]
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
      "Resource": ["arn:aws:s3:::odoo-backups/*"]
    }
  ]
}
```

### Use it

Choose the destination on an instance, on its project, or for every production
instance in **Settings → General → Default backup destination**. An instance
uses its own if it has one, else its project's, else the default.

If the instances on a panel belong to different customers, keep each
customer's copies out of the others' reach: every host whose instances back up
to a destination holds its keys, so give each customer a destination of its
own, with keys that reach only its own bucket or folder.

## SFTP

An SFTP destination is a folder on a server you reach over SSH: a storage
service, a NAS or a server you run. The panel logs in with
a key it generates for the destination, or with a password for a server that
accepts no key, and checks the server's own key against the one you confirmed:
a server presenting another key is refused.

### Create one

1. **Backup destinations → New destination**: a **Name** and the type **SFTP** on
   the **General** tab, then the **Storage** tab:

    | Field | What to put |
    |---|---|
    | **Server** | Its host name or IPv4 address. |
    | **Port** | 22 unless your provider says otherwise ([a storage service](#a-storage-service)). |
    | **User** | The SFTP user, for instance `backups`. |
    | **Folder** | Under the user's home, `backups` by default; start with `/` for an absolute path. Each instance writes under `<folder>/<project folder>/<instance>/`. |
    | **Authentication** | **Key (recommended)**, which the panel generates, or **Password** for a server that accepts no key ([below](#a-server-that-accepts-no-key)). |

2. **Create destination**. The **Keys** block now shows the public key, as a
   line for `authorized_keys`. Add it to the user's `~/.ssh/authorized_keys`
   on the server (**Copy** puts it on the clipboard). The line starts with
   `restrict`, which keeps the key to file transfers; leave it out if your
   provider does not accept options.
3. **Read the server key**. Compare the fingerprint shown with the one your
   provider publishes, or with `ssh-keygen -lf` on the server, then **Trust
   this key**. Until a key is trusted no instance can be deployed to back up
   there.
4. **Test connection**: the panel logs in, creates the folder, writes and
   removes a small file, and reports the free space when the server tells it.

The test runs from the panel; the backups run from each server that hosts an
instance. A server that accepts only some addresses must accept both.

#### A server that accepts no key

Choose **Password** under **Authentication** and type the SFTP user's
password; skip step 2. The panel keeps it encrypted and never shows it again,
and the server's key is read and trusted as in step 3. The password has at
least 8 characters and may not hold quotes, `$`, `\` or `#`, nor start or end
with a space. Use a key where
the server accepts one: it cannot be guessed, nor reused from another account.

#### A storage service

Turn on SSH or SFTP access for the service, or for the sub-account you give the
backups. Use the user and the port the provider shows: some use a port other
than 22. Add the public key as the provider's documentation says. If the
service does not accept options in `authorized_keys`, remove `restrict` from
the line.

### Changing it later

- **Another server or port** drops the trusted key: read and trust the new
  one, then rebuild the instances on the destination. The server, port and
  user cannot change while an archived instance keeps its copy there.
- **Key or password**: switching deletes the other one; back to a key, the
  panel generates a new pair to add to the server. Rebuild the instances on
  the destination: until then they log in as before.
- **Regenerate key** replaces the key pair. Add the new public key to the
  server and keep the old line until every instance on the destination has
  been rebuilt: until then they log in with the old key.
- **The server's key changed**: backups fail, and the daily usage measure
  and backup listing raise a critical alert that names the key the server
  presents and the one trusted. **Test** on the destination says the same.
  Nothing is trusted on its own: check the new key with your provider and
  trust it again.
- **The destination trusts the server's RSA key and the backups fail**:
  the backups check the server's Ed25519 or ECDSA key first, and a server
  with a recent OpenSSH presents that one. The alert says the server still
  presents the trusted RSA key: the key did not change, the backups need
  the other one. **Read the server key**, check it with your provider,
  **Trust this key**, then rebuild the instances on the destination.

Retention works as for S3, except that a server has no bucket for a lifecycle
rule: under **Who deletes old backups**, choose **The backup service
(Duplicity)** or **Nobody: keep everything**. The backups are encrypted with
their instance's passphrase before they leave the host, so the SFTP server
only holds encrypted files.

## How long backups are kept

Every backup destination has a **retention period** (under **Advanced** on its
**General** tab) — 3 months unless you change it (`30D`, `3M`, `1Y`…) — and a
**Who deletes old backups** setting, which says who removes the backups older
than that:

- **The backup service (Duplicity)** (the default) — the instance's backup
  service deletes them.
- **A lifecycle rule on the bucket** — a lifecycle rule you set up on the
  bucket, outside IncubaCloud, deletes them.
- **Nobody: keep everything** — nothing is deleted, and the archive keeps
  growing.

A manual backup of a production instance runs the same job as the nightly one,
into the same destination, and expires under the same rules.

!!! info "IncubaCloud SaaS: the backup days in your plan"
    The backup days in your [plan](../billing/index.md#plans) — 7 on Starter,
    30 on Pro and Agency, none on Free — are for the backups
    we take of your **control plane**, the panel at
    `<subdomain>.incubacloud.io`. They do not change how long your instances'
    backups are kept: that is always the retention of their destination.

## What happens to backups when an instance ends

Backups belong to the instance that made them, and they never outlive it.

| You choose | The instance | Its backups |
| --- | --- | --- |
| **Delete completely** | removed from the host and from the panel | **all destroyed**, before the containers come down |
| **Archive** | removed from the host, kept in the panel | **exactly one copy kept**, taken at that moment |

There is no third option, and no "delete the instance but leave the backups":
a chain nobody owns is one nobody can find, restore or prune, while it keeps
consuming your storage.

Archiving takes a **fresh full backup first** and prunes everything older, so
the copy is from the moment you archived rather than from the last nightly run.
That copy still counts against your destination's storage — you can see its size in the
project's Archived tab — and it stays until you revive the instance or delete it.

!!! warning "Deleting cannot be undone"
    Both deleting an instance and deleting an archived one destroy its backups
    in your destination. Download a backup first if you might need the data.

## Managed backup storage

!!! info "IncubaCloud SaaS — paid add-on"

If you'd rather not bring your own bucket, the platform can provision one for
you: a dedicated bucket with its own scoped credentials, handed to you as a
ready-to-use backup destination. Three tiers:

| Tier | Included storage | Monthly | Overage |
| --- | --- | --- | --- |
| Starter | 20 GB | 2.99 € | 0.05 €/GB |
| Standard | 100 GB | 8.99 € | 0.04 €/GB |
| Pro | 500 GB | 29.99 € | 0.03 €/GB |

The bucket lives on **Cloudflare R2 in the European Union**, and the backups in
it are encrypted with their instance's passphrase before they leave the host — see
[Service limits](../reference/limits.md#where-managed-backups-are-stored).

Usage is measured periodically; storage beyond the included amount is billed as
overage on your subscription invoice. Ordering a tier, or moving to a bigger
one, charges your saved card right away for the days left in your current
billing period, and it renews with your plan; an amount under 0.50 € is not
charged at once, but added to your next renewal invoice. Cancelling the add-on
or moving to a smaller tier takes effect at your next renewal; until then the
storage keeps working as it is, and nothing is refunded. After a cancellation, backups
are kept for a 30-day retention window before the bucket is purged. A smaller
tier applies at the renewal only if your usage fits in it by then; otherwise
you stay on your current tier and we tell you.

## Encryption

Every backup is encrypted before it leaves the host, with a **passphrase of its
instance's own**: two instances that back up to the same destination cannot
read each other's backups. The panel generates it when it creates the
instance, and nobody types it or reads it in the panel. We don't store it in
clear and we can't recover it.

- **Where it is kept.** In two places: the panel's database, encrypted with the
  panel's encryption key, and the instance's server, as the `PASSPHRASE` line of
  `.docker/backup.env` in the instance's folder.
- **Reading the backups without the panel.** You need one of the two: a copy
  of the panel's database together with its encryption key
  (`INCUBACLOUD_SECRET_KEY` on a self-hosted panel), or the instance's
  `.docker/backup.env` from its server. Without either, nobody can read the
  backups: not you, not the panel, not your storage provider. On a self-hosted
  panel, keep the panel's own backups and a copy of its key away from the
  panel's server: the day you need the backups most, the panel or the host may
  be gone.
- **An imported instance** keeps the passphrase its server already used, so
  the backups it made before go on in the same chain.
- **Instances that existed before the update** keep the passphrase of their
  destination, so their backups go on in the same chain and the one you had
  saved still reads them. Only the instances created afterwards have a
  passphrase of their own, generated by the panel and read as this section
  explains.

!!! info "IncubaCloud SaaS"
    Each instance's backups are encrypted with a passphrase of its own, which
    the panel generates. To get a backup you can open anywhere, use
    **Download** on the instance: the panel decrypts it for you. The
    passphrase is also in `.docker/backup.env` on the instance's server.

## What lives where

- **Backup destination** — your bucket or SFTP server, encrypted bundles. We never see the raw data.
- **IncubaCloud database** — destination metadata (endpoint or server, bucket, path)
  and each instance's passphrase. Credentials and passphrases are encrypted at
  rest with the panel's key
  (`INCUBACLOUD_SECRET_KEY` on a self-hosted panel).

## Common tasks

- [Set up a backup destination](#backup-destinations)
- [Restore a backup](restore.md)
- [Restore to any minute](any-minute.md) with continuous recovery
- Receive an email when a backup completes (destination detail → Notifications)
- Override the project-level destination on a single instance
  (Instance detail → Backups → Destination)

# Service limits

!!! info "IncubaCloud SaaS"
    This page describes the hosted service at incubacloud.io. A panel you
    install yourself sits behind whatever you put in front of it, so none of
    these numbers apply to it.

Your panel on the hosted service is served through a CDN. That buys it TLS,
caching and protection against floods, and it comes with the two limits below.
Your instances do not go through it: their traffic goes straight to their
server, so these limits do not apply to your Odoo.

## One request may carry at most 100 MB

A single HTTP request to the panel cannot carry more than **100 MB** of body. Past
that the CDN answers `413 Request Entity Too Large` and the panel never sees the
upload.

The large file you may send to the panel is a database dump. To
[restore it](../backups/restore.md), the browser route sends the file in pieces,
so the 100 MB ceiling does not apply. For very large dumps, the SSH or link
routes bypass the CDN entirely.

## One request may take at most 100 seconds

The CDN waits **100 seconds** for your panel to start answering. If a request
takes longer to produce its first byte, the CDN gives up and returns
`524 A timeout occurred`.

This is a limit on a *single request*, not on the work itself. Deploys, rebuilds,
backups and restores run as jobs, with no request waiting for them, so they can
take longer. If a page of the panel gives you a 524,
[tell us](https://www.incubacloud.io/contactus).

!!! note "A 524 does not mean the work was lost"
    The request was abandoned, not the job. Reload the page before repeating the
    operation: quite often it completed.

## Where managed backup storage keeps the backups { #where-managed-backups-are-stored }

If you use **managed backup storage** (the paid add-on that provisions a bucket
for you instead of you bringing your own), the bucket lives on **Cloudflare R2
in the European Union** — the endpoint is `eu.r2.cloudflarestorage.com`, and the
data does not leave that jurisdiction.

Backups are encrypted with a passphrase of each instance's own before they
leave the host, so the storage provider holds ciphertext only. See [Backups](../backups/index.md).

If you bring your own destination, backups live wherever it lives and this
does not apply.

## Third parties in the path

Traffic to your panel on the hosted service is proxied by **Cloudflare**, which
therefore processes connection metadata (source address, hostname, request
headers) on our behalf. Traffic to your instances is not. Cloudflare also stores the buckets of managed backup
storage, as described above.

For the contractual side — the full list of the providers we rely on, and the
data-protection terms that govern them — see the
[privacy policy](https://www.incubacloud.io/privacy) and the
[terms of service](https://www.incubacloud.io/terms).

## See also

- [Restore a backup](../backups/restore.md) — the routes that are not limited by
  request size.
- [Backups](../backups/index.md) — retention, encryption and storage.
- [Instances](../instances/index.md) — lifecycle, and what sleeps on the Free plan.

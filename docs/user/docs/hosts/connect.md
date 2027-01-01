# Connect your own VPS

Bring any VPS — Hetzner, OVH, on-premises — over SSH. We deploy the proxy
and request HTTPS automatically.

## Prerequisites

- A VPS with **Ubuntu 22.04** or newer (Debian 12 also works).
- SSH access for a user with passwordless `sudo` that can use Docker: `root`,
  or a user prepared as in [The user the panel connects as](#the-user-the-panel-connects-as).
- Ports **80 and 443 free**: Full Setup puts the proxy there
  ([what it changes](#what-full-setup-changes-on-the-host)).
- `cron`, which runs the metrics collectors. Debian 13 no longer installs
  it: Full Setup puts it in, and so does the metrics agents' install, when
  it can; when it cannot, that install fails saying so. Install it
  yourself with `sudo apt install cron` if `sudo` or `apt` are not
  available to the panel.
- Outbound HTTPS from the VPS to Docker Hub, `ghcr.io`, GitHub and PyPI, and
  during Full Setup to Docker's and the distribution's package servers:
  [the full list](internal-network.md#what-needs-the-internet).

!!! info "A server only your network reaches"
    For a host and a panel without public access — an office VM — see also
    [Panel on an internal network](internal-network.md): names, certificates,
    and what needs the internet.

## The user the panel connects as

The panel needs a user that can:

- **run `sudo` without a password** — Full Setup installs packages and writes
  under `/etc`, and hardening checks `sudo -n` before it starts;
- **use Docker without `sudo`** — deploys run `docker compose` directly, so the
  user must be in the `docker` group.

`root` meets both. For a dedicated user, run this on the VPS, with the public
key the panel shows (step 3 below) in place of `ssh-ed25519 AAAA...`:

```bash
sudo useradd --create-home --shell /bin/bash incubacloud
echo 'incubacloud ALL=(ALL) NOPASSWD:ALL' | sudo tee /etc/sudoers.d/incubacloud >/dev/null
sudo chmod 440 /etc/sudoers.d/incubacloud
sudo visudo -cf /etc/sudoers.d/incubacloud

# Created before Docker is: a Docker that Full Setup installs later
# already counts this user in.
sudo groupadd -f docker
sudo usermod -aG docker incubacloud

sudo install -d -m 700 -o incubacloud -g incubacloud /home/incubacloud/.ssh
echo 'ssh-ed25519 AAAA... incubacloud' | sudo tee -a /home/incubacloud/.ssh/authorized_keys >/dev/null
sudo chown incubacloud:incubacloud /home/incubacloud/.ssh/authorized_keys
sudo chmod 600 /home/incubacloud/.ssh/authorized_keys
```

Full Setup also adds the user to the `docker` group, but a group counts from
the user's next login: add it beforehand, as above.

## Walkthrough

### 1. Open the hosts page

Go to `/cloud/hosts`. Click **Add Host**.

### 2. Fill in connection details

- **Name** — whatever helps you remember it (e.g. `customer-foo-prod`).
- **IP address** — the public IP works fine.
- **Port** — the SSH port, usually `22`.
- **User** — `root` is fine; a user with passwordless `sudo` is also fine.
- **Login type** — **SSH Key** (recommended) or **Password**. Hardening
  needs a key, since it turns password logins off: the panel refuses to harden
  a host it signs in to with a password. It adds root's authorized keys to the operator user's, keeping
  the keys that user already has, and leaves out a key of root's with a forced
  command (`command=`), such as the «Please login as the user …» line some
  cloud images put on root.
- **Wildcard domain** — the domain your instances get their names under
  (`example.com` or `*.example.com`): each instance answers at a name such as
  `myproject-prod.example.com`. Point a wildcard DNS record (`*.example.com`)
  at the host's IP before you deploy.

### 3. SSH key (recommended path)

On the **Connection** tab, **Generate a key for me** is selected: the panel
creates a key pair for this host and shows its **public key**, with a button to
copy it. The private half stays in the panel, stored encrypted.

Put the public key on the VPS, as the user you entered:

- if you have not created the server yet, paste it in your provider's SSH key
  field when you create it, then come back and fill in its IP address;
- if the server already exists, run the command the panel shows under the key,
  which appends it to that user's `~/.ssh/authorized_keys`:

```bash
mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo 'ssh-ed25519 AAAA... incubacloud' >> ~/.ssh/authorized_keys
```

Keep this page open until you create the host: the key is saved with it. Once
you have copied the key, the panel asks before you leave the page.

To use a key of your own instead, choose **Upload my own private key** and
upload the private half in **SSH private key**. It must have no passphrase (the
panel has no field for one).

The host's **Connection** tab keeps showing the public key, so you can copy it
again later.

Create the host, then click **Trust SSH Key** in its action bar
(**Prepare server** starts with the same step). The dialog shows the
fingerprint of the key the server presents: check it against the one your
provider shows, or the one `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`
prints on the server, and confirm. The panel keeps that key, and no other, to
check it on every connection.

If the server later presents another key — restored from an image,
reinstalled or replaced — the panel refuses to connect, revokes the trusted
key and raises a critical alert; jobs on the host stop. Click **Trust SSH
Key** again once you know why the key changed: the dialog shows the new key's
fingerprint next to the one trusted before, and trusts the new one only when
you confirm it after comparing it with the server's own.

### 4. Run `Check`

This probes the host: kernel, distro, free disk, RAM, Docker presence. It
changes nothing on the server. Anything missing shows up so you can decide
whether to install it manually or let **Prepare server** install it.

The Check ends with a verdict on the host's status:

| Status | When | What it means |
|---|---|---|
| `Compatible` | Linux, 10 GB free or more, every tool in place. | Ready for instances. The automatic placement chooses it only with 14 GB free or more: the first instance built on a server takes up to 8.5 GB, and 5 GB stay for the others. |
| `Degraded` | Under 10 GB free, or a tool missing. An alert says which, and so does a band under the host page's header, one line per cause; on the hosts list, the pill says it on hover (on a phone, under the pill). | The instances already there keep running. With little disk, the automatic placement puts no new one on it and a build may run out of space: free space, with **Docker Prune** beside the line. For a missing tool, run **Prepare server**, also beside its line. |
| `Unsupported` | Not Linux, or the Check could not reach or read the host. | Nothing is deployed there. |

The job fails only when the Check could not measure the host. Once 11 GB are
free, the low-disk alert closes by itself within minutes; a Check closes it
from 10 GB. **Full Setup** on a disk under 10 GB fails and leaves the host
`Degraded` with the same alert.

### 5. Run `Prepare server`

**Prepare server**, the main button of the host's action bar, opens a dialog
that says what it will do, in this order:

1. **Hardening** — the security recipe described in
   [Hardening](#hardening).
2. **Full Setup** — checks the system and the free disk, installs git, Docker,
   Docker Compose, copier, invoke and pre-commit, deploys the Traefik proxy,
   wires up certificate renewal and writes the whitelist (see
   [What Full Setup changes on the host](#what-full-setup-changes-on-the-host)).

**Harden the server (recommended)** is ticked by default, and both steps run
one after the other. Untick it to run Full Setup alone. When the server cannot
take the hardening (a system other than Ubuntu 22.04+ or Debian 12+, a user
without root or passwordless `sudo`, or a host the panel signs in to with a
password), the dialog says why and the box stays
off: Full Setup runs alone. Watch the log to follow each step.

Full Setup stops before it changes anything when the system is not one it
supports or the free disk is not enough, and the job says which.

Full Setup runs only where the server needs it: not set up yet, not
`Compatible`, with saved changes it has not applied yet, or hardened for the
first time (the hardening moves the panel's login to the operator user, whose
home lacks the tools). Full Setup restarts the proxy: every instance on the
server is usually unavailable for a few seconds; the dialog warns when
instances are running.
On a server already prepared and hardened before, **Prepare server** re-applies
the hardening alone, which changes only what differs, and the dialog says so;
with the box unticked there is nothing to run. So it is also the way to repair
a `Degraded` host or to apply saved changes. When it ends in green, the host is
ready to receive instances.

## What Full Setup changes on the host

Every step checks before it changes anything, so running Full Setup again is a
repair, not a reinstall.

| Where | What |
|---|---|
| Packages | Installs git, Docker CE (through `get.docker.com`), the Compose plugin, `python3-pip`, `python3-venv`, pipx, zip, logrotate, cron and `postgresql-client`, when missing. |
| The user | pipx installs copier (pinned), invoke and pre-commit in `~/.local/bin`, added to `PATH` in `~/.bashrc`; `git config --global init.defaultBranch master` if unset; the user joins the `docker` group. |
| `/etc/docker/daemon.json` | Only while no container exists: Docker's bridge at 172.17.0.1/16 and an address pool of 10.200.0.0/14 in /24 networks, so the host can hold many instances (each takes a network). Docker restarts. With containers running, it is left alone. |
| `~/traefik/` | The proxy: Traefik and a read-only proxy of the Docker socket, Compose project `inverseproxy`, publishing **ports 80 and 443** (and 8082 on the loopback, for metrics). Its settings are the host's **Traefik** tab. |
| `/var/log/traefik/` | The proxy's access log, rotated daily and kept 30 days. |
| `~/globalwhitelist/` | The proxies of the host's **Whitelist** tab (Compose project `globalwhitelist`): the names stagings may reach. |

Each instance you deploy later lives in `~/<project folder>/<instance name>/`
of the same user.

!!! warning "A web server already on 80 or 443"
    The proxy must own ports 80 and 443, and the panel has no setting to move
    it. With nginx, Apache or anything else bound there, *Start Traefik* fails.
    See what holds them with
    `sudo ss -tlpn | grep -E ':(80|443)\s'`, and move that service to other
    ports or to another machine first.

!!! warning "Addresses your network already uses"
    Docker's networks on the host come from 172.17.0.0/16 and 10.200.0.0/14,
    and the host routes those ranges to its containers. If machines of your
    network have addresses there, the host cannot reach them. Check before you
    run Full Setup: the panel has no setting for these ranges.

## Hardening

The first time you trust a new host's SSH key, the panel offers to prepare
it. You can also do it at any time with **Prepare server** in the host's action
bar, which hardens the server while **Harden the server (recommended)** is
ticked; a host that has not been hardened shows **Not hardened** next to its
name.

Hardening applies a security recipe on the host:

- a non-root operator user when you connect as `root`, and SSH on a rotated
  port, key-only, with root login disabled at the end;
- an nftables firewall that accepts only SSH, HTTP and HTTPS, with a cap of
  new connections per visitor's address (50 a second by default, set in the
  host's **General → Network edge → HTTP connection-rate cap**);
- fail2ban: an address that fails SSH three times, or the Odoo login form ten
  times in ten minutes, is banned for an hour (the login ban is off on a host
  behind a CDN);
- kernel `sysctl` hardening, automatic security updates (when one needs a
  restart, the panel restarts the server inside its restart window, from 04:00
  UTC by default, once nothing of the panel runs there), a hardened Docker
  daemon (its settings go into the host's `/etc/docker/daemon.json` and the
  others there are kept; a file that cannot be read stops the hardening before
  it changes anything), journald limits and auditd rules, with the audit log kept for weeks.

Every instance also gets a stricter limit on its login endpoints (20 attempts
a minute per address) on top of the general one, from its next deploy or
rebuild. The proxy's access log is kept 30 days on the host.

Before you apply it:

- It needs Ubuntu 22.04+ or Debian 12+, and `root` or a user with passwordless
  `sudo`.
- It needs the panel to sign in with an SSH key. If the host's login type is
  **Password**, add a key to the server, choose **SSH Key** with its private
  key in the host's **Connection** tab, and harden it then.
- **Services installed directly on the server, outside Docker, stop being
  reachable from outside**: the firewall only lets SSH, HTTP and HTTPS in.
- The first run restarts Docker: the instances already running there are
  usually unavailable for a few seconds.
- Hardening runs before Full Setup, so Full Setup installs its tools in the
  new user's home instead of root's. A host set up first and hardened later
  misses them: run **Prepare server** again.
- **Who can open SSH afterwards**: the dialog says it. A panel that knows its
  own address allows only itself and the host's allowed SSH IPs; tick
  **Also allow my IP** to add yours. A panel that does not know its address
  leaves SSH open to any address, key-only.
- **If the panel's address changes**, a host with a list of allowed SSH
  addresses refuses it: the list admits the panel by the address the
  hardening came from. On Odoo.sh this happens when Odoo.sh moves your
  project's production; Odoo.sh tells the panel, and a critical alert names
  the hosts that may refuse it. The panel changes no host by itself: see
  [The panel's address changed](#the-panels-address-changed).

Afterwards the panel reaches the host as the operator user on the new port.
Re-running it is safe: every step checks the host before it changes anything.

## Deleting the host from the panel

Deleting a host with no instances left stops the panel's agents and proxy on
it, and then takes the panel's own access off the server. It does so on any
server the panel has logged in to and can still log in to, also one whose Full
Setup never finished, as after a hardening whose Full Setup failed:

- the panel's key leaves the `authorized_keys` of every user on the server
  (`root`, the user the panel connects as, the operator user); your keys
  stay;
- the operator user that hardening created goes, its home kept, when no other
  key logs in with it. If you added your own key to `root` before hardening,
  hardening copied it to that user and turned root's SSH login off: the user
  then stays, with its `sudo`, as your way in. A user you made yourself for
  the panel, as [above](#the-user-the-panel-connects-as), stays too;
- the `sudo` grant hardening wrote (`/etc/sudoers.d/incubacloud-system`) goes
  when the user it names still runs `sudo` without a password by a rule of
  its own, or no longer exists.

Root's account, your other users and keys, and the SSH, firewall and update
settings that hardening applied stay as they are. The job's log lists what was
removed and what was kept. A host whose Full Setup never finished leaves the
panel even when the server cannot be reached; the job's log then says what to
remove by hand.

## Security logs

With observability on, each server sends its security logs to the metrics
central: SSH sign-ins and failed attempts (address, user, key), `sudo`
commands, fail2ban's blocks, changes to `passwd`, `shadow`, `sudoers`
and the SSH configuration, and the failed sign-ins to its instances'
Odoo login form (address, instance and time only). The central keeps them 90 days; the server can
add to them but cannot delete them. **Send security logs**, on the
server's **Connection** tab, stops them for that server; what was sent
expires on its own. With observability off, the agents already on a server
keep running, and a change of the switch applies once it is on again. SSH and `sudo` come from the journal, so a server
that keeps its journal in memory only (no `/var/log/journal`) sends
fail2ban's and auditd's lines alone, and the agents' install says so.
What is sent, who sees it and the alerts it raises:
[Security logs](security.md).

## DNS for HTTPS

For Let's Encrypt to issue a cert when you deploy a domain on this host,
the domain must already point (A or AAAA) to the VPS IP **at the moment of
deployment**. Set DNS first, then deploy. A host the internet cannot reach never
gets one this way: see [Panel on an internal network](internal-network.md#certificates).

## Troubleshooting

??? note "Connection refused"
    - Check the VPS firewall (`ufw` is most common): `sudo ufw status`.
    - Check the SSH service: `sudo systemctl status ssh`.
    - Confirm the public key is in **that user's** `authorized_keys`, not just
      `root`'s. Mismatched users is the most frequent cause.

??? note "Docker install failed"
    Most often a kernel too old for the modern Docker engine. Upgrade Ubuntu
    to 22.04+ or Debian to 12+. We don't support older kernels.

??? note "Full Setup gets stuck on Traefik"
    Check that ports 80 and 443 are free on the host (no nginx, apache, or
    other webserver running): `sudo ss -tulpn | grep -E ':80|:443'`.
    If something is bound, stop it first.

??? note "Full Setup fails on Docker with *permission denied* on its socket"
    The user is not in the `docker` group for this connection yet: add it as
    in [The user the panel connects as](#the-user-the-panel-connects-as), and
    run Full Setup again.

??? note "Hardening refuses to start: sudo asks for a password"
    The user needs `NOPASSWD` in its sudoers line.

### The panel's address changed

The alert *This panel's outgoing address changed* names the hosts whose
list of allowed SSH addresses does not include the panel's new address.
First check the new address against Odoo.sh's email or your project's
page on Odoo.sh: the notice proves nothing by itself, and when the alert
gives no address, find it there. Then, for each host:

1. Open a shell on the host from your provider's console and let the new
   address in: `sudo nft add element inet filter ic_ssh_allow '{ <new address> }'`
   (`ic_ssh_allow6` for an IPv6 address).
2. In the panel, click **Prepare server** on the host, with **Harden the
   server** ticked. The run comes from the new address and keeps it for the
   next reboots.

The alert lets go of a host once it is hardened again, and closes when
none is left. Editing the host's allowed SSH IPs alone does not: the host
gets the list only with the next hardening (**Prepare server**). On Odoo.sh, to avoid it, do
not make Odoo.sh's address a host's only way in: leave the list empty (SSH
open to any address, key only) or add an address of yours that does not
change.

## See also

- [Hire a Hetzner or OVHcloud VPS](hire.md) if you don't want to bring your own.
- [Security logs](security.md) of your servers.
- [Hosts overview](index.md).

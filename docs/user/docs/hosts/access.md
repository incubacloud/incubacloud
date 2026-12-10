# Access

The server is yours, and the panel is your tool on it. The server's
**Access** tab says how the panel signs in there, who signed in lately, and
what deleting the server from the panel takes off it. Whoever manages
servers on your panel (the Administrator role) sees it.

## How the panel signs in

- **Account**: the user the panel connects as: the account you gave it, or,
  when you gave it `root` and then hardened the server, the operator account
  the hardening made instead, which runs `sudo` without a password.
- **Address**: where it connects, with the SSH port. The hardening moves the
  port, and the panel follows it.
- **Panel's key**: the fingerprint of the key the panel signs in with, the
  same one `ssh-keygen -lf` prints for its line in the account's
  `authorized_keys`. The panel keeps its private half encrypted and never
  hands it out. A server you connected with a password shows none.
- **Server's host key**: the fingerprint of the key the server presents. The
  panel checks it on every connection and refuses a server that presents
  another.

The panel signs in only to run its jobs, the ones you start and the
scheduled ones (backups, health checks, security updates), and the consoles
you open from the panel. Root access stays yours: you can sign in with your
own keys at any time, and what you change outside the panel is yours too.

## Rotating the panel's key

**Rotate SSH Key**, among the server's actions, replaces the key the panel
signs in with by a new one, on the server and in the panel. It is offered on
a server the panel signs in to with a key it can read, whose host key it
trusts; not on one you connected with a password, nor on one whose key
another server of the panel uses to sign in to the same machine: the
rotation would take that server's access away too. Give each its own key
first. The job needs `root` on the server, the panel's own account or its
`sudo` without a password, and `systemd`: a server without them is refused
before anything changes, as it could not put the old key back by itself
(step 5).

The job:

1. makes a new key, which the panel keeps encrypted;
2. adds it beside the current one in every account whose `authorized_keys`
   lists the current one, with the same options (`from=`, `command=`,
   `restrict`). The file of an account is changed as that account, never
   by `root`, and only where `sshd` would read it;
3. signs in with the new key alone, and runs `sudo` with it where the
   current one could. If the server refuses it, the new key is removed
   and the panel keeps the current one;
4. switches the panel to the new key;
5. removes the old key from the accounts that have the new one beside it,
   once no job of the panel that started with it still runs (for 6 hours at
   most, and the server's other jobs wait behind the rotation meanwhile).
   It first copies the lines it removes to `/var/lib/incubacloud/panel-key`,
   readable by `root` alone, and sets a `systemd` timer that puts them back
   by itself ten minutes later. It then checks that the new key still signs
   in, on a connection of its own, and only then stops the timer: if the
   panel loses its connection in between, the server puts the old key back
   and the next run removes it again. If the new key does not sign in, the
   lines removed are put back at once. Last, it checks that the server
   refuses the old key for the account the panel signs in as; the panel
   keeps the old key, encrypted, until then. If another server of the
   panel signs in to the same machine with the old key by then, nothing is
   removed, and a warning alert names that server.

A rotation stopped half way is finished by the next one. While it is half
done, the server's key, login type, address and host key cannot be changed
in the panel until its job ends, nor its user and port while the job runs;
once the job has ended, a new key, login type, address or host key set by
hand gives the rotation up, and a warning alert for each key it may have
left on the server, and that the panel no longer holds, names it by its
fingerprint. The Administrators are emailed when the key changes,
and **Key last changed** on this tab says when.

The old key leaves every account that lists it: if you, or a tool of yours,
sign in with the panel's key, that access goes with it, and on a hardened
server there is no password or `root` login to fall back on. When the old
key could not be removed everywhere (a file that is a link, has other
names, or is in a directory another account can write to; a key the server
lets in from somewhere else; an account where the new key could not be
added), the job ends with a warning alert, for that key, saying what is
left to remove by hand. The check that the server refuses the old key
covers the account the panel signs in as: another account, or an
`AuthorizedKeysCommand`, may still let it in.

What to keep in mind:

- Between the switch to the new key and the removal of the old one, the
  server still accepts the old key, and a sign-in with it from the panel's
  addresses counts as the panel's. The panel keeps it, encrypted, only
  until it checked the server refuses it.
- A tool that rewrites `authorized_keys` (a configuration manager, a cloud
  agent) may put the old key back, or take the new one away.
- A copy of the panel restored from before the rotation holds the old key,
  which the server no longer accepts.

## Last sign-ins

The last ten sign-ins over SSH of the past seven days, newest first, each
with the user, the address it came from and whose it looks:

| Whose | Meaning |
| --- | --- |
| the panel | The panel's key, from the address the panel connects from |
| the panel's key from another address | The panel's key, from an address the panel does not connect from |
| another key | A key that is not the panel's |
| a password | A sign-in with a password |
| another user | On a server the panel signs in to with a password, another account than the panel's |

Any row but the first kind is highlighted: it was not the panel. It can be
you, or someone you gave access to. The list comes from the server's
[security logs](security.md); with them off, or on a panel that does not
receive them, the tab says so. **Security view** opens the full view in the
**Metrics** tab, with `sudo`, the changes to the files that decide who may
get in, and fail2ban's bans.

## When you delete the server from the panel

Before the panel forgets the server, its deletion job takes off it:

- the metrics and security log agents, and their schedules;
- the proxy (Traefik) and its directory, and the guard on the proxy network;
- the panel's key, from every account whose `authorized_keys` lists it;
- what a rotation of that key left half way, its `systemd` timer and its
  copies in `/var/lib/incubacloud/panel-key`; a rotation of another key, of
  another server of the panel on the same machine, keeps its own;
- the operator account and its `sudo` rule, when the panel's hardening made
  them and no other key signs in with that account. With another key in it,
  the account stays: the hardening copied root's keys there when it turned
  off root's own SSH login, so it is how those keys reach root.

Your accounts, root's keys, the SSH configuration and the firewall rules the
hardening wrote stay as they are. The job's log says what it removed and
what it left.

If the panel cannot reach the server at that moment, the job fails and says
so. A server where the panel deployed its proxy then stays in the panel, so
that you can try again once it answers; one where it never did is removed
from the panel all the same.

# Connect an agent

Open the user menu (your name, top right) and choose **Connect an agent**.
The page shows this panel's **MCP address**, with a button to copy it, and
the steps for each client, with the address already in every command.

The MCP address is `https://<your panel>/cloud/mcp`. Panels also answer at
`/mcp`, the address used before, so agents connected to it keep working; it
moved because another MCP module in the same Odoo can claim `/mcp`. New
connections should use `/cloud/mcp`.

How your agent signs in depends on the panel:

- **With OAuth** (IncubaCloud SaaS, or a self-hosted panel with an OAuth
  provider for agents): the first time, the agent opens a page where you
  sign in and allow it, as you do in the browser.
- **With an API key** (a self-hosted panel without one): you create a key
  and the agent sends it with every call. See
  [Self-hosted panel without OAuth](#self-hosted-panel-without-oauth).

!!! info "IncubaCloud SaaS"
    Your agent signs in with your IncubaCloud account. Your user must exist
    on the panel: if you were invited and never opened the panel, open it
    once first.

## Claude Code

Run, with your panel's address:

```bash
claude mcp add --transport http --scope user incubacloud 'https://<your panel>/cloud/mcp'
```

Then run `/mcp` in Claude Code and choose *incubacloud* to sign in.

## Claude and Claude Desktop

1. In Claude, open **Customize**, then **Connectors**, and choose **+ Add**,
   then **Add custom connector**.
2. Name it, for example *IncubaCloud*, paste the panel's MCP address and
   choose **Continue**.
3. Keep the sign-in settings Claude detects, choose **Continue**, then
   **Add**, and sign in.

To use it in a conversation, choose **+** at the bottom left of the chat,
then **Connectors**, and switch it on.

On a Team or Enterprise plan, an Owner or Primary Owner adds the connector
once, in **Organization settings**, **Connectors** (**Add**, **Custom**,
**Web**); then each member finds it in **Customize**, **Connectors**, and
chooses **Connect**.

!!! note "The panel must be reachable from the internet"
    Claude connects from Anthropic's servers, not from your computer. A
    self-hosted panel on a private network, behind a VPN or a firewall
    that blocks them cannot be added this way.

## Cursor

Choose **Add to Cursor** on the panel's page, or add this to
`~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "incubacloud": {
      "url": "https://<your panel>/cloud/mcp"
    }
  }
}
```

## VS Code

Run:

```bash
code --add-mcp '{"name":"incubacloud","type":"http","url":"https://<your panel>/cloud/mcp"}'
```

## Codex

Add this to `~/.codex/config.toml`:

```toml
[mcp_servers.incubacloud]
url = "https://<your panel>/cloud/mcp"
```

Then run this to sign in:

```bash
codex mcp login incubacloud
```

## Other clients

Add a remote MCP server of type HTTP (streamable HTTP) with the panel's MCP
address. The client must support OAuth, or, on a self-hosted panel without
OAuth, send an API key in a header.

## Self-hosted panel without OAuth

Without an OAuth provider for agents, the page says *This panel accepts API
keys only*, and every command it shows carries the key.

1. Open your preferences (the page links them), tab **Security**, **API
   Keys**, and choose **Add API Key**.
2. Odoo asks you to confirm who you are first: your password, or, with
   two-factor authentication, the code of your authenticator app (or a
   passkey, where your account has one).
3. Give the key a **Description** — the client's name, for instance — and a
   **Duration** (the longest Odoo offers depends on your user's groups), then
   **Generate key**. Copy it: it is shown once. Treat it
   like a password; the agent acts with it as you, with your role, until you
   [revoke it](revoke.md).
4. Use the commands the page shows. Where one says `<API_KEY>`, put your
   key; where it names the environment variable `INCUBACLOUD_API_KEY`, set
   that variable to your key before you start the client.

Every command the agent then wants to run on a server or on a production
instance, and every deletion or restore, waits for your approval, with the
exact command shown: see [Approvals](confirmations.md).

| Client | How it sends the key |
|---|---|
| Claude Code | `claude mcp add --transport http --scope user incubacloud 'https://<your panel>/cloud/mcp' --header "Authorization: Bearer <API_KEY>"` |
| Claude and Claude Desktop | When adding the connector, in the sign-in settings choose **No sign in** and, under **Request headers**, add `Authorization` with the value `Bearer <API_KEY>`; then choose **Continue** and **Add**. **Request headers** is in beta in Claude and not every account has it: if you do not see it, use Claude Code or another client. On an individual plan only: a connector an Owner or Primary Owner adds in Organization settings is shared by every member, and so would your key be. |
| Cursor | `~/.cursor/mcp.json` with `"headers": {"Authorization": "Bearer ${env:INCUBACLOUD_API_KEY}"}`: Cursor reads the key from the environment. There is no one-click link: it would carry the key. |
| VS Code | `code --add-mcp` with `"headers": {"Authorization": "Bearer <API_KEY>"}` |
| Codex | `bearer_token_env_var = "INCUBACLOUD_API_KEY"` in `config.toml`: Codex reads the key from the environment. |
| Other clients | The header `Authorization: Bearer <API_KEY>`. |

!!! info "IncubaCloud SaaS"
    The panels of IncubaCloud SaaS accept OAuth only: an API key is
    refused, whoever created it.

A server with several databases must select the panel's database by name,
with `db_name` or `dbfilter = ^<name>$`; without it, the MCP address answers 404. A
filter by host name (`%h`, `%d`) also stops the panel's jobs:
[INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md#the-odoo-settings-that-matter).

The address the page puts in every command is **Settings → Agents (MCP) → MCP
address**; left empty, it is the panel's own address (`web.base.url`) followed
by `/cloud/mcp`. One that ends in `/mcp`, as panels stored it before, is given
with `/cloud/mcp` instead. Odoo rewrites `web.base.url` to the address in the browser each time
a user with access to Odoo's Settings signs in, so the default follows whoever
signed in last. Set the MCP address to the address your computers reach the
panel at, or fix `web.base.url` with the system parameter
`web.base.url.freeze` set to `True`. A panel
only your network reaches, with Claude Desktop:
[Panel on an internal network](../hosts/internal-network.md#ai-agents).

### Another MCP server in the same Odoo

If the panel's Odoo also has another module that serves MCP at `/mcp`, that
module keeps `/mcp` and this panel answers at `/cloud/mcp` only. *Connect an
agent* and **Settings → Agents (MCP)** name the other module. An agent still
connected to `/mcp` reaches that module, not the panel: change its address
to `https://<your panel>/cloud/mcp`. If your OAuth provider registers the
address tokens are for (an API identifier or audience), add `…/cloud/mcp`
there too. If the panel's MCP address is a path of your proxy that forwards
to `/mcp`, make the proxy forward it to `/cloud/mcp`. The panel also leaves
`/mcp` when the other module declares only the OAuth document
(`/.well-known/oauth-protected-resource`): `/mcp` then answers nothing.

Once the other module is removed, the panel answers at `/mcp` again, and
agents connected to either address keep working: there is nothing to
connect again.

---
translates: 532cd0172216
---
# Conectar un agente { #connect-an-agent }

Abra el menú de usuario (su nombre, arriba a la derecha) y elija **Conectar un
agente**. La página muestra la **dirección MCP** de este panel, con un botón
para copiarla, y los pasos para cada cliente, con la dirección ya puesta en
cada comando.

La dirección MCP es `https://<su panel>/cloud/mcp`. Los paneles responden
también en `/mcp`, la dirección usada antes, de modo que los agentes
conectados a ella siguen funcionando; se movió porque otro módulo MCP del mismo
Odoo puede reclamar `/mcp`. Las conexiones nuevas deben usar `/cloud/mcp`.

Cómo inicia sesión su agente depende del panel:

- **Con OAuth** (IncubaCloud SaaS, o un panel autoalojado con un proveedor
  OAuth para agentes): la primera vez, el agente abre una página donde usted
  inicia sesión y lo autoriza, como hace en el navegador.
- **Con una clave de API** (un panel autoalojado sin él): usted crea una clave
  y el agente la envía en cada llamada. Vea
  [Panel autoalojado sin OAuth](#self-hosted-panel-without-oauth).

!!! info "IncubaCloud SaaS"
    Su agente inicia sesión con su cuenta de IncubaCloud. Su usuario debe
    existir en el panel: si le invitaron y nunca abrió el panel, ábralo una vez
    antes.

## Claude Code { #claude-code }

Ejecute, con la dirección de su panel:

```bash
claude mcp add --transport http --scope user incubacloud 'https://<your panel>/cloud/mcp'
```

Después ejecute `/mcp` en Claude Code y elija *incubacloud* para iniciar sesión.

## Claude y Claude Desktop { #claude-and-claude-desktop }

1. En Claude, abra **Customize**, después **Connectors**, y elija **+ Add** y
   después **Add custom connector**.
2. Póngale un nombre, por ejemplo *IncubaCloud*, pegue la dirección MCP del
   panel y elija **Continue**.
3. Deje los ajustes de inicio de sesión que detecta Claude, elija **Continue**,
   después **Add**, e inicie sesión.

Para usarlo en una conversación, elija **+** abajo a la izquierda del chat,
después **Connectors**, y actívelo.

En un plan Team o Enterprise, un Owner o Primary Owner añade el conector una
sola vez, en **Organization settings**, **Connectors** (**Add**, **Custom**,
**Web**); después cada miembro lo encuentra en **Customize**, **Connectors**, y
elige **Connect**.

!!! note "El panel debe ser accesible desde internet"
    Claude se conecta desde los servidores de Anthropic, no desde su
    ordenador. Un panel autoalojado en una red privada, tras una VPN o un
    cortafuegos que los bloquee, no se puede añadir de este modo.

## Cursor { #cursor }

Elija **Add to Cursor** en la página del panel, o añada esto a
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

## VS Code { #vs-code }

Ejecute:

```bash
code --add-mcp '{"name":"incubacloud","type":"http","url":"https://<your panel>/cloud/mcp"}'
```

## Codex { #codex }

Añada esto a `~/.codex/config.toml`:

```toml
[mcp_servers.incubacloud]
url = "https://<your panel>/cloud/mcp"
```

Después ejecute esto para iniciar sesión:

```bash
codex mcp login incubacloud
```

## Otros clientes { #other-clients }

Añada un servidor MCP remoto de tipo HTTP (streamable HTTP) con la dirección
MCP del panel. El cliente debe admitir OAuth o, en un panel autoalojado sin
OAuth, enviar una clave de API en una cabecera.

## Panel autoalojado sin OAuth { #self-hosted-panel-without-oauth }

Sin un proveedor OAuth para agentes, la página dice *Este panel solo acepta
claves API*, y todos los comandos que muestra llevan la clave.

1. Abra sus preferencias (la página las enlaza), pestaña **Seguridad**, **Claves
   API**, y elija **Agregar clave API**.
2. Odoo le pide antes que confirme quién es: su contraseña o, con autenticación
   de dos factores, el código de su aplicación de autenticación (o una passkey,
   cuando su cuenta tiene una).
3. Dé a la clave una **Descripción** (el nombre del cliente, por ejemplo) y una
   **Duración** (la más larga que ofrece Odoo depende de los grupos de su
   usuario), y pulse **Generar clave**. Cópiela: se muestra una sola vez.
   Trátela como una contraseña; el agente actúa con ella como usted, con su
   rol, hasta que usted la [revoque](revoke.md).
4. Use los comandos que muestra la página. Donde uno diga `<API_KEY>`, ponga su
   clave; donde nombre la variable de entorno `INCUBACLOUD_API_KEY`, fije esa
   variable a su clave antes de iniciar el cliente.

Todo comando que el agente quiera ejecutar entonces en un servidor o en una
instancia de producción, y toda eliminación o restauración, espera su
aprobación, con el comando exacto a la vista: vea
[Aprobaciones](confirmations.md).

| Cliente | Cómo envía la clave |
|---|---|
| Claude Code | `claude mcp add --transport http --scope user incubacloud 'https://<your panel>/cloud/mcp' --header "Authorization: Bearer <API_KEY>"` |
| Claude y Claude Desktop | Al añadir el conector, en los ajustes de inicio de sesión elija **No sign in** y, en **Request headers**, añada `Authorization` con el valor `Bearer <API_KEY>`; después elija **Continue** y **Add**. **Request headers** está en beta en Claude y no todas las cuentas lo tienen: si no lo ve, use Claude Code u otro cliente. Solo en un plan individual: un conector que un Owner o Primary Owner añade en Organization settings lo comparten todos los miembros, y también lo harían con su clave. |
| Cursor | `~/.cursor/mcp.json` con `"headers": {"Authorization": "Bearer ${env:INCUBACLOUD_API_KEY}"}`: Cursor lee la clave del entorno. No hay enlace de un clic: llevaría la clave. |
| VS Code | `code --add-mcp` con `"headers": {"Authorization": "Bearer <API_KEY>"}` |
| Codex | `bearer_token_env_var = "INCUBACLOUD_API_KEY"` en `config.toml`: Codex lee la clave del entorno. |
| Otros clientes | La cabecera `Authorization: Bearer <API_KEY>`. |

!!! info "IncubaCloud SaaS"
    Los paneles de IncubaCloud SaaS aceptan solo OAuth: una clave de API se
    rechaza, la haya creado quien la haya creado.

Un servidor con varias bases de datos debe seleccionar la base de datos del
panel por nombre, con `db_name` o `dbfilter = ^<nombre>$`; sin ello, la
dirección MCP responde 404. Un filtro por nombre de host (`%h`, `%d`) detiene
además las tareas del panel:
[INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md#the-odoo-settings-that-matter).

La dirección que la página pone en cada comando es **Configuración → Agentes
(MCP) → Dirección MCP**; si se deja vacía, es la propia dirección del panel
(`web.base.url`) seguida de `/cloud/mcp`. Una que termine en `/mcp`, como la
guardaban los paneles antes, se entrega con `/cloud/mcp` en su lugar. Odoo
reescribe `web.base.url` con la dirección del navegador cada vez que inicia
sesión un usuario con acceso a la Configuración de Odoo, así que el valor por
defecto sigue a quien inició sesión por última vez. Fije la dirección MCP a la
dirección con la que sus ordenadores llegan al panel, o fije `web.base.url`
con el parámetro de sistema `web.base.url.freeze` en `True`. Un panel al que
solo llega su red, con Claude Desktop:
[Panel en una red interna](../hosts/internal-network.md#ai-agents).

### Otro servidor MCP en el mismo Odoo { #another-mcp-server-in-the-same-odoo }

Si el Odoo del panel tiene también otro módulo que sirve MCP en `/mcp`, ese
módulo conserva `/mcp` y este panel responde solo en `/cloud/mcp`. *Conectar
un agente* y **Configuración → Agentes (MCP)** nombran el otro módulo. Un
agente que sigue conectado a `/mcp` llega a ese módulo, no al panel: cambie su
dirección a `https://<su panel>/cloud/mcp`. Si su proveedor OAuth registra la
dirección para la que son los tokens (un identificador de API o audience),
añada también allí `…/cloud/mcp`. Si la dirección MCP del panel es una ruta de
su proxy que reenvía a `/mcp`, haga que el proxy la reenvíe a `/cloud/mcp`. El
panel también deja `/mcp` cuando el otro módulo declara solo el documento
OAuth (`/.well-known/oauth-protected-resource`): `/mcp` no responde entonces
nada.

Cuando se quita el otro módulo, el panel vuelve a responder en `/mcp`, y los
agentes conectados a cualquiera de las dos direcciones siguen funcionando: no
hay nada que conectar de nuevo.

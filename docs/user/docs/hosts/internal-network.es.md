---
translates: 96426deeb77e
---
# Panel en una red interna { #panel-on-an-internal-network }

Un panel autoalojado y sus hosts pueden vivir en una red a la que no llega
internet: una máquina virtual de su oficina, un servidor tras una VPN. La mayor
parte del panel funciona igual allí. Esta página cubre lo que no: nombres y
certificados de las instancias, agentes de IA y las funciones que necesitan una
vía de entrada desde internet.

La instalación del propio panel está en el
[INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md)
del repositorio; la preparación de un host, en
[Conectar su propio VPS](connect.md).

## Qué necesita internet { #what-needs-the-internet }

| Función | En una red interna |
|---|---|
| **Certificados de Let's Encrypt** | El proxy del host demuestra cada nombre a Let's Encrypt mediante una conexión a su puerto 443, que nunca llega. Use un certificado que obtenga usted mismo: [Certificados](#certificates). |
| **Reconstruir al hacer push, vistas previas de pull requests** | Parten de las notificaciones de GitHub, que no pueden llegar a una dirección privada: la **Reconstrucción automática al hacer push** nunca se dispara. Despliegue y **Reconstruya** a mano tras un push; ambos funcionan. |
| **Conectores personalizados en Claude** (claude.ai y las apps de Claude) | Claude los llama desde servidores de Anthropic, que necesitan una dirección HTTPS pública. Conecte en su lugar un cliente que se ejecute en su ordenador: [Agentes de IA](#ai-agents). |
| **Restaurar desde un enlace** | El host solo descarga de direcciones públicas. Restaure a través del navegador o por SSH. |

Los hosts siguen necesitando HTTPS **saliente**:

- imágenes de contenedor de Docker Hub (Traefik y su proxy de socket) y de
  `ghcr.io` (las imágenes de Odoo de Tecnativa, PostgreSQL, copias de
  seguridad y salida), cuyas capas vienen de
  `pkg-containers.githubusercontent.com`;
- código de GitHub (sus repositorios, los de OCA y la plantilla de doodba) y
  paquetes de Python de PyPI;
- durante **Configuración completa** (Full Setup), también `get.docker.com` y `download.docker.com` (el
  script de instalación y los paquetes de Docker) y los espejos apt de la
  distribución;
- con la monitorización del host, las imágenes de sus agentes de Docker Hub,
  `quay.io` y `ghcr.io` (`gcr.io` en su lugar en un servidor con Docker 24 o anterior).

## Nombres: el dominio comodín { #names-the-wildcard-domain }

**Host → Traefik → Dominio comodín** es el dominio bajo el que se nombran las
instancias del host cuando no les da un nombre propio. Escríbalo con o sin el
`*.` inicial: `*.odoo.example.com` y `odoo.example.com` significan lo mismo.

| Nombre | Para |
|---|---|
| `<carpeta del proyecto>-<nombre de la instancia>.odoo.example.com` | Una instancia creada sin dominio: el panel añade esta fila a su **Red → Dominios**. Sin carpeta de proyecto, `<nombre de la instancia>.odoo.example.com`. |
| `traefik.odoo.example.com` | El panel de control del proxy, tras la **Contraseña del panel** del host. Solo cuando la ponga: un host empieza sin ella, y sin ella el panel de control no tiene dirección ni pide certificado. **Configuración completa** aplica el cambio. |

El panel no crea registros DNS. En el servidor DNS de su red, apunte todo el
dominio al host: un solo registro comodín, `*.odoo.example.com → 192.0.2.20`, o
con dnsmasq:

```text
address=/odoo.example.com/192.0.2.20
```

Una instancia también puede responder a nombres fuera del dominio comodín
(**Red → Dominios**); cada uno necesita su propio registro DNS y un certificado
que lo cubra.

## Certificados { #certificates }

Cada fila de dominio tiene una opción de **Certificado**
([qué hace cada una](../instances/index.md#custom-domains-and-certificates)).
En un host al que internet no puede llegar:

| Certificado | En una red interna |
|---|---|
| **Automático** (por defecto) | Se resuelve a Let's Encrypt, ya que el host no está detrás de una CDN, y no obtiene certificado. |
| **Let's Encrypt** | No obtiene certificado. |
| **Certificado existente** | Sirve el certificado que tiene el host, su [certificado por defecto](index.md#the-hosts-default-certificate). **El que hay que usar.** |
| **Sin TLS** | No es HTTP sin cifrar: el proxy sigue redirigiendo a HTTPS, y los visitantes reciben un certificado autofirmado. |

### Cuando el certificado no cubre un nombre { #when-the-certificate-does-not-cover-a-name }

El registro del despliegue dice, por dominio, qué obtuvo:

- `TLS for app.odoo.example.com: host's certificate`: cubierto.
- `⚠ app.odoo.example.com: the host's certificate does not cover this name;
  browsers will warn.`: el despliegue continúa, y el host sirve su
  certificado para un nombre que no cubre: los navegadores muestran una
  advertencia.
- *These domains ask for the host's certificate and the host holds none*: el
  despliegue se detiene antes de tocar el host. Cargue antes un certificado.

Un certificado comodín para `*.odoo.example.com` cubre todos los nombres un
nivel por debajo (todos los nombres que genera el panel), pero no
`odoo.example.com` en sí ni `a.b.odoo.example.com`.

### Un certificado comodín por DNS, con Cloudflare { #a-wildcard-certificate-by-dns-with-cloudflare }

Let's Encrypt puede comprobar que un dominio es suyo mediante un registro TXT
en su DNS público en lugar de una conexión a su servidor (el reto DNS-01), y
emite **comodines** solo de ese modo. El proxy del host no lo hace por usted:
usted obtiene el certificado en cualquier máquina con Docker y acceso a
internet, y lo carga en el host. El dominio debe ser una zona de su cuenta de
Cloudflare; los registros que usa su red pueden quedarse en su DNS interno.

**1. Un token de API de Cloudflare.** En Cloudflare, **My Profile → API Tokens
→ Create Token**, con el permiso **Zone → DNS → Edit**, solo para esa zona.

**2. Pida el certificado.** En esa máquina:

```bash
mkdir -p ~/certbot
printf 'dns_cloudflare_api_token = %s\n' '<your token>' > ~/certbot/cloudflare.ini
chmod 600 ~/certbot/cloudflare.ini

docker run --rm -v ~/certbot:/etc/letsencrypt certbot/dns-cloudflare:v5.9.0 \
  certonly --dns-cloudflare \
  --dns-cloudflare-credentials /etc/letsencrypt/cloudflare.ini \
  -d 'odoo.example.com' -d '*.odoo.example.com' \
  -m admin@example.com --agree-tos --non-interactive
```

La cadena y su clave quedan en `~/certbot/live/odoo.example.com/`:
`fullchain.pem` y `privkey.pem`.

**3. Cárguelo en el host.** **Host → Traefik**: pegue `fullchain.pem` en
**Certificado por defecto** y `privkey.pem` en **Clave del certificado por
defecto**, y guarde. La pestaña muestra entonces los nombres que cubre y cuándo
caduca. **Enviar ajustes de proxies de confianza** (o **Preparar servidor**) lo
envía al host.

**4. Cambie los dominios.** En cada instancia, **Red → Dominios**, ponga
**Certificado** en *Certificado existente* (incluida la fila que generó el
panel) y reconstruya o despliegue la instancia.

!!! warning "Nada lo renueva"
    Un certificado cargado así no lo renueva ni el panel ni el host. Antes de
    la fecha de caducidad que muestra la pestaña Traefik, ejecute el mismo
    contenedor con `renew` en lugar de `certonly …`, pegue el par nuevo y
    envíelo de nuevo; las instancias no necesitan reconstruirse.

Los mismos pasos cargan un certificado de su propia autoridad de certificación
o uno que haya comprado: en una red interna sirve cualquier certificado en el
que confíen los navegadores de sus usuarios. Varios certificados en un host se
cargan a mano: [RB-12](https://github.com/incubacloud/incubacloud/blob/19.0/docs/runbooks/RB-12-custom-domain-certificate.md).

## Agentes de IA { #ai-agents }

Un agente trabaja en el panel a través de su dirección MCP, como usted, con su
rol ([Agentes](../agents/index.md)). En una red interna, conéctelo desde un
cliente que se ejecute en su propio ordenador, con una clave de API.

**1. La dirección MCP.** **Configuración → Agentes (MCP) → Dirección MCP** es la
dirección que la página *Conectar un agente* pone en sus comandos. Si se deja
vacía, es la propia dirección del panel (`web.base.url`) seguida de
`/cloud/mcp`, y Odoo reescribe esa dirección cada vez que inicia sesión un
usuario con acceso a los Ajustes de Odoo: pasa a ser la del navegador de
ese usuario, `http://localhost:8069` tras un inicio de sesión a través de un
túnel SSH, por ejemplo. Fije la dirección que usan sus ordenadores, por
ejemplo `http://192.0.2.10/cloud/mcp`; o fije `web.base.url` a la dirección
del panel y añada el parámetro de sistema `web.base.url.freeze` con el valor
`True`, que detiene la reescritura. Para el MCP se admite `http` sin cifrar.
Conectar la GitHub App necesita que el panel se sirva por HTTPS, con cualquier
certificado en el que confíen sus navegadores; por HTTP sin cifrar el panel la
rechaza.

**2. Una clave de API**, creada en sus preferencias de Odoo:
[Panel autoalojado sin OAuth](../agents/connect.md#self-hosted-panel-without-oauth).

**3. Claude Desktop mediante `mcp-remote`.** Claude Desktop inicia servidores
MCP locales desde su archivo de configuración, y
[`mcp-remote`](https://www.npmjs.com/package/mcp-remote) es uno que retransmite
a una dirección remota con una cabecera en cada petición. Necesita Node.js
(`npx`) en el ordenador. En Claude Desktop, **Settings → Developer → Edit
Config** abre `claude_desktop_config.json`; añada:

```json
{
  "mcpServers": {
    "incubacloud": {
      "command": "npx",
      "args": [
        "mcp-remote",
        "http://192.0.2.10/cloud/mcp",
        "--allow-http",
        "--header",
        "Authorization:${AUTH}"
      ],
      "env": {
        "AUTH": "Bearer <API_KEY>"
      }
    }
  }
}
```

- `--allow-http`: sin él, `mcp-remote` rechaza `http` sin cifrar hacia cualquier
  cosa que no sea su propia máquina. La clave viaja entonces sin cifrar: úselo
  solo en una red de confianza, y quite el indicador cuando el panel esté tras
  HTTPS.
- `Authorization:${AUTH}` no lleva espacio tras los dos puntos a propósito;
  `mcp-remote` rellena `${AUTH}` desde `env`, donde el espacio de
  `Bearer <API_KEY>` no da problemas. `--header-file` lee la cabecera de un
  archivo en su lugar.

Reinicie Claude Desktop. Otros clientes que se ejecutan en su ordenador
(Claude Code, Cursor, VS Code, Codex) se conectan directamente a la dirección y
envían la clave como cabecera: los comandos están en la página *Conectar un
agente*.

**4. Aprobaciones.** Todo comando que un agente quiere ejecutar en un servidor
o en una instancia de producción, y toda eliminación o restauración, espera a
que usted lo apruebe, mostrando el comando exacto. Usted responde en el
cliente, o abre el enlace que le da el agente en un navegador con la sesión
iniciada en el panel. Vea [Aprobaciones](../agents/confirmations.md).

## Compruebe que funcionó { #verify-it-worked }

```bash
openssl s_client -connect app.odoo.example.com:443 -servername app.odoo.example.com </dev/null 2>/dev/null \
  | openssl x509 -noout -issuer -subject -dates
```

- [x] El emisor es Let's Encrypt (o su autoridad) y las fechas son las que
  muestra la pestaña Traefik; `TRAEFIK DEFAULT CERT` significa que ningún
  certificado del host cubre el nombre.
- [x] Al pedirle que liste sus proyectos, el agente responde con ellos.

## Resolución de problemas { #troubleshooting }

| Lo que ve | Por qué, y qué hacer |
|---|---|
| El agente recibe `401` | La clave es incorrecta, está revocada o caducada, o falta `Bearer ` en `AUTH`. |
| `404` en la dirección MCP | Odoo no sabe para qué base de datos es la petición: seleccione la base de datos del panel por nombre, con `db_name` o `dbfilter = ^<nombre>$` ([INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md#the-odoo-settings-that-matter)). |
| `mcp-remote` rechaza la dirección `http://` | Añada `--allow-http`. |
| Los comandos de *Conectar un agente* nombran `localhost:8069` | Fije la dirección MCP (paso 1). |
| Un push no reconstruye la instancia | Es lo esperado sin acceso público: reconstruya a mano. |

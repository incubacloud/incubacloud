---
translates: b645d392df66
---
# Resolución de problemas { #troubleshooting }

| Lo que ve | Por qué, y qué hacer |
|---|---|
| `401` | El agente no tiene una credencial válida: inicie sesión de nuevo desde el cliente (`/mcp` en Claude Code), o compruebe la clave de API: las claves revocadas o caducadas se rechazan. |
| `403` *Entre una vez en el panel para crear su usuario y vuelva a conectar el agente* | Su usuario aún no existe en este panel: abra el panel en el navegador una vez y conecte después el agente de nuevo. |
| `403` con otro motivo | Su usuario está inactivo, no es un usuario interno o no tiene rol en el panel. |
| *En este panel los agentes se conectan con OAuth* | Este panel no acepta claves de API: conéctese con OAuth. |
| El cliente solo ofrece claves de API o cabeceras | Su cliente no admite OAuth: use otro cliente o, en un panel autoalojado, una clave de API. |
| *Los agentes aún no pueden conectarse a este panel* (en la página *Conectar un agente*) | El panel no tiene proveedor OAuth para agentes y no acepta claves de API. En un panel alojado, contacte con el servicio de alojamiento. |
| *La dirección MCP de este panel aún no está configurada* o *no es una dirección web sencilla* | La página no muestra ningún comando. Un administrador fija o corrige la dirección MCP en **Configuración → Agentes (MCP)**. En un panel alojado, contacte con el servicio de alojamiento. |
| `503` con `Retry-After` | No se pudo llegar al servicio de inicio de sesión, el inicio de sesión de este panel para agentes no está completamente configurado o, en un panel alojado, el panel estaba dormido o reiniciándose: la primera llamada lo despierta y puede tardar hasta un minuto. Inténtelo de nuevo en breve; si dura, contacte con el servicio de alojamiento o compruebe el proveedor OAuth. |
| `429` *Demasiadas autenticaciones fallidas desde esta dirección* | 60 inicios de sesión desde su dirección fallaron en un minuto. Espere un minuto y corrija la credencial: inicie sesión de nuevo, o compruebe la clave de API. |
| *Sus agentes han hecho demasiadas llamadas en el último minuto* | Sus agentes juntos superaron el límite por usuario. Espere un minuto; los administradores pueden subirlo en **Configuración → Límites de peticiones**. |
| *Los secretos se cambian en el panel* | El agente intentó enviar una contraseña, clave o token: fíjelo en el panel. |
| *Esta confirmación ha caducado* | Pasaron más de diez minutos, o la aprobación era para otra acción: pida la acción de nuevo. |
| *Esta acción necesita su aprobación: abra … y vuelva a pedirla* | Su cliente no puede mostrar la pregunta por sí mismo: abra el enlace, apruebe y pida al agente que lo intente de nuevo. |
| Claude no puede llegar al panel | Claude se conecta desde los servidores de Anthropic: el panel debe ser accesible desde internet. |
| *Otro módulo de este Odoo, …, declara /mcp o su documento OAuth* (en *Conectar un agente* o en Configuración) | Otro módulo de servidor MCP del mismo Odoo conserva `/mcp`, y este panel responde solo en `/cloud/mcp`. Cambie la dirección de los agentes que siguen en `/mcp` por la que muestra la página o, si esa dirección es una ruta de su proxy, haga que el proxy la reenvíe a `/cloud/mcp`: vea [Otro servidor MCP en el mismo Odoo](connect.md#another-mcp-server-in-the-same-odoo). |
| `404` en la dirección MCP (autoalojado) | Odoo no seleccionó la base de datos del panel. Selecciónela por nombre, con `db_name` o `dbfilter = ^<nombre>$`, no por nombre de host: un filtro sobre `%h` o `%d` detiene además las tareas del panel ([INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md#the-odoo-settings-that-matter)). |

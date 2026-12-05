---
translates: cb3af38f069d
---
# Notificaciones { #notifications }

Esté al tanto de lo que hace su plataforma sin vigilar la pantalla. Cada
usuario configura sus propios canales desde el menú de la campana de la
cabecera (ventana **Notificaciones**).

## Qué dispara una notificación { #what-triggers-a-notification }

Los resultados de las tareas (un despliegue, una reconstrucción, una copia de
seguridad o cualquier otra operación que termina, con éxito o no) y las
alertas. Las alertas tienen dos niveles: **crítica** (host inaccesible,
instancia caída, disco crítico…) y **advertencia** (un contenedor de una
instancia caído, errores en el registro de una instancia, un pago de
suscripción rechazado…). Los despliegues y reconstrucciones fallidos se tratan
como **graves** y se entregan siempre de inmediato. Las alertas de los
registros de seguridad de sus servidores, y qué hacer con cada una, están en
[Alertas de seguridad](security-alerts.md); algunas llevan direcciones IP en su
texto, que todos los canales reciben tal cual.

Una advertencia abierta que pasa a crítica se anuncia de nuevo, en todos los
canales, a todos aquellos cuyo nivel cubre las alertas críticas.

## Sus preferencias { #your-preferences }

- **Nivel**: decide qué resultados de tareas y qué alertas le llegan:

    | Nivel | Tareas | Alertas |
    | --- | --- | --- |
    | `Todos` | todos los resultados | críticas y advertencias |
    | `Fallos y advertencias` (por defecto) | solo las fallidas | críticas y advertencias |
    | `Solo fallos` | solo las fallidas | solo críticas |
    | `Ninguno` | ninguna | ninguna |

    El resumen diario sigue el mismo nivel. Una cuenta creada antes de la
    versión 1.0.193 conserva el nivel que tenía (`Solo fallos` era el valor por
    defecto).
- **Proyectos silenciados**: silencia todo lo de los proyectos que no le
  interesan.
- Las notificaciones cubren solo lo que ya puede ver: las reglas de
  visibilidad de proyectos se aplican a todos los canales.

## Canales { #channels }

### En la aplicación (siempre activo) { #in-app-always-on }

Avisos emergentes para tareas terminadas y alertas críticas, más la insignia de
alertas de la cabecera. En tiempo real, sin configuración.

### Correo electrónico { #email }

Actívelo y elija un modo:

- **Inmediato**: un correo por resultado de tarea o alerta.
- **Resumen diario**: un único correo de resumen cada mañana. Los fallos graves
  (despliegue/reconstrucción) y las alertas críticas siguen llegando de
  inmediato.

### Telegram { #telegram }

1. Active **Enviar notificaciones por Telegram**, cree un bot con
   [@BotFather](https://t.me/BotFather) y pegue el token del bot.
2. Envíe cualquier mensaje a su bot y pulse **Detectar** junto a *ID de chat*:
   la plataforma encuentra su chat automáticamente.
3. **Enviar mensaje de prueba** para comprobarlo, y después **Guardar**.
   Listo: los resultados de tareas y las alertas llegan como mensajes de
   Telegram, según su nivel.

Desactivar **Enviar notificaciones por Telegram** y guardar elimina el token
del bot y el ID de chat. Para volver a activarlo, pegue el token de nuevo.

### Webhook { #webhook }

Apunte la plataforma a cualquier endpoint HTTPS para integrarla con puentes de
Slack, herramientas de guardia o su propia automatización. Llegan dos tipos de
evento como POST en JSON: `job_state_change` para las tareas terminadas con
éxito, y `alert` para fallos y alertas de infraestructura:

```json
{
  "event": "job_state_change",
  "job_id": 123,
  "job_name": "Deploy Instance",
  "state": "done",
  "severe": false,
  "host": "host-1",
  "instance": "production",
  "log_url": "https://…/cloud/log/123",
  "timestamp": "2026-07-12 10:00:00"
}
```

```json
{
  "event": "alert",
  "alert_id": 45,
  "code": "job_failed",
  "level": "critical",
  "message": "Deploy Instance on production failed",
  "host": "host-1",
  "instance": "production",
  "job_id": 123,
  "log_url": "https://…/cloud/log/123",
  "timestamp": "2026-07-12 10:00:00"
}
```

Cuando una alerta se cierra **automáticamente** (el monitor que la lanzó
observa la recuperación), se envía de nuevo la misma forma de carga con
`"event": "alert_resolved"`: los consumidores pueden cerrar el incidente que
abrieron con el evento `alert`. Descartar una alerta a mano en el panel *no*
envía este evento: el operador que la silencia ya la está mirando.

Si fija un **secreto**, cada petición lleva una cabecera
`X-IncubaCloud-Signature: sha256=<hex>`: el HMAC-SHA256 del cuerpo sin
procesar. Verifíquela con una comparación de tiempo constante antes de fiarse
de la carga.

Active **Enviar notificaciones al webhook** para introducir la URL y el
secreto. Desactivarlo y guardar elimina ambos.

## Alertas de uso de copias { #backup-usage-alerts }

Aparte de estas notificaciones, cada destino de copias puede enviar un correo
de aviso cuando su uso cruza un umbral (80 % por defecto). Se configura en la
página de detalle del destino.

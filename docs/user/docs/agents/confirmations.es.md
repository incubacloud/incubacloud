---
translates: 7d56d17ff3b5
---
# Aprobaciones { #approvals }

Algunas acciones esperan su aprobación, pida lo que pida el agente:

- eliminar un proyecto, una instancia (archivada o no), un servidor o un
  destino de copias;
- restaurar una copia de seguridad o la recuperación continua, y sustituir los
  datos de un staging por una copia de producción;
- mover una instancia o deshacer un traslado, y restablecer la GitHub App;
- confiar en la clave SSH de un servidor: ve la clave de confianza hasta ahora
  y la que presenta ahora el servidor; compárelas antes de aprobar;
- un enlace de inicio de sesión a una instancia: ve el usuario de la instancia
  (nombre, login e id), si es administrador y si la instancia es de
  producción;
- un enlace de descarga de una copia: ve el archivo y la instancia;
- escribir en una rama de un repositorio que ya existía antes de que la creara
  el agente, diciéndolo cuando una instancia de producción se reconstruye a
  partir de ella; cualquier cosa escrita en un repositorio público; un pull
  request en un repositorio público, o en un proyecto que hace una vista
  previa de producción por cada pull request; crear un repositorio y conectar
  uno a un proyecto;
- un comando en una instancia de **producción**, y todo comando en un
  servidor: ve el comando exacto;
- en IncubaCloud SaaS, todo lo que cueste dinero, e invitar, quitar o reactivar a
  un usuario o cambiar su rol;
- purgar el registro de auditoría y cambiar un ajuste de seguridad: la
  retención de la auditoría, los proxies de confianza (los del panel o los de
  un servidor), un límite de peticiones (también el de los agentes), el emisor
  de los agentes, la dirección MCP y, en IncubaCloud SaaS, los ajustes de
  observabilidad. Ve cada valor antes y después.

Una acción que el panel rechazaría de todos modos (su rol no la permite, la
instancia de producción no se puede refrescar) se rechaza antes de preguntarle.

## Cómo se le pregunta { #how-you-are-asked }

Depende de su cliente:

| Cliente | Qué ve |
|---|---|
| Clientes que muestran formularios | Una pregunta de sí/no dentro del cliente, que dice qué va a ocurrir. |
| Clientes que abren enlaces | El cliente abre la página de aprobación del panel; cuando usted aprueba, continúa. |
| Otros clientes | El agente le da un enlace a la página de aprobación del panel; tras aprobar, pídale que lo intente de nuevo. |

Pasar un servidor a facturación mensual solo lo aprueba una persona, en la
página de aprobación del panel o en la tarjeta del asistente, aunque el
programa del agente muestre formularios.

La página de aprobación necesita su sesión en el panel: inicie sesión como
usted mismo, si no lo está. Otro usuario no puede responderla, y usted no puede
responder las suyas. Muestra lo que va a ocurrir (un comando en un bloque
propio) con **Aprobar** y **Cancelar**. Si cancela, el agente no lo hace.

Una aprobación dura **diez minutos** y se usa **una vez**, por el agente que la
pidió: la misma acción de nuevo vuelve a preguntar, valores distintos preguntan
de nuevo, y otro de sus agentes (otro cliente u otra clave de API) no puede
usarla.

!!! warning "De qué le protege una aprobación"
    Le protege de los errores del agente y de las instrucciones ocultas en un
    registro o en un correo que leyó el agente. **No** le protege de un cliente
    en el que no debería confiar (un cliente así puede responder «sí» por sí
    mismo) ni de un agente que maneja su navegador mientras su panel está
    abierto: puede abrir la página y aprobar. Conecte solo clientes en los que
    confíe, y [revoque](revoke.md) los que deje de merecerle confianza.

Un administrador puede dejar que una credencial de una persona actúe sin estas
aprobaciones, hasta una fecha o sin fecha de fin: vea
[Aprobación automática](auto-approval.md).

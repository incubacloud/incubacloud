---
translates: f1f171b8bab8
---
# Aprobación automática { #auto-approval }

La aprobación automática permite que **una credencial de una persona** actúe
sin preguntar, hasta una fecha o sin fecha de fin: una clave de API, un cliente
OAuth (un cliente MCP con el que la persona inició sesión) o el
[asistente](../assistant/index.md) del panel. Mientras la regla está activa,
toda acción que esperaría una [aprobación](confirmations.md) se ejecuta de
inmediato. Los demás agentes siguen preguntando.

Es para un agente que deja trabajando por su cuenta (una clave dedicada a una
automatización, por ejemplo) mientras los agentes que usa a diario siguen
preguntándole antes. Está desactivada hasta que un administrador concede una
regla.

!!! danger "A qué renuncia"
    Una aprobación es el momento en que una persona lee lo que un agente está a
    punto de hacer. Con una regla no lo hay, para **toda** acción que permita el
    rol de la persona, producción incluida. Lea los riesgos de más abajo antes
    de conceder una.

## Qué se ejecuta sin preguntar { #what-runs-without-asking }

Todo lo que lista la página de [Aprobaciones](confirmations.md), y no se retiene
nada: eliminar proyectos, instancias, servidores y destinos de copias; restaurar
sobre producción; comandos en instancias de producción y en servidores; ajustes
de seguridad y purgar el registro de auditoría; enlaces de inicio de sesión y
descargas de copias; escribir en cualquier rama y en repositorios públicos. Para
el asistente, también aquello para lo que mostraría una tarjeta, incluidos los
cambios tras leer registros, archivos o correo.

Lo que se queda como está: el rol y los proyectos de la persona, toda
comprobación que hace el panel antes de preguntar (una acción que rechaza sigue
rechazada), los secretos (nunca llegan a un agente) y los límites de llamadas.

!!! info "Paneles alojados"
    Un panel alojado puede configurarse para no permitir la aprobación
    automática. Entonces **Configuración → Agentes (MCP)** lo dice, las reglas ya
    concedidas quedan en pausa y una concesión nueva se rechaza.

    En un panel cuyos agentes pueden ejecutar acciones que cobran dinero
    (pedidos, compras, cambios de plan facturados a su cuenta), esas acciones
    son la excepción que usted elige: se quedan fuera de una regla salvo que
    marque **Incluir cobros** cuando la concede. Sin ello siguen preguntando,
    como antes; con ello también se ejecutan sin preguntar. El aviso, la lista
    de reglas y la lista de herramientas del agente dicen si una regla las
    incluye.

    Pasar un servidor a facturación mensual siempre pide aprobación, aunque haya
    una regla de aprobación automática activa.

## Los riesgos { #the-risks }

El panel deja de protegerle de tres cosas:

1. **Los errores del modelo.** Una llamada equivocada (otra instancia, otra
   copia) se ejecuta de inmediato. Los agentes tratan «el panel pregunta antes»
   como una red de seguridad y llaman a una herramienta para *proponer* una
   acción; con una regla no hay red. Eliminar, restaurar sobre producción, la
   recuperación continua y quitar una copia congelada no se pueden deshacer.
2. **Instrucciones ocultas en lo que lee el agente**: un registro, un correo
   recogido, un archivo de un repositorio, la salida de un comando, el final de
   un trabajo, una alerta, y todo lo que lee fuera del panel, como una incidencia
   o una página web. Si el agente las sigue, se ejecutan, también en
   producción, y nadie las ve antes. Lo que busca una instrucción así es
   eliminar o restaurar, un comando en un servidor o sacar datos: un enlace de
   inicio de sesión, una descarga de copia, un repositorio público o las
   notificaciones enviadas a otro chat.
3. **Una credencial filtrada.** Quien tenga la clave o el token del cliente
   actúa como esa persona, sin preguntar, hasta que termine la regla. Revoque
   la regla *y* la credencial.

Tenga también en cuenta:

- **Una regla para un administrador** alcanza todo lo que hace un
  administrador: ajustes de seguridad, confiar en la clave SSH de un servidor
  sin que nadie la compare, comandos en todos los servidores (también el del
  propio panel, desde el que su agente puede escribir en la base de datos del
  panel, reglas incluidas) y purgar el registro de auditoría.
- **Un agente que maneja el navegador de un administrador**, con el panel
  abierto, puede conceder una regla, igual que puede aprobar una acción: el
  panel rechaza una concesión que llegue a través de la conexión de un agente,
  pero no puede distinguir un navegador que maneja un agente de la persona.
- **Quien tenga una terminal en el servidor del panel, o sea el administrador
  del sistema de Odoo**, tiene la base de datos del panel y, con ella, las
  reglas.
- **Con un cliente OAuth**, la regla cubre todas las sesiones de esa persona con
  esa aplicación, en cualquier dispositivo. Desconectar el agente no termina la
  regla: si la persona vuelve a conectar la misma aplicación, se aplica de
  nuevo. Revoque también la regla.
- **Quién responde.** La auditoría nombra a la persona cuya credencial actuó, no
  al administrador que concedió la regla.
- **Revocar no deshace.** Lo que ya se ejecutó, o está en cola, se queda.
- **La auditoría registra acciones, no lecturas.** Dice lo que hizo el agente,
  no lo que había leído antes de hacerlo.
- **La auditoría no se conserva para siempre.** Su retención (**Configuración →
  Logs y retención → Retención del registro de auditoría**), **Purgar logs
  antiguos ahora** y el `purge_audit_logs` de un agente eliminan filas antiguas,
  también las de lo que aprobó una regla; la regla, su recuento de llamadas y su
  último uso se quedan. La **Actividad** de una regla puede entonces listar
  menos acciones de las que cuenta.

## Conceder una regla { #grant-a-rule }

Solo un administrador concede una regla, desde el panel; la conexión de ningún
agente puede conceder, ampliar ni revocar una.

1. Conecte primero el agente: una regla se concede a una credencial que ya se
   ha conectado al panel (el asistente se ofrece para las personas que lo
   usan).
2. Abra **Configuración → Agentes (MCP)** y elija **Conceder aprobación
   automática…**.
3. Elija la **Persona**, su **Credencial** (cada una muestra su id y cuándo se
   conectó por última vez, para distinguir dos claves con el mismo nombre) y
   cuánto tiempo: 7, 30 o 90 días, **Sin caducidad**, o hasta una fecha. El panel
   no deja nada elegido de antemano y recomienda 90 días, el período habitual de
   rotación de una credencial. Una regla sin fecha de fin dura hasta que se
   revoca, se elimina la clave de API o se archiva a la persona: cuánto tiempo
   es decisión suya, y una fecha es más segura.
4. Lea el aviso. Nombra a la persona, la credencial y la fecha (o dice que la
   regla no tiene fecha de fin) y lista los riesgos de arriba. Marque **Lo
   entiendo, y asumo la responsabilidad de lo que este agente haga sin
   preguntar** y elija **Conceder aprobación automática**.

El panel conserva quién la concedió, cuándo, desde qué dirección y qué versión
del aviso. Una regla no se puede ampliar: cuando termina, conceda una nueva,
con el aviso de nuevo. Conceder una regla a una credencial que ya tiene una la
sustituye.

## Cuándo termina una regla { #when-a-rule-ends }

Una regla deja de aprobar de inmediato, en la siguiente llamada, cuando:

- pasa su fecha, si la tiene;
- se revoca: un administrador revoca cualquier regla, y una persona la suya,
  desde **Configuración → Agentes (MCP)**, o desde **Conectar un agente**;
- se archiva a la persona: sus reglas terminan, y siguen terminadas si la
  persona se reactiva;
- se elimina la clave de API o caduca.

Cuando el rol de la persona **sube**, la regla se **pausa**: se concedió para lo
que la persona podía hacer entonces. Un administrador concede una nueva si debe
cubrir el rol nuevo.

## Dónde se ve { #where-you-see-it }

- **Configuración → Agentes (MCP)**: todas las reglas, con su persona y rol,
  credencial, quién la concedió y cuándo, su fecha (o *Sin caducidad*), cuándo
  se usó por última vez, cuántas llamadas aprobó y su estado (activa, en
  pausa, caducada o revocada). **Actividad** lista lo que aprobó la regla, con
  su concesión y su final.
- **Conectar un agente**: la persona a la que cubre una regla ve *… actúa sin
  preguntar hasta …* (o *… sin caducidad*), con **Revocar**.
- **El registro de auditoría** de instancias y servidores: *aprobada
  automáticamente* tras el nombre del agente (la regla y quién la concedió, al
  pasar el cursor), y *aprobada* cuando la persona aprobó la acción.
- **Los trabajos**: el historial y la actividad de una instancia muestran *vía
  agente … · aprobada automáticamente* bajo el usuario.
- **El chat del asistente**: cada acción muestra *se ejecutó sin preguntar*, y lo
  dice cuando el asistente había leído contenido que otras personas pueden
  escribir.
- **El propio agente**: su lista de herramientas dice cuáles se ejecutan sin
  preguntar, y hasta cuándo (o que la regla no tiene fecha de fin).

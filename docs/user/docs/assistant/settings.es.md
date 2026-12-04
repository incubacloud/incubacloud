---
translates: c0d8b834b007
---
# Configuración del asistente { #assistant-settings }

Los administradores configuran el asistente en **Configuración → Asistente**.
Está desactivado hasta que lo active. Los cambios se guardan con **Guardar
cambios** de la página.

Desactivado, nadie puede preguntarle nada. Sus usuarios conservan sus
conversaciones, para leerlas o eliminarlas hasta que caducan, 30 días después
de su última actividad; el botón se queda para ellos mientras tanto.

## Proveedor y clave { #provider-and-key }

El asistente usa su propia clave de un proveedor de IA: **Anthropic**, u
**OpenAI**, **Google Gemini** y **OpenRouter** (marcados *beta*: aún no
probados con las herramientas del panel). El panel habla con cada proveedor en
su propia dirección fija y con ningún otro: no hay campo para una dirección
web. Un panel autoalojado necesita acceso saliente a la dirección del proveedor
(y a la de GitHub, para el código).

Pegue la clave en **Clave del proveedor** y guarde: el panel lista con ella los
modelos del proveedor, de modo que una clave equivocada, o un panel que no
puede llegar al proveedor (un panel autoalojado sin acceso a internet), se
detecta al instante. La clave se guarda cifrada y no se vuelve a mostrar;
escriba una nueva para sustituirla, o pulse **Quitar la clave** (el asistente
se desactiva).

Todos los usuarios a los que sirve el asistente usan esta única clave, cada uno
con su propio rol.

**Cambiar de proveedor.** Una clave pertenece a un proveedor, así que escriba
la clave del proveedor nuevo en el mismo guardado. Los modelos son los del
proveedor nuevo: los modelos permitidos y el predeterminado empiezan vacíos y
el asistente se desactiva: **Asistente activado** no se puede marcar hasta que
se guarde la clave nueva. Elija los modelos y actívelo como la primera vez,
casilla incluida, y guarde. Todos vuelven a ver el aviso del primer uso, que
ahora nombra al proveedor nuevo.

## Activarlo { #switching-it-on }

**Asistente activado** necesita una clave, al menos un modelo permitido y un
modelo predeterminado, y una casilla marcada con él. La casilla se pide **cada
vez** que se activa el asistente, y no de nuevo mientras siga activado. El
panel registra la fecha, quién la marcó y desde qué dirección, y lo muestra
bajo el formulario.

!!! info "IncubaCloud SaaS"
    La casilla es **Acepto la sección 12 bis (Funciones de IA) de los Términos
    del servicio**, con un enlace a los Términos: dicen qué se envía al
    proveedor de IA, quién lo paga y qué acciones esperan confirmación.
    IncubaCloud registra primero su aceptación en su cuenta, con la versión de
    los Términos, y el panel la muestra: *Sección 12 bis de los Términos
    aceptada el … por … desde … (términos del …)*. Si no se pudo registrar, el
    asistente se queda desactivado y el panel lo dice; inténtelo de nuevo más
    tarde.

En un panel autoalojado no hay Términos de IncubaCloud que aceptar. La casilla
es **Entiendo que lo que el asistente lee se envía a mi proveedor de IA, y que
puede equivocarse**, sin enlace. Se registra solo en el panel, sin versión:
*Activado por última vez, con la casilla marcada, el … por … desde …*.

## Modelos { #models }

La lista viene del proveedor, con la clave; **Actualizar la lista** la lee de
nuevo. Elija los modelos que pueden escoger sus usuarios (**Permitidos**), y el
predeterminado (**Por defecto**). Los modelos **Recomendado** se probaron con
las herramientas del panel; los **Sin probar** pueden fallar, sobre todo al
escribir módulos.

*Precio desconocido*: el panel no conoce el precio de ese modelo. Sin límite
mensual se puede usar, y solo se cuentan sus tokens. Con un límite no se puede:
su coste no se podría contar contra el límite, así que no puede permitirlo
(*No se puede usar con un límite mensual*), los usuarios lo ven deshabilitado
en el chat, y el modelo predeterminado debe tener un precio conocido.

El panel pide al proveedor el modelo elegido y ningún otro: nunca deja que el
proveedor recurra a otro modelo, y una respuesta de uno distinto se aparta y se
anota en el registro de auditoría. Una conversación cuyo modelo ya no está
permitido pasa al predeterminado en su siguiente mensaje, y lo dice.

## Usuarios { #users }

Solo ven el asistente los usuarios que usted marque. Elíjalos uno por uno; su
rol sigue decidiendo lo que el asistente puede hacer por ellos.

Lo que pide una confirmación no es un ajuste: las mismas reglas valen en todos
los paneles (vea [el asistente](index.md#confirmations)). Después de que el
asistente lea texto que otras personas pueden escribir (registros, archivos de
repositorio, correo, la salida de un comando), todo cambio de esa tarea
pregunta al usuario, incluido el trabajo en su propia rama nueva, hasta que el
usuario vuelva a escribir.

## Límites { #limits }

- **Límite mensual por usuario** (en EUR): un solo valor, el mismo para todos
  los usuarios: lo que pueden costar las conversaciones de cada usuario al mes,
  en euros, aproximadamente (0: sin límite). Cuando un usuario lo alcanza, el
  asistente se detiene para él hasta el mes siguiente o hasta que usted lo
  suba. Cada usuario ve su propio gasto en el chat.
- **Pasos por tarea**: llamadas al modelo que puede hacer una tarea antes de
  detenerse y preguntar si continuar (30 por defecto, de 1 a 200).

## Uso { #usage }

La tabla muestra los tokens y el coste aproximado de cada usuario por mes. Los
costes son estimaciones a partir de los precios públicos del proveedor, en
euros; lo que paga es la factura de su proveedor. Una fila marcada con *
incluye llamadas de modelos cuyo precio no se conoce: solo cuentan sus tokens.

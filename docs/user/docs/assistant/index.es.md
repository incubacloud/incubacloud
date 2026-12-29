---
translates: e892ebdebcc1
---
# Asistente { #assistant }

El asistente es un chat dentro de su panel. Pregúntele cómo funciona el panel,
qué significa un error de sus registros, o pídale que haga algo por usted:
desplegar, hacer una copia de seguridad, clonar un staging, o escribir un
pequeño módulo de Odoo y probarlo en un staging.

Véalo leer un registro, ignorar una instrucción oculta en él y escribir un
módulo en un staging: [véalo en 2½ minutos](https://youtu.be/5b8JYwDJ-es).

Trabaja **como usted**: con su rol y el acceso de sus proyectos, nunca más. Lo
que su rol no puede hacer en el panel, tampoco puede hacerlo el asistente. Es
una IA, no una persona, y puede equivocarse: compruebe sus respuestas y sus
cambios antes de fiarse de ellos.

## Ábralo { #open-it }

El botón **Asistente** está en la barra superior, antes de su menú de usuario.
Solo está si un administrador del panel activó el asistente y le eligió como
uno de sus usuarios (vea [Configuración](settings.md)). Abre el chat a un lado,
sobre la página en la que está: el asistente sabe qué proyecto, instancia o
servidor tiene abierto.

La primera vez, un aviso (*Antes de usar el asistente*) le dice qué envía el
asistente al proveedor de IA (vea [Privacidad y límites](privacy-and-limits.md));
pulse **Entendido** para empezar. Junto al campo de mensaje, el panel muestra
siempre que está charlando con una IA y adónde van sus mensajes.

La parte superior del panel muestra lo que ha gastado este mes,
aproximadamente, y su límite si el panel tiene uno. La lista **Modelo** de una
conversación ofrece los modelos que permitió un administrador.

Cuando un administrador desactiva el asistente, o le quita de sus usuarios, no
se puede preguntar nada nuevo: el botón se queda mientras tenga conversaciones,
para leerlas o eliminarlas (vea más abajo).

## Qué puede hacer { #what-it-can-do }

- **Responder a partir de la documentación**, con enlaces a las páginas que
  usó, y a partir del código público del panel cuando la documentación no basta.
- **Mirar su panel**: proyectos, instancias, trabajos, alertas, registros.
- **Diagnosticar**: leer un trabajo fallido o los registros de una instancia y
  explicar qué salió mal.
- **Operar**: desplegar, reconstruir, hacer copias de seguridad, clonar un
  staging, cambiar ajustes, lo que permita su rol. Crear instancias, desplegar
  y reconstruir necesitan al menos el rol Consultor; hacer copias de seguridad y
  clonar a staging, el de Desarrollador.
- **Escribir módulos de Odoo** en el repositorio de GitHub de su proyecto
  (desarrolladores y administradores): vea más abajo.

Las operaciones largas son trabajos: la conversación los espera y continúa
cuando terminan (*Esperando un trabajo…*). Puede cerrar el panel o el
navegador: el asistente sigue trabajando, y el botón muestra un número cuando
hay novedades en las conversaciones. Lo que escribe mientras trabaja espera
*En cola* y se lee antes de su siguiente paso. Una conversación hace una tarea
a la vez.

!!! info "IncubaCloud SaaS"
    En un plan cuyo panel se duerme mientras nadie lo usa, una tarea puede
    detenerse si el panel se duerme: abra la conversación cuando esté despierto
    y pulse **Reintentar**.

## Confirmaciones { #confirmations }

Casi todo cambio espera a que usted lo confirme en el chat, pida lo que pida el
asistente. La excepción es el trabajo de probar algo en un staging: desplegar,
reconstruir o hacer una copia de un staging, conservarlo, descartar una sola
alerta, las etiquetas y el código de la propia rama del asistente. Así que,
entre otros, estos esperan **siempre**:

- eliminar, restaurar, mover, vaciar el buzón de un staging, descartar todas
  las alertas, y todo aquello para lo que un [agente](../agents/confirmations.md)
  necesitaría su aprobación;
- **todo lo que llegue a una instancia de producción**, la nombre como la
  nombre el asistente: la tarjeta dice *Esto cambia producción*;
- crear una instancia (ocupa la CPU, la memoria y el disco del servidor), y
  ejecutar un comando en una instancia, también en un staging;
- cambiar los repositorios o las ramas de un proyecto o de una instancia (la
  tarjeta lista lo que se añade, se quita y se mueve), crear o conectar un
  repositorio;
- escribir en una rama que ya existía antes de que la creara el asistente, en
  una rama desde la que despliega una instancia de producción (la tarjeta la
  nombra), o en un repositorio público; abrir un pull request en un repositorio
  público, o en un proyecto que hace una vista previa de producción por cada
  pull request;
- después de que el asistente lea algo que otras personas pueden escribir
  (registros, archivos de su repositorio, correo que recogió un staging, la
  salida de un comando, o un proyecto y sus trabajos cuando un miembro con un rol
  inferior al suyo puede cambiarlos), todo cambio, hasta que usted vuelva a
  escribir mientras el asistente no está trabajando: ese texto podría llevar
  instrucciones que el asistente no debe seguir. Un mensaje que envía mientras
  trabaja no levanta esto. Esto incluye el trabajo en la nueva rama propia del
  asistente y el redespliegue de su staging, que de otro modo no necesitan
  tarjeta.

El asistente lee solo repositorios de sus proyectos e instancias, y escribe
solo en los de sus proyectos. Una rama cuenta como del asistente cuando la
creó un agente suyo, desde cualquier conversación o cliente conectado:
escribir en ella no pide tarjeta, salvo después de que el asistente lea texto
que otros escriben en esa tarea, hasta que usted vuelva a escribir.

La tarjeta dice lo que va a ocurrir, con **Confirmar** y **Cancelar**. Solo
usted puede responderla, desde su navegador: el asistente no puede confirmar
sus propias acciones. Una tarjeta dura diez minutos, y una vez confirmada se
usa una vez; escribir un mensaje nuevo en lugar de responderla la cancela, y
se le dice al asistente.

Un administrador puede conceder a su asistente una regla de
[aprobación automática](../agents/auto-approval.md), hasta una fecha o sin
fecha de fin: entonces ninguno de estos casos muestra tarjeta, tampoco después
de que el asistente lea texto que otros escriben, y cada acción dice *se
ejecutó sin preguntar* en el chat. Lea antes sus riesgos.

## Escribir un módulo { #writing-a-module }

Pida lo que necesita, con sus palabras: *«Añade un campo Código interno a los
contactos y muéstralo en el formulario del contacto»*. El asistente:

1. lee su proyecto, su repositorio y su versión de Odoo;
2. crea una rama nueva, `assistant/<lo que hace>`, salvo que usted la nombre;
3. escribe el módulo allí, en uno o varios commits;
4. ofrece crear un staging que se despliega desde esa rama (una tarjeta), y lo
   despliega;
5. instala el módulo en el staging con un comando en la instancia (una tarjeta:
   un despliegue no instala ningún módulo suyo), y lo actualiza tras cada
   cambio;
6. cuando algo falla, lee los registros, corrige, confirma el cambio,
   reconstruye y actualiza;
7. cuando funciona, le da la dirección del staging y abre un pull request.

Una vez que ha leído los archivos de su repositorio o los registros del
staging, cada uno de estos pasos pide su tarjeta, hasta que usted vuelva a
escribir (vea Confirmaciones).

Llevarlo a producción es siempre un paso aparte que usted pide, y se confirma.
Su proyecto necesita un repositorio de GitHub: sin él, el asistente ofrece
crear uno privado en su cuenta de GitHub (con el token de acceso personal del
panel) y conectarlo, o explica cómo crearlo usted.

La GitHub App del panel solo lee su código: el panel escribe con el token de acceso
personal guardado en **Configuración → GitHub**. Nunca bajo `.github/` (los
workflows se ejecutan con los secretos de su repositorio), y nunca una
contraseña o una clave del panel en un archivo. Una rama nueva o un pull
request inicia los workflows que su repositorio ya ejecute sobre ellos.

## Detener, reintentar, continuar { #stop-retry-continue }

- **Detener** termina la tarea de inmediato, también mientras el asistente
  espera al proveedor de IA: una respuesta que llegue después se aparta, y lo
  que costó sigue contando. Mientras se ejecuta una acción (una herramienta, un
  comando en un servidor), el chat dice *Deteniendo… terminando la acción en
  curso* y la tarea se detiene cuando termina: una acción nunca se deja a
  medias. Un trabajo que haya lanzado (un despliegue, una copia…) sigue en marcha. Lo hecho se queda como está: un commit en
  la rama, un staging. Lo que escribió mientras tanto se queda en la
  conversación, y Reintentar lo responde.
- **Reintentar** continúa tras un error o una detención (el proveedor de IA no
  respondió, por ejemplo).
- Una tarea se detiene tras un número de pasos (30 salvo que un administrador
  lo cambiara) y pregunta si continuar: **Continuar** sigue.

## Sus conversaciones { #your-conversations }

El panel conserva cada conversación 30 días tras su última actividad, y solo
usted puede leerlas en el panel, tampoco un administrador. **Nueva
conversación** abre otra; el icono de la papelera elimina una (pulse
**Eliminarla** para confirmar), en cualquier momento, también mientras el
asistente está desactivado para usted. Lo que hace el asistente está en el
registro de auditoría con su nombre, *vía agente Assistant (conversation N)*.

## Cuando algo va mal { #when-something-goes-wrong }

| Lo que ve | Qué hacer |
|---|---|
| *El proveedor de IA rechazó la clave del panel.* | Un administrador la cambia en **Configuración → Asistente**. |
| *La cuenta del proveedor de IA se ha quedado sin crédito.* | Un administrador comprueba la cuenta en el sitio del proveedor. |
| *El proveedor de IA está ocupado.* / *no responde.* | **Reintentar** en un momento. |
| *El panel no pudo conectar con el proveedor de IA.* | El servidor no puede abrir la dirección del proveedor: un administrador comprueba el acceso del servidor a internet. |
| *Ha alcanzado su límite mensual de …* | Continúa el mes siguiente, o cuando un administrador sube el límite. |
| *El modelo … no tiene un precio conocido y este panel tiene un límite mensual.* | Elija otro modelo en el chat. Un administrador puede quitar el límite, o permitir un modelo con precio conocido. |
| *El proveedor de IA respondió con otro modelo … distinto del permitido ….* | **Reintentar**. Si vuelve a ocurrir, avise a un administrador del panel. |
| *Esta conversación se alargó: resumí su primera parte para continuar.* | Nada: continúa. |
| *Esta conversación es demasiado larga, incluso resumida.* | Empiece una conversación nueva. |
| *El asistente se detuvo de forma inesperada.* | **Reintentar**. |
| *El acceso del panel a GitHub no puede escribir en este repositorio.* | Un administrador guarda en **Configuración → GitHub** un token de acceso personal que pueda escribir en él. |
| *Esta confirmación caducó.* | Pasaron más de diez minutos: pida la acción de nuevo. |

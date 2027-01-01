---
translates: 90eefd1d9ded
---
# Instancias { #instances }

Una **instancia** es un despliegue de Odoo en ejecución: un contenedor, una
base de datos, un filestore. Pertenece a un proyecto y se ejecuta en un host.

!!! warning "Antes de crear la primera instancia"
    - **Primero, producción.** Un staging es una copia de producción: hasta
      que el proyecto tiene una instancia de producción, el **+** de la
      sección de staging sigue deshabilitado. Despliegue producción y use
      después **Clonar a staging**, junto a ella en el menú lateral del
      proyecto, para obtener un staging con los datos de producción.
    - **Producción necesita un destino de copias.** Desplegarla sin ninguno se
      rechaza (*No hay destino de copias configurado para esta instancia*). Registre
      antes un destino ([Copias de seguridad](../backups/index.md#backup-destinations))
      y elíjalo en la instancia, en su proyecto, o para todas las instancias
      de producción en **Configuración → General → Destino de copias por
      defecto**.

    El entorno de una instancia se elige al crearla y no se puede cambiar
    después.

## Conceptos { #concepts }

- **Instancia de producción**: la que ve el cliente. Los redespliegues siguen
  el flujo de reconstrucción segura (prueba de arranque antes del cambio). Una
  por proyecto.
- **Instancia de staging**: copia de prueba. Los redespliegues pasan por la
  misma prueba de arranque. Tantas como quiera: los stagings se ejecutan en
  servidores que ya paga, así que nunca cuentan contra el cupo de instancias
  de un plan SaaS.
- **Versión de Odoo**: una de las que ofrece el panel, de la 8.0 a la 20.0,
  tomada del proyecto cuando se crea la instancia y fija una vez desplegada.
  Odoo 20.0 funciona con PostgreSQL 16 a 18; de la 16.0 a la 19.0, con 14 a
  18; de la 13.0 a la 15.0, con 12 hasta 16 o 17; 11.0 y 12.0, con 12 a 13; de
  la 8.0 a la 10.0, solo con 12.
- **Durmiendo** (plan SaaS Free): en Free lo que se suspende tras unos 30
  minutos sin tráfico para ahorrar recursos es su panel, no sus
  instancias. Se despierta con la siguiente petición (la primera después de
  dormir suele tardar unos segundos). Las instancias que despliegue siguen
  funcionando.

!!! info "IncubaCloud SaaS"
    Su panel se sirve a través de una CDN, que limita una sola petición a
    **100 MB** y a **100 segundos** hasta el primer byte. Sus instancias no
    pasan por ella: su tráfico va directo a su servidor. Vea
    [Límites del servicio](../reference/limits.md).

## Ciclo de vida { #lifecycle }

```
deploy → running → rebuild → running → ... → archive or delete
```

En producción, una reconstrucción prepara la imagen y actualiza los
módulos mientras Odoo sigue respondiendo; al final Odoo se reinicia con la
imagen nueva, con un corte que suele durar unos segundos. Un staging o una vista previa sigue respondiendo mientras se
actualizan sus módulos, con un corte de unos segundos cuando su Odoo se
reinicia sin acciones planificadas y otro al terminar.

## Una acción a la vez { #one-action-at-a-time }

Una instancia ejecuta **una acción a la vez**: desplegar, reconstruir,
reiniciar, copia de seguridad, restauración y las demás. Si pulsa un botón
mientras otra acción está en curso, la nueva no se rechaza: **espera en la cola
de la instancia** y empieza sola cuando termina la que va delante, en el orden
en que se pidieron.

- El panel le dice cuál: *Iniciado: Reconstruir instancia* o *En cola detrás de Desplegar
  instancia*.
- **Actividad reciente** lista una acción en espera como *En cola · N por delante*:
  cuántas acciones empiezan antes que ella.
- *En cola · esperando hueco (root.user 1/1)* significa que no se
  ejecuta nada en la instancia, pero el panel ya ejecuta tantas acciones como
  puede a la vez (aquí una de una). Empieza en cuanto termina una de ellas.
- *En ejecución · en el servidor, reconecta a las 12:03:05* significa que un paso
  largo, como construir la imagen de una reconstrucción, continúa en el
  servidor mientras el panel se aparta y vuelve a por él a esa hora. No hay
  nada que hacer: la acción está en marcha, y **Cancelar** aún la detiene.
- ¿Ha cambiado de idea? Una acción en espera aún no ha empezado, así que
  **Cancelar** la saca de la cola al instante y no pasa nada en el servidor.
- Pedir dos veces lo mismo mientras espera (dos reinicios, la misma copia de
  seguridad) no la encola dos veces. Una cola admite cinco acciones como
  máximo.

!!! warning "Tras un fallo, la cola le espera"
    Cuando falla un despliegue, una reconstrucción, una restauración o un
    borrado, lo que está en cola detrás no empieza: un reinicio tras un
    despliegue roto solo volvería a fallar. Las acciones en espera muestran
    **Acción requerida**, que lleva a la alerta del fallo; la alerta nombra la
    instancia y las acciones que retiene. **Reintente** la acción fallida
    (cuando tenga éxito, la cola avanza) o pulse **Descartar y continuar** en
    la alerta, que antes le dice qué supone continuar, para que la cola siga
    tal cual. Con la
    **Reconstrucción automática al hacer push**, una reconstrucción fallida no
    detiene el siguiente push: al hacer push de la corrección se reconstruye la
    instancia, y cuando esa reconstrucción tiene éxito la alerta se cierra sola.

Eliminar una instancia no espera a las acciones en cola: se cancelan, y el
borrado empieza en cuanto termina la acción que se está ejecutando.

Toda acción tiene un registro. Pulse en ella en **Actividad reciente** (o en
**Ver toda la actividad**) para abrir su registro en una pestaña nueva; un
botón nunca abre una por sí solo.

## Dar de baja una instancia { #ending-an-instance }

Ambos finales eliminan del host los contenedores, la base de datos y los
archivos. Se diferencian en lo que ocurre con las **copias de seguridad**.

!!! warning "Eliminar destruye también las copias"
    Las copias de una instancia pertenecen a esa instancia. **Eliminar
    completamente** las vacía antes de que bajen los contenedores: no hay
    opción de conservarlas ni nada de lo que restaurar después. Si puede
    necesitar los datos más adelante, archive en su lugar, o
    [descargue antes una copia](../backups/restore.md).

    Como no se puede deshacer, el panel le pide que escriba el nombre de la
    instancia.

**Archivar** conserva una copia restaurable. En ese momento se hace una copia
completa nueva (no la última nocturna, para no perder nada desde entonces) y
se depura todo lo anterior, de modo que queda exactamente una copia. La
instancia pasa a la pestaña **Archivadas** de su proyecto, donde puede ver el
tamaño de esa copia y cuándo se verificó por última vez.

Desde ahí puede:

- **Revivirla**: desplegarla de nuevo, en el host original o en otro, y
  restaurar la copia en ella.
- **Eliminarla**: lo que destruye también la copia, y de nuevo pide el nombre.

Una instancia archivada mantiene reservado su nombre dentro del proyecto: crear
una instancia nueva con ese nombre se rechaza, porque calcularía la misma ruta
de copias y escribiría en la copia que se conserva.

!!! note "Archivar sin destino de copias"
    Una instancia sin destino de copias no tiene copia que conservar, así que
    archivarla conserva solo el registro. El panel lo dice y le pide que lo
    confirme por escrito.

## Tareas habituales { #common-tasks }

- [Desplegar su primera instancia](../getting-started/first-deploy.md)
- Reconstruir tras hacer push de cambios a su repositorio (Detalle de la instancia → Reconstruir)
- [Ver los registros](logs.md) (Detalle de la instancia → Registros). El registro de Odoo se guarda en un archivo por día y sobrevive a las reconstrucciones: elija un día, busque en todos los días a la vez o descargue uno
- [Entrar en su Odoo como uno de sus usuarios](#connect-as-user) (Detalle de la instancia → Conectar)
- Abrir una terminal en el contenedor (Detalle de la instancia → Terminal)
- [Dimensionar su memoria y su CPU](resources.md) (Detalle de la instancia → Más → Recursos), y lo que el panel deriva de ellas
- [Restaurar desde una copia de seguridad](../backups/restore.md)
- [Refrescar un staging con datos de producción](#refresh-from-production)
- [Exportar el proyecto para trabajar en local](#export-for-development) (Detalle de la instancia → Exportar)
- [Obtener una instancia de vista previa para cada pull request](#pull-request-previews)
- [Conservar un staging a punto de caducar](#stagings-expire-when-nobody-uses-them)
- [Añadir un dominio propio](#custom-domains-and-certificates) (Detalle de la instancia → Red → Dominios)

## Conectar como usuario { #connect-as-user }

**Conectar**, en la barra de la instancia, lista los usuarios internos de su
Odoo. Elija uno y el Odoo se abre en una pestaña nueva con la sesión de ese
usuario, sin su contraseña. En una instancia de producción hace falta el rol de
Desarrollador, y el de Administrador para entrar como un usuario con permisos
de administración en Odoo. Cada entrada queda en el registro de auditoría:
quién entró, cuándo y como qué usuario.

### Entrar como administrador { #entering-as-the-administrator }

Cuando el panel crea o carga la base de datos de una instancia, sustituye la
contraseña por defecto del administrador de Odoo por una al azar que nadie
conoce. Para que pueda poner la suya, cuando entra como administrador Odoo no
le pide la contraseña actual durante los 10 minutos siguientes, como si acabara
de escribirla. Es así cada vez que entra, con **Conectar** o, en IncubaCloud
SaaS, con **Entrar en su Odoo**, en la tarjeta de los primeros pasos, y también
con un enlace de inicio de sesión que pida el asistente o un agente conectado
por MCP.

Durante esos 10 minutos Odoo no pide la contraseña para:

- cambiar la contraseña, en las preferencias del usuario;
- en Odoo 20.0, cambiar la contraseña de cualquier usuario en **Ajustes →
  Usuarios**;
- crear o eliminar claves API;
- activar o desactivar la verificación en dos pasos, y añadir o quitar llaves
  de acceso;
- cerrar la sesión de los dispositivos del usuario.

Pasados los 10 minutos, vuelve a pedirla. Esto vale solo para el administrador
propio de Odoo: cuando entra como cualquier otro usuario, aunque tenga permisos
de administración, Odoo pide la contraseña de ese usuario como siempre.

!!! note "Instancias anteriores"
    - Una instancia cuyo último despliegue o reconstrucción es anterior a esta
      versión del panel lo recibe con su próxima reconstrucción.
    - Hasta Odoo 15.0, las preferencias piden siempre la contraseña actual:
      ponga la nueva en **Ajustes → Usuarios → Acción → Cambiar contraseña**.

## Dominios y certificados propios { #custom-domains-and-certificates }

**Detalle de la instancia → Red → Dominios** lista los nombres a los que
responde la instancia. Si lo deja vacío, la plataforma genera uno bajo el
dominio comodín del host. Cada fila tiene un destino de redirección opcional
(con *301* para una redirección permanente) y una opción de **Certificado**:

| Certificado | Qué ocurre |
|---|---|
| **Automático** (por defecto) | Lo decide el host. Si una CDN responde por el nombre *y* el certificado que tiene el host lo cubre, el host sirve ese; si no, lo pide a Let's Encrypt. Elíjalo salvo que tenga un motivo para no hacerlo. |
| **Let's Encrypt** | Pide siempre a Let's Encrypt, sea cual sea el host. El DNS del dominio debe apuntar directamente al host cuando se despliega. |
| **Certificado existente** | Sirve un certificado que ya está en el host: su certificado por defecto (Detalle del host → Traefik) o uno cargado a mano. Úselo para un comodín comprado o un certificado de su propia CA. |
| **Sin TLS** | Sin TLS para este nombre. El host sigue redirigiendo HTTP a HTTPS, así que en la práctica los visitantes reciben un certificado autofirmado. |

Los cambios surten efecto en el siguiente despliegue o reconstrucción. El
registro del despliegue dice, una línea por dominio, cómo obtuvo cada nombre su
certificado; para *Automático*, de qué modo decidió el host:

```
TLS for app.example.com: automatic → Let's Encrypt
```

!!! warning "Certificado existente necesita un certificado"
    Un despliegue que pide *Certificado existente* en un host que no tiene
    ninguno se detiene antes de tocar el host y nombra el dominio. Cargue
    primero el certificado; los pasos están en
    [RB-12](https://github.com/incubacloud/incubacloud/blob/19.0/docs/runbooks/RB-12-custom-domain-certificate.md).

!!! note "Certificado HTTPS pendiente"
    Tras un despliegue, una reconstrucción que añade un nombre o el traslado a
    otro host, el panel comprueba como lo haría un navegador cada nombre que
    obtiene su certificado de Let's Encrypt. Mientras se emite, la instancia
    muestra **Emitiendo el certificado HTTPS**; suele tardar menos de un
    minuto. Si a los tres minutos no ha llegado, la instancia muestra
    **Certificado HTTPS pendiente** y, si su dirección es el nombre que no lo
    tiene, la dirección no se ofrece como enlace. El panel lo comprueba cada 30
    minutos y lo vuelve a pedir por su cuenta, con pausas cada vez más largas,
    hasta una vez al día: no tiene que hacer nada. Si el nombre es un dominio
    suyo y el panel no pudo llegar a él, compruebe que su DNS apunta
    directamente al host.

## Refrescar desde producción { #refresh-from-production }

**Detalle de la instancia → Refrescar desde producción** sustituye la base de
datos y el filestore de un staging por una copia de la producción de su
proyecto, sin tocar el código propio del staging (repositorios y ramas). Es el
botón que pulsa cuando su copia de prueba se ha alejado de los datos reales.

Dos orígenes de datos:

- **Último backup** (recomendado): restaura la instantánea más reciente del
  destino de copias de la producción. Sin carga adicional sobre producción.
- **Volcado en vivo desde producción**: vuelca la base de datos de producción
  en el acto, de modo que obtiene los datos de este mismo momento. Cuesta un
  `pg_dump` sobre una base de datos en servicio, y es la única opción cuando
  la producción no tiene destino de copias configurado (el diálogo la elige
  entonces por usted).

La copia restaurada se neutraliza siempre: arranca con las acciones
planificadas y los servidores de correo saliente desactivados y con el aviso de
pruebas de Odoo visible, de modo que un staging con los datos de producción
nunca factura, reclama pagos ni escribe a sus clientes reales. Lo mismo vale
para toda base de datos que llega a un staging, por el camino que sea: un
clon, un refresco o una restauración desde **Importar**. Para probar un cron o
un flujo de correo, vuelva a activar esa acción planificada o ese servidor de
correo en el Odoo del staging después de la copia. Una reconstrucción que actualiza los
módulos de un staging o una vista previa neutralizados los neutraliza de nuevo
después, y su correo vuelve al receptor de correo del staging: la
actualización vuelve a activar las acciones planificadas que traen sus
módulos. Una base de datos sin el aviso de pruebas de Odoo se deja como está.

El refresco se ejecuta como dos tareas (una descarga en producción, una
restauración en el staging) que puede seguir en la línea de tiempo de
actividad. Si falla la descarga, la restauración no empieza y el staging queda
intacto. El refresco actualiza los módulos al código del staging antes de
empezar, salvo que **Auto-actualizar módulos al reconstruir** esté
desactivado; si esa actualización falla, el staging queda parado y la tarea lo
dice.

Clonar una producción a un staging nuevo (**Proyecto → Clonar a staging**)
aplica la misma neutralización y hace siempre un volcado en vivo: una
producción creada hoy no tiene copia que tomar hasta su primera ejecución
nocturna.

## Exportar para desarrollo { #export-for-development }

**Exportar** (el icono de descarga de la barra de la instancia, para el rol de
`desarrollador` o superior) empaqueta el proyecto de la instancia como una
carpeta que puede arrancar en su propio ordenador, para trabajar en su código o
reproducir un problema con la misma configuración. No toca la instancia.

La exportación se ejecuta como un trabajo **Exportar para desarrollo**. Cuando
termina en verde, le aparece **Descargar** en **Actividad reciente**, y obtiene
`<instancia>-export.tar.gz`.

Qué lleva:

- La configuración del proyecto: los archivos de compose,
  `.copier-answers.yml`, `repos.yaml`, `addons.yaml`, las dependencias de pip y
  apt, el Dockerfile y la configuración de Odoo.
- `docker-compose.yml` apuntando a `devel.yaml`, la pila de desarrollo, con sus
  propias contraseñas de desarrollo.
- Un `DEVELOPMENT.md` con los pasos de más abajo.

Qué deja fuera:

- **Secretos**: todos los archivos env, las claves SSH, los tokens de acceso de
  las URL de los repositorios, las opciones de la configuración de Odoo cuyo
  nombre habla de contraseña, token o clave, y los ajustes de copias y de
  relé de correo de las respuestas del proyecto.
- **Repositorios e historial**: ningún `.git`, ni ninguno de los repositorios
  que la instancia descarga en `odoo/custom/src`: `repos.yaml` los lista y los
  clona usted.
- **Datos y registros**: la base de datos, el filestore, los volcados y los
  registros de la instancia. Tampoco se incluyen los límites de recursos que la
  plataforma aplica a la instancia.

Para arrancarla, descomprímala y siga `DEVELOPMENT.md`, que necesita Docker con
Compose, `invoke`, `copier` y `pre-commit`:

```sh
invoke develop          # git init, docker-compose.yml -> devel.yaml
invoke git-aggregate    # clona los repositorios de repos.yaml
invoke img-build --pull
invoke resetdb          # una base `devel` nueva
invoke start
```

Odoo responde en `http://localhost:<versión mayor de Odoo>069`, por ejemplo
19069 para Odoo 19. Un repositorio que necesite token no lo lleva en la copia:
ponga en `odoo/custom/ssh/` una clave SSH con acceso y cambie el remoto a SSH, o
añada un token suyo a la URL.

Para trabajar con los datos de la instancia en lugar de una base vacía, descargue
una copia neutralizada ([Copias de seguridad](../backups/restore.md#download-a-backup)
→ **Descargar** → **Dump neutralizado de la base de datos**), guárdela en la
carpeta como `backup.zip` y cárguela sobre `devel` con el comando que da
`DEVELOPMENT.md`.

## Actualización automática { #auto-update }

Si hace push de commits a un repositorio conectado, estos ajustes controlan lo
que ocurre:

- **Reconstrucción automática al hacer push**: lanza una reconstrucción
  automáticamente cuando llegan commits a la rama conectada. Desactivada por
  defecto.
- **Auto-actualizar módulos al reconstruir**: durante la reconstrucción,
  ejecuta `click-odoo-update` para actualizar solo los módulos cuyo checksum
  cambió. Activada por defecto. Desactivada, la reconstrucción tampoco hace
  prueba de arranque.
- **Probar la imagen nueva antes de aplicarla**: la prueba de arranque de
  abajo. Activada por defecto.

Están en `Detalle de la instancia → Más → Reconstrucción`.

La **Reconstrucción automática al hacer push** actúa sobre las notificaciones
de push de GitHub, que llegan al panel a través de la
[GitHub App](../projects/index.md#private-repositories), y sobre los
[webhooks de GitLab](../projects/gitlab.md#rebuild-on-push-webhooks), por lo
que el panel debe ser accesible desde internet.

!!! info "IncubaCloud SaaS"
    En el plan Free el panel se duerme tras 30 minutos sin uso, y
    una notificación de push de GitHub o de GitLab que llega mientras duerme
    solo lo despierta: no se actúa sobre el push. Reconstruir al hacer push
    requiere un plan de pago, cuyo panel nunca se duerme; en Free,
    reconstruya a mano.

### La prueba de arranque { #the-boot-test }

Antes de que una reconstrucción ponga en servicio su imagen nueva, copia la
base de datos de la instancia, arranca la imagen nueva sobre la copia y
actualiza los módulos de la copia. Si eso falla, la reconstrucción se detiene y
la instancia conserva su imagen anterior y su base de datos tal como estaban.

La copia va a un volumen de Docker en el disco del servidor, y se hace de una
de dos maneras. Cuando los volúmenes de Docker viven en un sistema de archivos
que puede clonar archivos (XFS con `reflink=1`, o Btrfs), la copia es un clon
instantáneo dentro de una copia base: tarda segundos y no ocupa espacio al
hacerse, sea cual sea el tamaño de la base de datos. En cualquier otro sitio,
por ejemplo ext4, es una copia completa hecha con `pg_basebackup`, que
necesita el espacio y el tiempo. El registro de la tarea dice cuál se ejecutó
y por qué:

```text
boot test: copy mode reflink: Docker's disk cloned the database's PG_VERSION
into the copy's volume
```

Si el clon falla en cualquier punto, la reconstrucción hace la copia completa
en su lugar y el registro dice qué falló: el clon nunca hace fallar una
reconstrucción que la copia completa pasaría. PostgreSQL 9.6 hace siempre la
copia completa. El clon necesita PostgreSQL 10 o posterior con
`max_replication_slots` por encima de 0 y `wal_level` en `replica` o superior,
que son los valores por defecto.

El parámetro de sistema `incubacloud.boot_test_copy` (Ajustes → Técnico
→ Parámetros del sistema, en modo desarrollador) elige la copia. `auto`, el
valor por defecto, clona donde puede; `full` hace siempre la copia completa.

Antes de copiar, la reconstrucción mide la base de datos y el espacio libre
del disco de Docker, y el registro de la tarea dice lo que encontró, por
ejemplo, en una copia completa:

```text
boot test: the database takes 50.0 GiB, Docker's disk has 100.0 GiB free and
the test needs 60.0 GiB; the copy should take about 6 min, and the test has
69 min
```

- **Disco.** Una copia completa necesita el tamaño de la base de datos, una
  décima parte más para lo que escribe la actualización (`tamaño × 1,1`) y
  5 GiB libres para las demás instancias del servidor. Un clon necesita
  `tamaño × 0,2 + 5 GiB`: comparte sus bloques con producción y crece con lo
  que se reescribe mientras corre la prueba, que son sobre todo las propias
  escrituras de producción (copy-on-write). Con menos espacio libre, la
  reconstrucción se detiene antes de copiar nada, dice cuánto falta y no
  cambia nada. Mientras la imagen nueva arranca sobre un clon, la
  reconstrucción lee el espacio libre de Docker cada 5 segundos y detiene la
  prueba si baja de los 5 GiB, de modo que una producción con mucha actividad
  no pueda llenar el disco.
- **Tiempo.** Un clon tarda segundos. Para una copia completa la estimación
  supone 150 MB/s; un servidor con disco local suele copiar a más o menos el
  doble, y el registro da la velocidad real cuando termina la copia. En ext4,
  cuente unos 30 minutos por cada 500 GB. La prueba dispone de una hora más la
  copia a 100 MB/s, y de seis horas como máximo: pasado eso, la reconstrucción
  se detiene antes de copiar y lo dice.

Para una base de datos demasiado grande para copiarla en un tiempo razonable
en un servidor sin clones, desactive **Probar la imagen nueva antes de
aplicarla**. La reconstrucción aplica entonces la imagen nueva y la
actualización de módulos directamente a la instancia, lo dice primero en su
resultado y deja un aviso en Alertas. Vuelva a activarla y la siguiente
reconstrucción que pase la prueba borra el aviso.

### Si falla la actualización de los módulos { #if-the-module-update-fails }

En una instancia de producción, cuando pasa la prueba de arranque, la
reconstrucción actualiza los módulos de su propia base de datos mientras sigue
sirviendo la versión anterior, y al final reinicia Odoo con la nueva. Esa
actualización aún puede fallar, por ejemplo porque alguien estaba usando una
tabla que tenía que cambiar.

La reconstrucción se detiene entonces y no reinicia Odoo. Los módulos
actualizados antes del fallo se quedan actualizados, así que la versión anterior
sigue sobre una base de datos que puede haber quedado a medio actualizar, y
algunas pantallas pueden dar errores. Nada vuelve atrás solo. El registro de la
tarea dice qué hacer:

- **Si la paró un bloqueo o una interrupción**, reconstruya otra vez.
- **Si el fallo es del código**, suba el arreglo y reconstruya. La prueba de
  arranque lo prueba en una copia de la base de datos tal como quedó.
- **Para volver atrás**, revierta el código y reconstruya. Cuando esa
  reconstrucción pase, restaure la instancia a antes de la actualización: al
  minuto que da el registro con la
  [recuperación continua](../backups/any-minute.md#restore-to-a-moment), o si no,
  desde [su última copia anterior](../backups/restore.md#restore-in-place). El
  registro da ese minuto en UTC y el panel usa su hora local: conviértalo antes.
  Se pierde lo escrito después.

Si el servidor se cayó durante la actualización, las acciones planificadas de la
instancia siguen en pausa hasta la siguiente reconstrucción.

!!! tip "Cambie los campos en dos pasos"
    La versión anterior sirve hasta el reinicio. Si la nueva borra o renombra un
    campo, la anterior puede dar errores desde que cambia la base de datos hasta
    entonces. Para evitarlo, primero añada y después borre: una versión añade el
    campo nuevo y deja de usar el viejo, y la siguiente lo borra.

## Vistas previas de pull requests { #pull-request-previews }

Un proyecto puede crear un staging desechable para cada pull request, de modo
que se pueda ver un cambio en funcionamiento, con datos reales, antes de
fusionarlo. Está **desactivado por defecto**; actívelo en **Proyecto →
Configuración → Instancias de vista previa para pull requests y merge
requests**. Los merge requests de GitLab reciben vistas previas del mismo
modo: vea [Vistas previas de merge requests](../projects/gitlab.md#merge-request-previews).

Con ello activado, abrir (o reabrir) un pull request en un repositorio que
sigue una de las instancias de **producción** del proyecto hace lo siguiente,
sin que nadie pulse nada:

1. Se crea un staging llamado `pr-<número>` en el **mismo host** que esa
   producción, siguiendo la rama del pull request.
2. Recibe una copia de los datos de la producción tal como están en ese
   momento (un volcado en vivo, así que funciona incluso antes de la primera
   copia de seguridad), **neutralizada** exactamente como en
   [Refrescar desde producción](#refresh-from-production): acciones
   planificadas y servidores de correo saliente desactivados, con el aviso de
   pruebas visible.
3. Obtiene una dirección propia bajo el dominio comodín del host
   (`<proyecto>-pr-<número>.<dominio del host>`), y el panel comenta ese
   enlace en el pull request cuando la vista previa está en marcha.
4. Cada nuevo push al pull request la reconstruye.
5. Cerrar o fusionar el pull request la elimina, comentario incluido.

Lo que conviene saber antes de activarlo:

- Una vista previa es una copia completa de los datos de producción en su host
  mientras el pull request siga abierto. Cualquiera que pueda llegar a su
  dirección e iniciar sesión ve esos datos.
- Necesita la [GitHub App](../getting-started/first-project.md) conectada al
  repositorio: el webhook que anuncia el pull request y el comentario pasan
  ambos por ella.
- Una instancia de producción que fija el repositorio a un commit concreto no
  recibe vistas previas para él: una fijación dice «esta instancia no se mueve
  con la rama».
- Si no se puede crear una vista previa, el pull request recibe un comentario
  que dice por qué y la instancia de producción una alerta. Corrija la causa y
  cierre y reabra después el pull request para intentarlo de nuevo.
- Los módulos de la copia se actualizan al código del pull request antes de
  arrancar. Si esa actualización falla, la vista previa queda parada y el
  comentario dice que no se pudo actualizar; haga push de una corrección a la
  rama y su reconstrucción la levanta. Si la actualización nunca terminó (se
  cortó la conexión con el servidor o se agotó el tiempo), puede seguir en
  marcha: un push solo reconstruye la vista previa cuando se ha descartado la
  alerta de la restauración.
- El panel actúa sobre los pull requests de una instalación de su GitHub App,
  la de **Configuración → GitHub**. Si la App también está instalada en otra
  cuenta, un pull request allí no recibe vista previa: la producción que se
  habría copiado recibe en su lugar una alerta que nombra la cuenta. Elegir esa
  instalación lo resuelve, o descarte la alerta.

## Los stagings caducan cuando nadie los usa { #stagings-expire-when-nobody-uses-them }

Un staging que nadie ha tocado en **90 días** se elimina automáticamente. Las
instancias de producción nunca se ven afectadas.

El reloj mide el *uso*, no la edad: un staging que alguien abre cada semana no
caduca nunca, por antiguo que sea. Dos cosas lo ponen a cero:

- **Usted hizo algo con él desde el panel**: lo desplegó, reconstruyó,
  reinició, restauró, refrescó, se conectó como usuario o abrió una terminal
  en él.
- **Alguien inició sesión en su Odoo.** El panel lee el último inicio de
  sesión de la propia base de datos del staging una vez al día.

Dos cosas deliberadamente **no** cuentan. Las reconstrucciones provocadas por
un push son código que llega, no una persona mirándolo. Y las sondas de salud
que se ejecutan cada pocos minutos son la plataforma vigilando, no usted.

!!! danger "Un staging no tiene copia a la que volver"
    La eliminación quita los contenedores, la base de datos y los archivos. A
    diferencia de [archivar](#ending-an-instance), no conserva ninguna copia,
    así que lo que solo estuviera en ese staging desaparece. Si contiene algo
    que quiere, descargue una copia antes del plazo.

### Lo que ve antes de que ocurra { #what-you-see-before-it-happens }

Recibe dos avisos, y el segundo le llega sean cuales sean sus preferencias de
notificación:

| Cuándo | Qué ocurre |
|---|---|
| 14 días antes | Un aviso, y una insignia ámbar **Caduca en N días** en la instancia |
| 3 días antes | Un segundo aviso, crítico; la insignia se pone roja |
| El día | Eliminado |

La insignia aparece junto al nombre de la instancia en la barra lateral del
proyecto y en la propia cabecera de la instancia, desde el primer aviso.

### Cómo evitarlo { #how-to-stop-it }

- **Úselo.** Cualquier cosa de la lista de arriba reinicia los 90 días.
- **Pulse Conservar** en la insignia de la cabecera de la instancia. Un clic,
  el mismo efecto.
- **Márquelo como permanente**: *Detalle de la instancia → General → No purgar
  nunca automáticamente*. Para los que deben quedarse pase lo que pase: un
  entorno de QA en el que nadie entra durante meses sigue sin ser desechable.

!!! note "Nunca se elimina nada el día en que la función lo detecta"
    Cada paso espera al anterior, y la eliminación espera al menos un día tras
    el último aviso. Una plataforma que estuvo caída un mes vuelve y *avisa*; no
    puede avisar y eliminar en la misma pasada.

Las [vistas previas de pull requests](#pull-request-previews) siguen la misma
regla, además de eliminarse cuando se cierra su pull request.

Los administradores pueden cambiar los 90 días, o desactivar todo esto, en
**Configuración → Instancias → Purga automática de stagings**.

## Correo en staging { #email-on-staging }

Un staging nunca escribe a nadie. Todo lo que envía (restablecimientos de
contraseña, confirmaciones de pedido, invitaciones) lo recoge un servidor de
correo que se ejecuta a su lado y no va más allá. Eso es lo que hace seguro
restaurar una copia de producción y moverse por ella: los clientes de esa copia
son reales, y ninguno recibirá nada de usted.

Vea cómo un staging copia de producción recoge todos los correos que envía:
[véalo en 90 segundos](https://youtu.be/jcaXDk8nkns).

Abra **Detalle de la instancia → Correos** para leer lo recogido. La lista
muestra cuándo llegó cada mensaje, para quién era y qué decía; abra uno para ver
el HTML tal como lo habría visto el destinatario, la alternativa en texto plano
y lo que llevaba adjunto.

!!! warning "El buzón es temporal"
    El receptor lo guarda todo en memoria. Reiniciar la instancia (una
    reconstrucción, una actualización, una parada y arranque) lo vacía. Si un
    mensaje importa, léalo antes de reiniciar.

**Vaciar buzón** lo vacía a propósito, que es la forma de hacer legible el
«ahora mire qué envía este botón».

Producción es lo contrario: su correo es real y sale del servidor. No tiene
pestaña Correos, y el relé SMTP que configure en *Correo electrónico* es el que
entregará de verdad: vea [Relé de correo](mail-relay.md), que cubre Microsoft
365 con OAuth2 y **Enviar correo de prueba**.

## A qué puede llegar un staging en internet { #what-a-staging-can-reach-on-the-internet }

Un staging es una copia de producción con la que la gente trastea, así que
importa con qué puede comunicarse. Solo llega a los nombres de host de su
propia lista; todo lo demás se rechaza en la red, antes de que Odoo lo vea. Eso
es lo que impide que un staging llame a una pasarela de pago, a una
administración tributaria o al webhook de un cliente mientras alguien prueba
cosas en él.

Abra **Detalle de la instancia → Más → Lista blanca** para ver y editar la
lista. Un staging nuevo empieza con lo que publica su host, así que en el caso
habitual no hay nada que decidir. Añada el nombre de host de cualquier API que
el código en pruebas necesite de verdad, escrito sin adornos,
`api.example.com`, sin `https://`, sin puerto y sin ruta.

!!! note "Hace falta una reconstrucción"
    La lista forma parte de la configuración de la instancia, no es un ajuste
    en vivo. **Guardar** la registra y la instancia muestra *Cambios sin
    desplegar*; se aplica en la siguiente **Reconstrucción**.

Vaciar la lista no abre el staging: vuelve a la lista compartida de su host, que
es lo que usaban todos los stagings antes de que esto existiera.

Producción no tiene esa lista. Una instancia de producción es suya, la
plataforma no filtra su tráfico y la pestaña está ausente en lugar de vacía.

## La página de información del sitio web de Odoo está bloqueada { #odoos-website-info-page-is-blocked }

Odoo muestra a cualquiera la lista de aplicaciones instaladas y su versión
exacta en `/website/info` (también `/es/website/info` y los demás idiomas). Eso
dice a un extraño qué fallos conocidos probar, así que el proxy de todos los
hosts la rechaza en todas las instancias con un `403 Forbidden`, antes de que la
petición llegue a Odoo. Sus propios usuarios con sesión iniciada también pierden
la página: el proxy no sabe quién ha iniciado sesión.

Para dejar que cualquiera la abra en una instancia, active **Permitir la página
pública de información del sitio web de Odoo** en `Detalle de la instancia →
Red` y reconstruya la instancia. Está desactivada en todas las instancias, y un
staging clonado de producción empieza con ella desactivada. Mientras la
instancia está parada o dormida, la página sigue bloqueada.

## Véase también { #see-also }

- [Hosts](../hosts/index.md): dónde se ejecutan las instancias.
- [Copias de seguridad](../backups/index.md): cómo mantener sus datos a salvo.

---
translates: 89c37bc20c8a
---
# Restaurar una copia de seguridad { #restore-a-backup }

Tres modalidades:

- **Descargar exacta**: base de datos completa con los usuarios, crons,
  servidores de correo y credenciales originales. Para recuperación forense.
- **Descargar neutralizada**: los mismos datos, pero con los crons apagados,
  los servidores de correo archivados, las credenciales de los servidores de
  correo y de los proveedores de pago vacías y una cinta roja encima. Pensada
  para un portátil de desarrollo.
- **Restaurar en el sitio**: sustituye la base de datos en servicio de una
  instancia por la copia elegida. Sirve para deshacer una actualización mala.

## Elija el modo adecuado { #pick-the-right-mode }

Si lleva datos a desarrollo o a staging, **descargue neutralizada**.
Si revierte producción tras una versión rota, **restaure en el sitio**.
Si necesita una copia forense con las credenciales y los crons originales,
**descargue exacta**.

## Descargar una copia { #download-a-backup }

1. Abra la instancia y vaya a **Copias de seguridad**. Verá una lista
   cronológica de las copias disponibles en su destino de copias.
2. Elija una copia y pulse **Descargar**.
3. Elija **Exacta** o **Neutralizada**.
4. La tarea se inicia y muestra una barra de progreso.
5. Cuando esté lista, pulse el enlace de descarga. Obtiene un ZIP estándar
   (`dump.sql + filestore/`), el mismo en toda versión de Odoo de la 8.0 a la
   20.0, restaurable en cualquier Odoo de la misma versión.

La **Neutralizada** lleva también los archivos, incluidos los de una
producción.

El enlace vale dos horas; después, vuelva a pedir la copia. Una copia grande, o
cualquier copia si el panel corre en Odoo.sh, sale directamente del servidor de
la instancia, bajo el propio dominio de la instancia, cuando la instancia tiene
un dominio con certificado; sin él, la guarda el panel si cabe. El navegador
muestra su nombre, su tamaño y el avance, y puede pausarla y reanudarla. La
dirección a la que va el navegador funciona sin iniciar sesión, para quien la
tenga, hasta que pasan las dos horas: no la comparta. **Configuración → General
→ Descarga de copias** elige de dónde sale.

## Restaurar en el sitio { #restore-in-place }

1. Abra la instancia y vaya a **Copias de seguridad**.
2. Elija la copia que quiere restaurar.
3. Pulse **Restaurar**.
4. Escriba el nombre de la instancia para confirmar. Antes de restaurar, el panel
   hace una copia del estado actual.
5. Espere a que termine la restauración. La instancia suele estar fuera de
   servicio unos minutos mientras se sustituye la base de datos; una base
   grande tarda más. Cuando la tarea termina en verde, vuelve a estar en línea
   con los datos más antiguos.

Si hay una copia de la instancia en marcha, la restauración se detiene sin
tocar la base de datos y la tarea lo dice: láncela de nuevo cuando termine la
copia. Si la copia elegida no trae la base de datos completa, la restauración
también se detiene sin tocarla: inicie la instancia y restaure la de otra fecha.

La copia diaria no empieza mientras hay una restauración en marcha, sea de una
de estas copias, de un ZIP o de un enlace: espera, y se hace cuando la
restauración termina. Si la restauración falla o se detiene a medias, puede
retrasarse unas horas. Vale para cada instancia desde su siguiente despliegue o
reconstrucción.

Antes de que arranque Odoo, la base de datos restaurada tiene sus módulos
actualizados al código que ejecuta ahora la instancia, como hace una
reconstrucción (salvo que **Auto-actualizar módulos al reconstruir** esté
desactivado); el registro de la tarea nombra las ramas y los commits fijados.
Una restauración no cambia el código: para deshacer un despliegue, revierta
primero su código, o su migración se ejecutará de nuevo sobre la base de datos
restaurada. Si la actualización falla, Odoo se queda parado y la tarea dice qué
módulo falló: corríjalo, descarte la alerta de la tarea y reconstruya la
instancia.

!!! warning "La restauración en el sitio es destructiva"
    La base de datos actual se sustituye por la copia. Todo lo creado o
    modificado después de la marca de tiempo de esa copia se pierde.

## Restaurar desde un ZIP externo { #restore-from-an-external-zip }

Una copia que no salió de aquí (una exportación de su proveedor anterior, un
volcado que le envió un compañero) se puede restaurar del mismo modo. Hay tres
vías, y la adecuada depende de dónde esté el archivo y de su tamaño.

En un staging, la base de datos restaurada se neutraliza siempre, sea cual sea
la vía: acciones planificadas y servidores de correo saliente apagados, y el
aviso de pruebas de Odoo visible, de modo que una copia de producción nunca
factura ni escribe a sus clientes reales. En una producción se restaura tal
como la trae el ZIP. Si la neutralización de una copia falla en un staging,
volver a restaurar el mismo ZIP fallará igual: descargue la copia neutralizada
en el origen, o impórtela en una producción.

Antes de parar Odoo, la tarea lee el archivo entero y comprueba que se puede
cargar: que no está cortado ni dañado, y que `dump.sql` está en su raíz y
contiene una base de datos de Odoo. Si no se puede cargar, la tarea termina en
rojo y dice por qué, y la instancia sigue con la base de datos que tenía. Ahí se
rechazan también un archivo de `pg_dump` en su formato propio (un `.dump`), que
hay que [convertir en un ZIP](#bring-an-odoo-you-run-elsewhere); una base de
datos que viene de PostgreSQL 18 o posterior cuando la instancia usa una versión
anterior; y una copia que incluye órdenes para crear su propia base de datos
(`pg_dump --create`), porque aquí la crea IncubaCloud: hágala de nuevo sin esa
opción.

Después de la carga, la tarea comprueba que la base de datos ha entrado entera.
Si algo no se pudo cargar, la restauración falla, no se conserva nada de ella y
la tarea dice qué falló. Solo se deja pasar lo que no cambia nada en la base de
datos: dueños y permisos de usuarios que solo existen en el servidor de origen,
ajustes de la propia carga, comentarios, órdenes de borrar algo que no existe y
lo que ya tiene toda base de datos nueva.

### Desde su navegador { #from-your-browser }

Abra la instancia → **Restaurar base de datos** → **A través de su navegador**,
y elija el ZIP. No hay nada que instalar: el archivo se envía en trozos, de
modo que no está limitado por el tamaño que puede llevar una sola petición, y
un trozo que falla se reenvía solo. Una cifra de progreso le dice por dónde va.

El techo aquí es el disco, no la red: el archivo espera en el propio
almacenamiento del panel hasta que se envía al host. 2 GB por defecto; su
administrador puede subirlo.

### Desde su ordenador, sin límite de tamaño { #from-your-computer-without-a-size-limit }

Para una base de datos de 20 GB, o cuando prefiera no enviarla a través del
panel, use **Por SSH**. No necesita una cuenta en la máquina ni tener una clave
propia:

1. Pulse **Deme una clave de subida**. Generamos un par de claves, instalamos
   la mitad pública en el host y le mostramos la mitad privada **una sola vez**.
2. Copie el comando que se muestra, ponga el nombre de su archivo en lugar de
   `<su-copia.zip>` y ejecútelo. Escribe la clave con permisos privados, envía
   su archivo como `restore.zip` y quita después la clave.
3. Pulse **Comprobar qué llegó**. El host informa del nombre, el tamaño y el
   SHA-256 del archivo que recibió realmente: compruebe que es el suyo.
4. Pulse **Importar**.

La clave solo puede escribir en un directorio del host, no puede abrir una
terminal y deja de aceptarse pasadas doce horas, se acuerde o no alguien de
quitarla. La restauración la quita en cuanto empieza.

!!! note "Windows"
    El comando usa `rsync`, que Windows no incluye. En Windows use la vía del
    navegador, o **Desde un enlace** más abajo.

### Desde un enlace { #from-a-link }

Si la copia ya está en algún sitio accesible (la URL de descarga de su
proveedor anterior, un servidor FTP o SFTP, un enlace prefirmado de un
almacenamiento de objetos), use **Desde un enlace** y pegue la dirección. El
propio host la descarga, así que nada pasa por su conexión ni por el panel, y
no hay límite de tamaño. Se aceptan `https://`, `sftp://` y `ftp://`, y también
funciona un enlace que lleve usuario y contraseña; la contraseña se guarda
cifrada y no se vuelve a mostrar. Un enlace `ftp://` viaja sin cifrar, con su
contraseña y la copia: use `sftp://` o `https://` si el servidor los ofrece.

### Traiga un Odoo que ejecuta en otro sitio { #bring-an-odoo-you-run-elsewhere }

Para llevar los datos de un Odoo instalado en otro lugar (una instalación por
paquetes, un contenedor, otro proveedor) a una **nueva instancia de
producción**:

1. **Compruebe las tres cosas que necesita una restauración.**
    - **La misma serie de Odoo** que la base de datos: una base de datos de
      otra versión hay que actualizarla antes.
    - **Todos los módulos que tiene instalados la base de datos**, disponibles
      para la instancia: ponga en el proyecto los repositorios que los traen
      ([qué módulos aporta un repositorio](../projects/index.md#which-modules-a-repository-brings)).
    - **PostgreSQL** de la versión mayor del origen o de una más reciente,
      elegida en la sección **Base de datos** del formulario de instancia
      nueva (en una instancia guardada como borrador, su pestaña **Base de
      datos**, bajo **Más**).
2. **Haga el ZIP** en el origen.

    === "Con el gestor de bases de datos de Odoo"

        Abra `/web/database/manager`, haga **Backup** de la base de datos con el
        formato **zip** (el otro deja fuera el filestore). Para bases de datos
        pequeñas: la descarga pasa por el servidor web de Odoo.

    === "A mano, en el servidor de origen"

        ```bash
        mkdir odoo-export && cd odoo-export
        pg_dump --no-owner --format=plain --dbname=<database> > dump.sql
        cp -r <data_dir>/filestore/<database> filestore
        zip -r ../odoo-export.zip dump.sql filestore
        ```

        `<data_dir>` es el `data_dir` de la configuración de Odoo del origen
        (`~/.local/share/Odoo` del usuario con el que se ejecuta Odoo, si no
        está fijado). Ejecute `pg_dump` con el cliente del PostgreSQL del
        servidor de origen.

    === "A partir de un .dump de pg_dump"

        ```bash
        mkdir odoo-export && cd odoo-export
        pg_restore --no-owner --file=dump.sql <su-copia.dump>
        cp -r <data_dir>/filestore/<database> filestore
        zip -r ../odoo-export.zip dump.sql filestore
        ```

        Ejecute el `pg_restore` de la versión de PostgreSQL que creó el archivo,
        o de una posterior. Un `.dump` no trae los adjuntos: sin la carpeta
        `filestore` del Odoo de origen, la instancia se queda sin imágenes ni
        documentos.

    En todos los casos, `unzip -l` muestra `dump.sql` y `filestore/…` en la raíz
    del archivo, no dentro de otra carpeta.

3. **Cree la instancia**: una instancia de producción en un proyecto con esos
   repositorios y un [destino de copias](index.md#backup-destinations).
   **Despliéguela**: arranca con una base de datos vacía, que la restauración
   sustituye.
4. **Restaurar base de datos**, por una de las tres vías de arriba. En un panel
   o un host al que solo llega su red, use el navegador o SSH: un enlace solo se
   descarga desde internet.

La tarea detiene Odoo, sustituye la base de datos y el filestore, instala el
módulo de inicio de sesión del panel si falta y vuelve a arrancar Odoo. El
archivo se carga como una **copia**: la base de datos recibe un identificador
único nuevo y un secreto nuevo, de modo que no se hace pasar por la base de
datos de origen.

!!! warning "No se apaga nada"
    Los datos vuelven como estaban: acciones planificadas, servidores de correo
    saliente, usuarios. Si la instalación de origen sigue funcionando, ambas
    envían ahora correo y ejecutan las mismas acciones planificadas. Detenga
    antes el origen, o apáguelas en uno de los dos lados.

Antes de que arranque Odoo, los módulos cuyo código difiere de lo que la base
de datos ejecutó por última vez se actualizan al código de la instancia, como
hace una reconstrucción, salvo que **Auto-actualizar módulos al reconstruir**
esté desactivado. Si esa actualización falla, Odoo se queda parado y la tarea
nombra el módulo: corríjalo, descarte la alerta de la tarea y reconstruya la
instancia. Inicie sesión con los usuarios y contraseñas de la base de datos de
origen.

## Si una restauración falla { #if-a-restore-fails }

La tarea dice con qué base de datos se ha quedado la instancia:

- **La que tenía.** La restauración falló antes de reemplazarla. Si la tarea
  dice que Odoo ha quedado parado, inicie la instancia.
- **Ninguna.** La restauración falló cuando la base de datos ya se había
  reemplazado, y Odoo está parado. Restaure de nuevo: en producción, la tarea
  indica la copia hecha antes de la restauración, que guarda la base de datos
  como estaba. La copia previa de esa nueva restauración dice que no había nada
  que copiar, y la restauración sigue. En un staging, desmarque **Tomar un
  backup de seguridad antes de restaurar** para esa nueva restauración: no hay
  base de datos que copiar, y la restauración no se ejecuta si esa copia falla.
- **No se ha podido leer.** No inicie la instancia: restaure de nuevo. En
  producción, la tarea indica también aquí la copia hecha antes de la
  restauración.

## Compruebe que funcionó { #verify-it-worked }

Para las descargas:

- [x] El ZIP se abre y contiene `dump.sql` + `filestore/`.

Para un Odoo traído de otro sitio:

- [x] La instancia se abre con sus datos, adjuntos e imágenes incluidos.
- [x] **Ajustes → Técnico → Automatización → Acciones planificadas**
  muestra activas las que espera, y solo esas.

Para la restauración en el sitio:

- [x] La instancia vuelve a estar en marcha.
- [x] Los datos coinciden con la marca de tiempo de la copia.
- [x] El registro de la tarea termina en verde.

## Resolución de problemas { #troubleshooting }

??? note "La restauración falló: la frase de paso no coincide"
    Las copias de la ruta de la instancia se cifraron con una frase de paso
    distinta de la de la instancia: una importación que no pudo tomar la de su
    servidor (la importación lo indicó), o un panel cuya base de datos se
    restauró sin su clave de cifrado. La frase de paso con la que se hicieron
    es la línea `PASSPHRASE` del `.docker/backup.env` que tenía el servidor:
    un administrador del panel la vuelve a escribir en la instancia desde el
    shell de Odoo.

??? note "La restauración dice que el archivo es una página web"
    El enlace no respondió con la copia: ha caducado, pide iniciar sesión o abre
    una página con un botón de descarga. Consiga un enlace nuevo que descargue
    el archivo directamente. Un enlace que redirige a otra dirección no se
    sigue: use la dirección final.

??? note "La restauración dice que la copia no se puede cargar"
    Compruebe primero la estructura del archivo: `dump.sql`, en SQL plano, en
    la raíz del ZIP, con `filestore/` a su lado (`unzip -l`). Si la tarea dice
    que está cortada o dañada, descárguela o envíela de nuevo.

??? note "La restauración dice que la copia no se pudo cargar entera"
    La tarea dice qué falló. Con el mismo archivo volverá a pasar: corríjalo en
    la base de datos de origen y haga de nuevo la copia. Si la tarea nombra una
    extensión que este servidor no pudo crear y la base de datos no la usa,
    ejecute antes `DROP EXTENSION <nombre>;` en la base de datos de origen; si
    algo la usa, PostgreSQL se niega y dice qué. Una base de datos que sí la usa
    no se puede restaurar aquí. Si la tarea dice que el disco del servidor se
    llenó, libere espacio o amplíe el disco y restaure el mismo archivo de
    nuevo.

??? note "La instancia arranca pero Odoo falla en un módulo"
    Un módulo instalado en la base de datos no está disponible para la
    instancia: falta su repositorio, o la lista **Módulos** del repositorio lo
    deja fuera. Añádalo y reconstruya.

??? note "La restauración falló: la versión del esquema no coincide"
    La copia se hizo desde una versión de Odoo distinta de la de la instancia
    en la que restaura. Despliegue una instancia nueva con la versión de Odoo
    correspondiente y restaure allí.

??? note "La clave de subida caducó antes de que terminara"
    Pida otra: son de un solo uso y no cuestan nada. Cada clave escribe en un
    directorio propio, así que el comando nuevo empieza la subida desde el
    principio: lo que consiguió pasar la clave anterior no se reutiliza.

??? note "Se rechazó el enlace"
    Solo descargamos de `https`, `sftp` y `ftp`, y solo de una dirección
    accesible desde internet público. Un enlace que apunta a una dirección
    privada o interna se rechaza a propósito: de lo contrario, «restaurar desde
    un enlace» sería una forma de hacer que nuestros hosts leyeran cosas que no
    deben.

??? note "Quiero restaurar en una instancia distinta, no en la de origen"
    Cada instancia solo ve sus propias copias. En la de origen, pulse
    **Descargar** en la copia que quiera y elija **Dump exacto de la base de
    datos**. Después despliegue la instancia nueva y use en ella **Restaurar
    base de datos** con ese ZIP.

## Véase también { #see-also }

- [Resumen de copias de seguridad](index.md)
- [Migrar desde Odoo.sh](../migrations/from-odoosh.md): usa el mismo flujo de
  restauración.

---
translates: 7895e1af6fd4
---
# Migrar desde Odoo.sh { #migrate-from-odoosh }

Dos pasos: importar el proyecto desde su repositorio Git y después restaurar la
base de datos desde el ZIP de copia que descarga de Odoo.sh. La prueba mientras
Odoo.sh sigue funcionando, y el cambio, siguen el mismo plan que
[Migrar desde otro proveedor](from-another-host.md).

!!! info "Expectativa realista"
    Una migración completa desde Odoo.sh son dos pasos, no un clic. No hacemos
    sincronización en vivo. No prometemos cero interrupción durante el cambio.
    El tiempo de restauración depende del tamaño del volcado: calcule de 10 a
    30 minutos para una base de datos de cliente típica.

## Requisitos previos { #prerequisites }

- La URL Git de su proyecto (la encuentra en el panel de Odoo.sh).
- Un ZIP de copia de Odoo.sh.
- Una cuenta de IncubaCloud: para uso en producción, un plan de pago (en Free
  su panel se duerme cuando no se usa y no tiene copias automáticas).
- Un host (suyo o contratado).
- Un [destino de copias](../backups/index.md#backup-destinations): una
  instancia de producción no se despliega sin él, y el panel hace una copia en
  él antes de cada restauración.

## Paso 1: importar el proyecto desde Git { #step-1-import-the-project-from-git }

1. En el panel de Odoo.sh, copie la URL de GitHub de su proyecto. Sirven tanto
   la forma HTTPS simple (`https://github.com/<propietario>/<repo>`) como la
   forma SSH (`git@github.com:<propietario>/<repo>.git`).
2. En IncubaCloud, en **Proyectos**, pulse **Importar desde GitHub**. Pegue la
   URL y elija la rama.
3. Detectamos la estructura de Odoo.sh por `.gitmodules` y reconstruimos el
   proyecto a partir de ella: el repositorio principal, con cada carpeta suya
   que contiene módulos, y cada submódulo en el commit que registra su
   repositorio. Sin `.gitmodules`, el proyecto se importa sin submódulos. La
   versión de Odoo es el nombre de la rama cuando es una serie (`17.0`) y, si
   no, la serie del `version` de los módulos propios del repositorio principal
   (`17.0.1.0.0`). También se lee el `requirements.txt` de cada repositorio.
4. Pulse **Importar**. El proyecto aparece con las ramas y la versión
   detectadas ya rellenadas, y con una instancia de producción. Se reconocen
   las versiones de la 8.0 a la 20.0. Un repositorio cuya versión no se puede
   leer, o en una versión que el panel no ofrece, se rechaza antes de crear
   nada, y el mensaje explica cómo indicarla.

!!! warning "Los repositorios privados necesitan credenciales"
    Conecte la GitHub App de la plataforma, o guarde un token de acceso personal,
    en **Configuración → GitHub** antes de importar. Una URL con un token dentro
    (`https://<token>@github.com/...`) se rechaza: las credenciales nunca viajan
    en la URL. No hay claves de despliegue (deploy keys); el acceso pasa por la
    App o el token, y tiene que llegar a todos los repositorios de submódulos,
    no solo al principal.

!!! note "Odoo Enterprise"
    La importación no trae Enterprise: añádalo a mano, como un repositorio más
    del proyecto. Los partners de Odoo leen `odoo/enterprise` con el token de
    acceso personal de un usuario de GitHub dado de alta en su portal de partner
    de Odoo (la App no puede leerlo). Sin acceso de partner, descargue el código
    con su suscripción desde odoo.com y guarde sus módulos en un repositorio
    privado propio. En los dos casos necesita su propia suscripción de Odoo
    Enterprise («On-premise»). Vea [Proyectos](../projects/index.md).

## Paso 2: restaurar la base de datos { #step-2-restore-the-database }

1. Descargue una copia de Odoo.sh. En la pestaña **Backups** de la rama de
   producción, pida primero una copia. Cuando esté lista, descárguela como
   copia exacta, no neutralizada, con su filestore. El formato es el volcado
   estándar de Odoo (`dump.sql + filestore/`).
2. En IncubaCloud, [despliegue](../getting-started/first-deploy.md) la
   instancia de producción que creó la importación. Si la instancia no tiene
   host, elija uno antes de desplegar. Arranca con una base de datos vacía:
   está a punto de sobrescribirla.
3. Abra la instancia → **Restaurar base de datos**.
4. Envíe el ZIP de una de estas tres formas: a través de su navegador (hasta
   2 GB), por SSH, con una clave de subida temporal que le da el panel y un
   comando `rsync` para pegar, o desde un enlace que su servidor descarga él
   mismo (vea la
   [documentación de restauración](../backups/restore.md#restore-from-an-external-zip)).
5. La tarea de restauración se ejecuta y sustituye la base de datos vacía por
   la real.

!!! warning "La base de datos restaurada no está neutralizada"
    Su base de datos restaurada conserva las acciones planificadas, los
    servidores de correo y los usuarios administradores originales. Mientras
    Odoo.sh siga en marcha, los dos Odoo enviarían el mismo correo a sus
    clientes y leerían los mismos buzones. Justo después de la restauración de
    prueba, en cuanto termine la tarea de restauración, con el modo
    desarrollador activado, en **Ajustes → Técnico**, archive
    **Automatización → Acciones planificadas**, y **Correo electrónico →
    Servidores de correo de salida** y **Servidores de correo de entrada**.
    Después, para probar sin escribir a nadie, pruebe en una staging:
    **Clonar a staging** le da una copia neutralizada cuyo correo se queda en
    el panel, en su pestaña **Correos**
    ([por qué](../instances/index.md#email-on-staging)), y restaurar el ZIP en
    una staging también le da una copia neutralizada. La restauración del
    cambio los vuelve a encender.

## Paso 3: revisar el correo y la dirección base { #step-3-check-mail-and-the-base-url }

- **Correo saliente.** Para que Odoo envíe correo, configure un servidor de
  correo saliente en la instancia, en **Correo electrónico**: el SMTP de su
  proveedor o uno propio
  ([El correo que sale de Odoo](../getting-started/zero-to-odoo.md#7-mail-that-leaves-odoo)).
  Archive cualquier servidor de correo saliente que haya venido en la copia: se
  usa antes que el de la instancia.
- **`web.base.url`**, en **Ajustes → Técnico → Parámetros del sistema**, es la
  dirección que Odoo escribe en los correos, los enlaces del portal y los
  informes. Una **restauración** y una **reconstrucción** escriben en ella el
  dominio propio de la instancia, aunque `web.base.url.freeze` venga en la
  copia: el freeze solo impide que Odoo la reescriba cuando entra un
  administrador.

!!! note "Servidor de correo propio"
    Si tiene su propio servidor de correo, los registros SPF y DKIM de su
    dominio ayudan a que su correo no acabe en spam.

## Paso 4: hacer el cambio { #step-4-cut-over }

1. **Pruebe primero** en la dirección que el panel dio a la instancia, mientras
   Odoo.sh sigue funcionando: las últimas facturas, las pantallas de sus
   módulos, un informe.
2. **El día antes**, baje a unos minutos el TTL del registro DNS de su
   dominio, si su DNS lo permite.
3. **Pare el trabajo en Odoo.sh**, saque allí una copia nueva y restáurela en
   la instancia, como en el paso 2. Esta vez deje encendidas las acciones
   planificadas y los servidores de correo.
4. **Añada el nombre** en **Red → Dominios** de la instancia
   ([cómo](../getting-started/zero-to-odoo.md#6-your-own-domain)) y, en su DNS,
   **sustituya el CNAME que apunta a Odoo.sh por un registro A** a su
   servidor:

    ```text
    A    app.example.com    →    <IP del nuevo host>
    ```

5. **Reconstruya** la instancia para su certificado, inicie sesión y envíe un
   correo de prueba.

Su proyecto de Odoo.sh puede seguir hasta que esté seguro; después, cancélelo.

## Compruebe que funcionó { #verify-it-worked }

- [x] Puede iniciar sesión en la instancia restaurada con las credenciales de
  administrador originales.
- [x] Los datos coinciden con los que tenía en Odoo.sh en el momento del
  volcado.
- [x] Sus módulos propios del repositorio importado están instalados y
  visibles.
- [x] El DNS resuelve a la instancia de IncubaCloud con HTTPS.
- [x] Llegó un correo de prueba.

## Resolución de problemas { #troubleshooting }

??? note "Faltan los submódulos tras la importación"
    El panel lee los submódulos de `.gitmodules`. Si no está en la rama que
    importa, el proyecto se importa sin submódulos. Los proyectos antiguos de
    Odoo.sh a veces no lo tienen en la rama por defecto: importe la rama que lo
    tiene.

??? note "La restauración es lenta"
    La mayor parte del tiempo se va en descomprimir el filestore. Los
    filestores grandes (más de 10 GB) pueden tardar una hora. Cronometre la
    restauración de prueba: la del cambio tarda lo mismo. Haga el cambio en una
    ventana de mantenimiento.

??? note "Los módulos propios de Odoo.sh no se cargan"
    Odoo.sh a veces trae módulos mediante submódulos de repositorios privados.
    Compruebe que la GitHub App está instalada en todos los repositorios de
    submódulos, o que el token de acceso personal de **Configuración → GitHub**
    puede leerlos todos, no solo el principal.

??? note "Quiero mantener ambos funcionando unos días"
    No cambie aún el DNS. Pruebe la instancia de IncubaCloud en la dirección
    que le dio el panel, con sus acciones planificadas y servidores de correo
    archivados. Cuando esté seguro, haga el paso 4.

## Véase también { #see-also }

- [Resumen de migraciones](index.md)
- [Migrar desde otro proveedor](from-another-host.md)
- [Copias de seguridad → Restaurar](../backups/restore.md)
- [Desplegar su primera instancia](../getting-started/first-deploy.md)

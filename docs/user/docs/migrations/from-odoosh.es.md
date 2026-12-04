---
translates: 80865fbcb8a8
---
# Migrar desde Odoo.sh { #migrate-from-odoosh }

Dos pasos: importar el proyecto desde su repositorio Git y después restaurar la
base de datos desde el ZIP de copia que descarga de Odoo.sh. Cada paso es
sencillo.

!!! info "Expectativa realista"
    Una migración completa desde Odoo.sh son dos pasos, no un clic. No hacemos
    sincronización en vivo. No prometemos cero interrupción durante el cambio.
    El tiempo de restauración depende del tamaño del volcado: calcule de 10 a
    30 minutos para una base de datos de cliente típica.

## Requisitos previos { #prerequisites }

- La URL Git de su proyecto (la encuentra en el panel de Odoo.sh).
- Un ZIP de copia de Odoo.sh.
- Una cuenta de IncubaCloud: para uso en producción, un plan de pago (en Free
  su plano de control se duerme cuando no se usa y no tiene copias
  automáticas).
- Un host (suyo o contratado).

## Paso 1: importar el proyecto desde Git { #step-1-import-the-project-from-git }

1. En el panel de Odoo.sh, copie la URL de GitHub de su proyecto. Sirven tanto
   la forma HTTPS simple (`https://github.com/<propietario>/<repo>`) como la
   forma SSH (`git@github.com:<propietario>/<repo>.git`).
2. En IncubaCloud, en **Proyectos**, pulse **Importar desde GitHub**. Pegue la
   URL y elija la rama.
3. Detectamos automáticamente la estructura de Odoo.sh mediante `.gitmodules` y
   reconstruimos la estructura del proyecto: submódulos, ramas, versión de Odoo
   (a partir del `requirements.txt` del proyecto o de la imagen fijada).
4. Pulse **Importar**. El proyecto aparece con las ramas y la versión
   detectadas ya rellenadas, y con una instancia de producción lista para
   desplegar. Se reconocen las versiones de la 8.0 a la 20.0; un proyecto en
   otra, o cuya versión no se puede leer, se importa en la versión más reciente
   que ofrece el panel.

!!! warning "Los repositorios privados necesitan credenciales"
    Conecte la GitHub App de la plataforma, o guarde un personal access token,
    en **Configuración → GitHub** antes de importar. Una URL con un token dentro
    (`https://<token>@github.com/...`) se rechaza: las credenciales nunca viajan
    en la URL. No hay claves de despliegue (deploy keys); el acceso pasa por la
    App o el token.

## Paso 2: restaurar la base de datos { #step-2-restore-the-database }

1. Descargue una copia de Odoo.sh. En la pestaña **Backups** del proyecto,
   elija el ZIP más reciente. El formato es el volcado estándar de Odoo
   (`dump.sql + filestore/`).
2. En IncubaCloud, [despliegue](../getting-started/first-deploy.md) la
   instancia de producción que creó la importación, con la misma versión de
   Odoo. No se preocupe por los datos: está a punto de sobrescribirlos.
3. Abra la instancia → **Restaurar base de datos**.
4. Envíe el ZIP a través de su navegador y, para una base de datos grande, use
   en su lugar la clave de subida temporal o pegue un enlace a ella (vea la
   [documentación de restauración](../backups/restore.md#restore-from-an-external-zip)).
5. La tarea de restauración se ejecuta y sustituye la base de datos vacía por
   la real.

## Paso 3: hacer el cambio { #step-3-cut-over }

Apunte su DNS a la instancia de IncubaCloud:

```text
A    app.example.com    →    <IP del nuevo host>
```

La propagación del DNS suele tardar unos minutos. Cuando ha terminado, sus
clientes llegan a la nueva instancia. La instancia antigua de Odoo.sh puede
seguir funcionando hasta que esté seguro, y después la cancela.

!!! warning "La base de datos restaurada no está neutralizada"
    Su base de datos restaurada conserva las tareas cron, los servidores de
    correo y los usuarios administradores originales. Si restaura en una
    instancia de staging para probar, **desactive el correo y los crons** antes
    de ejecutar escenarios que envíen correos o disparen automatizaciones. O
    bien use antes la [descarga de copia neutralizada](../backups/restore.md)
    del lado de Odoo.sh e impórtela.

## Compruebe que funcionó { #verify-it-worked }

- [x] Puede iniciar sesión en la instancia restaurada con las credenciales de
  administrador originales.
- [x] Los datos coinciden con los que tenía en Odoo.sh en el momento del
  volcado.
- [x] Sus módulos propios del repositorio importado están instalados y
  visibles.
- [x] El DNS resuelve a la instancia de IncubaCloud con HTTPS.

## Resolución de problemas { #troubleshooting }

??? note "Falló la importación del proyecto: \"layout not detected\""
    Esperamos `.copier-answers.yml` (doodba) o `.gitmodules` (Odoo.sh) en la
    raíz del repositorio. Los proyectos antiguos de Odoo.sh a veces carecen de
    `.gitmodules` en la rama por defecto. Compruebe que la rama que importa lo
    tiene.

??? note "La restauración es lenta"
    La mayor parte del tiempo se va en descomprimir el filestore. Los
    filestores grandes (más de 10 GB) pueden tardar una hora. Haga la
    migración durante una ventana de mantenimiento.

??? note "Los módulos propios de Odoo.sh no se cargan"
    Odoo.sh a veces trae módulos mediante submódulos de repositorios privados.
    Revise `Proyecto → Configuración → Repositorio` y asegúrese de que la
    deploy key tiene acceso a todos los repositorios de submódulos, no solo al
    principal.

??? note "Quiero mantener ambos funcionando unos días"
    No cambie aún el DNS. Pruebe la instancia de IncubaCloud con su subdominio
    autogenerado. Cuando esté seguro, cambie el DNS en su registrador.

## Véase también { #see-also }

- [Resumen de migraciones](index.md)
- [Copias de seguridad → Restaurar](../backups/restore.md)
- [Despliegue su primera instancia](../getting-started/first-deploy.md)

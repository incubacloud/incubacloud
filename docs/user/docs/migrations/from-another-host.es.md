---
translates: 66388b1f103f
---
# Migrar desde otro proveedor { #migrate-from-another-host }

El Odoo de su empresa funciona hoy en otro sitio: en un servidor propio, en un
proveedor de alojamiento, en Docker o instalado como paquete. Esta página lo
traslada a IncubaCloud con lo que el panel ya hace: importar el proyecto, traer
los datos, probarlo y cambiar. Para Odoo.sh, vea
[Migrar desde Odoo.sh](from-odoosh.md), que sigue el mismo plan.

## Antes de empezar { #before-you-start }

Anote cuatro cosas sobre el Odoo que tiene:

| Qué | Dónde encontrarlo | Para qué |
|---|---|---|
| **Versión de Odoo** | En Odoo, *Ajustes*, abajo del todo (por ejemplo *Odoo 18.0*) | La instancia nueva ejecuta la misma: una restauración no cambia de versión. |
| **Edición** | *Ajustes*: Community o Enterprise | Enterprise necesita su código y su propia suscripción de Odoo Enterprise ([Proyectos](../projects/index.md)). |
| **Sus módulos propios** | En Odoo, *Aplicaciones*, filtre por *Instalado*: los que no son de Odoo ni están en su tienda de aplicaciones, o pregunte a quien los escribió | Su código tiene que estar en un repositorio Git que lea el proyecto. |
| **Tamaño de los datos** | El tamaño de un ZIP de copia | Decide cómo llega el archivo al panel. |

!!! warning "La misma versión, o actualizar antes"
    El panel no actualiza una base de datos a otra versión de Odoo. Para pasar a
    una versión más reciente, actualice antes la base de datos, con el servicio
    de actualización de Odoo para Enterprise o con OpenUpgrade para Community, y
    restaure la actualizada.

!!! note "Odoo Online"
    Una base de datos en Odoo Online ejecuta Odoo Enterprise, a veces en una
    versión intermedia que solo alojan ellos. Antes de descargar su copia,
    llévela a una versión mayor (como 18.0 o 19.0), y cuente con la suscripción
    de Enterprise, o con dejar atrás las aplicaciones de Enterprise.

## 1. Consiga un host y copias de seguridad { #1-get-a-host-and-backups }

Si aún no lo ha hecho: un [host](../hosts/index.md) del tamaño adecuado
([cuál](../getting-started/zero-to-odoo.md#2-choose-the-server)) y un
[destino de copias](../backups/index.md#backup-destinations). Una instancia de
producción no se despliega sin el segundo.

## 2. Traiga el proyecto { #2-bring-the-project }

Elija el caso que corresponda a dónde se ejecuta su Odoo.

=== "Un proyecto doodba en un servidor"

    Su Odoo se ejecuta desde una carpeta de proyecto doodba (con
    `.copier-answers.yml`) en un servidor al que llega por SSH.

    1. [Conecte ese servidor](../hosts/connect.md) al panel, como host.
    2. Ábralo en **Hosts**, y después **Más → Importar instancia**.
    3. Navegue hasta la carpeta del proyecto e impórtela.

    El panel lee los archivos del proyecto (`.copier-answers.yml`,
    `repos.yaml`, `addons.yaml`, los archivos `.env` y el override de Compose) y
    crea el proyecto y su instancia tal como están, sin volver a desplegar.
    Puede omitir los pasos 3 y 4: los datos ya están allí.

=== "Código en un repositorio Git"

    Sus módulos propios están en un repositorio Git: un proyecto doodba, uno de
    Odoo.sh o uno solo con módulos.

    1. En **Proyectos**, pulse **Importar desde GitHub** y pegue la URL del
       repositorio (para GitLab, vea [Repositorios en GitLab](../projects/gitlab.md)).
    2. Elija la rama. El panel lee de ella la versión de Odoo y los
       repositorios, y crea el proyecto con una instancia de producción lista
       para desplegar.

    Un repositorio privado necesita antes la GitHub App del panel o un token:
    [Crear su primer proyecto](../getting-started/first-project.md#3-connect-a-git-repository-optional-recommended).

=== "Sin código propio"

    Su Odoo usa solo módulos de Odoo, y quizá algunos de la tienda de
    aplicaciones.

    1. En **Proyectos**, pulse **Nuevo proyecto**, y elija la **Versión de
       Odoo** de su base de datos.
    2. Añada la instancia de producción con los mismos módulos, como en
       [Desplegar su primera instancia](../getting-started/first-deploy.md).

    Los módulos de la tienda de aplicaciones van en un repositorio Git suyo,
    para que el proyecto los lea.

## 3. Despliegue la instancia de producción { #3-deploy-the-production-instance }

Despliéguela una vez, vacía: es donde se restaurarán los datos. Elija en la
sección **Base de datos** de su formulario (en una instancia guardada como
borrador, su pestaña **Base de datos**, bajo **Más**) un PostgreSQL de la misma
versión mayor que el actual, o uno más reciente.

## 4. Traiga los datos { #4-bring-the-data }

Haga un ZIP de la base de datos con su filestore en el host antiguo, y
restáurelo en la instancia nueva con **Restaurar base de datos**.

!!! warning "Dos Odoo enviando el mismo correo"
    La restauración no apaga nada: la nueva producción vuelve con las acciones
    planificadas y los servidores de correo de la antigua. Mientras el Odoo
    antiguo funcione, ambos enviarían el mismo correo a sus clientes y leerían
    los mismos buzones. Apáguelos en el nuevo justo después de restaurar
    (punto 3).

1. **Haga el ZIP**: desde el gestor de bases de datos de Odoo
   (`/web/database/manager`, **Backup**, formato **zip**), o a mano en el
   servidor. Los [pasos](../backups/restore.md#bring-an-odoo-you-run-elsewhere)
   de ambos.
2. **Envíelo** de la forma que permita su tamaño: a través de su navegador
   (hasta 2 GB por defecto), por SSH con una clave de subida temporal (sin
   límite), o como un enlace que el propio host descarga (sin límite):
   [Restaurar desde un ZIP externo](../backups/restore.md#restore-from-an-external-zip).
3. **Justo después, apague** en el Odoo nuevo, con el modo desarrollador
   activado, en **Ajustes → Técnico**: las **Automatización → Acciones
   planificadas**, y los **Correo electrónico → Servidores de correo de
   salida** y **Correo electrónico → Servidores de correo de entrada**.
   Selecciónelos todos y archívelos (**Acciones → Archivar**). La restauración
   final del paso 6 los trae de vuelta.
4. **Inicie sesión** con los usuarios y contraseñas de la base de datos antigua.

## 5. Pruébelo antes de cambiar { #5-try-it-before-you-switch }

El Odoo antiguo sigue funcionando mientras prueba el nuevo: nadie se ha movido
aún.

- **Pruébelo en un staging, no en producción.** **Clonar a staging** hace una
  copia en la que el correo no va a ninguna parte
  ([por qué](../instances/index.md#email-on-staging)), de modo que puede abrir
  documentos y ejecutar sus tareas habituales sin escribir a sus clientes.
- **Compruebe lo que le importa**: las últimas facturas, el stock, los
  informes, las pantallas de sus módulos propios, una importación que hace cada
  semana.
- **Mantenga apagadas las acciones planificadas y los servidores de correo** en
  la nueva producción hasta el cambio (paso 4,
  [detalles](../backups/restore.md#bring-an-odoo-you-run-elsewhere)).

## 6. Haga el cambio { #6-switch-over }

Elija un momento tranquilo, fuera del horario laboral, y avise a su equipo.

1. **El día antes**, baje el TTL del registro DNS de su dominio, si su DNS lo
   permite, a unos pocos minutos: el cambio se verá así antes.
2. **Deje de trabajar en el Odoo antiguo**: deténgalo, o diga a todos que no lo
   usen.
3. **Haga un ZIP nuevo y restáurelo** en la nueva producción (paso 4), para que
   no se pierda nada de lo hecho desde la prueba. Esta vez deje activadas las
   acciones planificadas y los servidores de correo: el Odoo antiguo ya no
   funciona.
4. **Apunte su dominio al nuevo host**: cambie el registro A a la dirección IP
   del nuevo host, y añada el nombre a **Red → Dominios** de la instancia
   ([cómo](../getting-started/zero-to-odoo.md#6-your-own-domain)).
5. **Reconstruya** la instancia para obtener su certificado, inicie sesión y
   compruebe que sale el correo
   ([correo saliente](../getting-started/zero-to-odoo.md#7-mail-that-leaves-odoo)).

Deje el host antiguo como está unos días, detenido, por si necesita consultar
algo. Cancélelo cuando esté seguro.

## Compruebe que funcionó { #verify-it-worked }

- [x] Su dominio abre la nueva instancia, con HTTPS.
- [x] Están los últimos documentos anteriores al cambio.
- [x] Llegó un correo de prueba, y no al spam.
- [x] A la mañana siguiente, la pestaña **Copias de seguridad** de la instancia
  lista una copia.

## Si necesita ayuda { #if-you-need-help }

Abra una incidencia en [GitHub](https://github.com/incubacloud/incubacloud/issues)
con dónde se ejecuta hoy su Odoo, su versión y edición, el tamaño de una copia
y si tiene módulos propios.

!!! info "IncubaCloud SaaS"
    Escríbanos a través del [formulario de contacto](https://www.incubacloud.io/contactus)
    con los mismos datos. Le respondemos con los pasos para su caso.

## Véase también { #see-also }

- [Migrar desde Odoo.sh](from-odoosh.md)
- [Restaurar una copia de seguridad](../backups/restore.md)
- [De cero a Odoo en producción](../getting-started/zero-to-odoo.md)

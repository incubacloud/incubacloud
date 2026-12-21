---
translates: 34ebf41e5c19
---
# De cero a Odoo en producción { #from-zero-to-odoo-in-production }

Esta guía es para usted si quiere tener el Odoo de su empresa en internet, con
su propio nombre, y nunca ha configurado un servidor, un dominio ni una cuenta
de correo para una aplicación. Avanza en orden, desde nada hasta un Odoo en el
que entra su equipo, y explica cada término la primera vez que aparece.

Las demás guías de **Primeros pasos** van más rápido y dan por sabidas estas
cosas. Si ya tiene un servidor y un dominio, empiece por
[Crear su primer proyecto](first-project.md).

## Con qué terminará { #what-you-will-end-with }

- **Un Odoo en producción**: la copia de Odoo en la que trabaja su empresa.
- **Su dirección**: al principio un nombre bajo el dominio del propio panel y,
  cuando quiera, uno suyo, como `erp.example.com`.
- **Copias de seguridad cada noche**, cifradas y guardadas fuera del servidor.
- **Correo que sale de Odoo**: facturas, presupuestos, restablecimientos de
  contraseña.

Cuente con una hora, casi toda de espera: a que se cree el servidor, al primer
despliegue y a que un cambio de DNS se vea en todas partes.

## Términos que encontrará { #words-you-will-meet }

| Término | Qué es |
|---|---|
| **Servidor** (o *VPS*, *host*) | Un ordenador en un centro de datos, alquilado por meses o por horas, donde se ejecuta Odoo. En el panel es un *host*. |
| **Dominio** | Su nombre en internet, como `example.com`. Se alquila a un *registrador*, normalmente por años. |
| **DNS** | La agenda de direcciones de internet: convierte un nombre como `erp.example.com` en la dirección (*IP*) de un servidor. Se cambia allí donde se gestiona su dominio. |
| **Registro DNS** | Una línea de esa agenda. Un registro **A** envía un nombre a una dirección IP; un registro **TXT** contiene texto que leen los servicios de correo. |
| **Destino de copias** | Almacenamiento fuera del servidor al que van las copias de seguridad nocturnas. Sin uno, no se puede desplegar una instancia de producción. |
| **Instancia** | Un Odoo en ejecución. **Producción** es la que usa su empresa; un **staging** es una copia para probar cosas sin riesgo. |
| **Servidor SMTP** | El servicio que entrega el correo que envía Odoo. Su proveedor de correo tiene uno. |

## 1. Consiga su panel { #1-get-your-panel }

!!! info "IncubaCloud SaaS"
    [Cree su cuenta](signup.md) en incubacloud.io y elija un plan de pago:
    contratar un servidor y el almacenamiento gestionado de copias, que se
    usan más abajo, lo requieren. Su panel se abre en
    `https://<su-subdominio>.incubacloud.io`.

En un panel que instale usted mismo, siga
[INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md)
y abra `/cloud`.

## 2. Elija el servidor { #2-choose-the-server }

El tamaño del servidor depende de cuántas personas usarán Odoo al mismo
tiempo. La [guía de despliegue](https://www.odoo.com/documentation/19.0/administration/on_premise/deploy.html#worker-number-calculation)
del propio Odoo dimensiona un servidor por sus *workers*, los procesos que
atienden los clics de las personas:

- como máximo dos workers por vCPU, más uno: (vCPU × 2) + 1;
- unos 325 MB de memoria cada uno, de media: Odoo cuenta un 80 % de peticiones
  ligeras a unos 150 MB y un 20 % de pesadas a 1 GB;
- unos 6 usuarios a la vez por worker, dejando un worker para las acciones
  planificadas (los crons), como en el ejemplo del propio Odoo.

Un servidor ejecuta tantos workers como permitan a la vez sus vCPU y su
memoria, tras reservar 2 GB para el sistema, la base de datos y el proxy. Para
los tamaños habituales:

| vCPU | RAM | Recomendado hasta |
|---|---|---|
| Cualquiera | Menos de 4 GB | Solo pruebas |
| 2 | 4 GB | 24 usuarios a la vez |
| 2 | 8 GB | 24 usuarios a la vez |
| 4 | 8 GB | 48 usuarios a la vez |
| 4 | 16 GB | 48 usuarios a la vez |
| 8 | 16 GB | 96 usuarios a la vez |
| 8 | 32 GB | 96 usuarios a la vez |
| 16 | 32 GB | 192 usuarios a la vez |
| 16 | 64 GB | 192 usuarios a la vez |

Los usuarios a la vez son las personas que trabajan en Odoo en el mismo
momento, no todos los que tienen cuenta: un equipo de 40 en el que una docena
trabaja en Odoo a la vez necesita un servidor para 12. Un staging en el mismo
servidor comparte esos workers. Es un punto de partida: los informes pesados,
las importaciones grandes o muchos sitios web piden más. Más adelante puede
mover una instancia a un servidor mayor con **Mover a host** en la instancia.

!!! info "IncubaCloud SaaS: contrátelo desde el panel"
    Vaya a **Hosts** y pulse **Contratar nuevo VPS**. En **¿Cuántas personas
    usarán Odoo a la vez?** escriba cuántos de ustedes trabajarán al mismo
    tiempo y elija después la **Ubicación**: se marca el tamaño recomendado
    para usted, y cada tamaño indica para cuántos usuarios a la vez se
    recomienda y su precio. El DNS se hace solo: la plataforma crea el
    registro del servidor bajo su propio dominio, y no necesita un dominio
    para empezar. Mientras el panel no tenga un destino de copias, el pedido
    del almacenamiento gestionado de copias se abre en cuanto se contrata el
    servidor: el paso 3 lo explica. Vea [Contratar un VPS](../hosts/hire.md).

Con un servidor propio, alquile uno con Ubuntu 22.04 o posterior en cualquier
proveedor, del tamaño indicado, y siga [Conectar su propio VPS](../hosts/connect.md).
Necesita un registro DNS antes del primer despliegue: el paso 6 explica cómo.

## 3. Configure las copias de seguridad { #3-set-up-the-backups }

Una instancia de producción no se despliega sin un destino de copias: las
copias de los datos de su empresa tienen que tener adónde ir antes de que haya
datos.

!!! info "IncubaCloud SaaS: almacenamiento gestionado de copias"
    Cuando el panel aún no tiene destino de copias, **Contratar VPS** ofrece
    **Configurar el almacenamiento gestionado de copias a continuación**,
    marcado. Una vez contratado el servidor, la ventana siguiente muestra los
    niveles de almacenamiento con sus precios: elija uno y confírmelo, y pasa
    a ser el destino por defecto del panel. No hay nada más que configurar. Si
    lo omite, puede contratarlo más tarde en **Destinos de copias**. Vea
    [Almacenamiento gestionado de copias](../backups/index.md#managed-backup-storage).

En caso contrario, cree un bucket en un proveedor de almacenamiento compatible
con S3, o una carpeta en un servidor SFTP, y regístrelo en **Destinos de copias → Nuevo destino**,
como explica [Destinos de copias](../backups/index.md#backup-destinations), y
elíjalo en **Configuración → General → Destino de copias por defecto**.

En ambos casos, cada instancia cifra sus copias con una **frase de paso**
propia, que el panel genera y nunca muestra: no hay nada que escribir. Sin ella
nadie puede leerlas; [Cifrado](../backups/index.md#encryption) explica dónde se
guarda y cómo leer las copias sin el panel. Las instancias que existían antes
de la actualización conservan la frase de paso de su destino, así que la que
usted guardó sigue leyendo sus copias; las creadas después tienen una propia.

## 4. Cree el proyecto { #4-create-the-project }

Un proyecto contiene el Odoo de su empresa: su producción y sus stagings. En
**Proyectos**, pulse **Nuevo proyecto**, póngale un nombre y guarde. No
necesita un repositorio Git: sin él, Odoo viene con los módulos que elija del
catálogo. Vea [Crear su primer proyecto](first-project.md).

## 5. Despliegue Odoo { #5-deploy-odoo }

1. En el menú lateral del proyecto, pulse **+** junto a **Producción**.
2. Dé un nombre a la instancia, elija como host el servidor del paso 2 y
   escoja los módulos con los que quiere empezar (Ventas, Facturación,
   Inventario…). Podrá añadir más después.
3. Pulse **Crear instancia** y después **Desplegar**.

El primer despliegue tarda unos minutos; puede seguirlo en **Actividad
reciente**. Cuando termina en verde, la dirección de la instancia, un nombre
bajo el dominio del servidor, abre la página de inicio de sesión de Odoo.
Detalles en [Desplegar su primera instancia](first-deploy.md).

Toda instancia empieza con los límites de un equipo pequeño: Odoo con 2
workers, 2 GB de memoria y 2 CPU, y su base de datos con 1 GB. Dos workers
atienden a unos 12 usuarios a la vez. Por encima, súbalos: en la pestaña
**Recursos** de la instancia (bajo **Más**), el **Límite de memoria** y las
**CPUs** de Odoo y de la base de datos, y en su pestaña **Configuración de Odoo**,
`workers` (regla práctica de Odoo: dos por cada CPU, más uno). Se aplican en el
siguiente despliegue o, en una instancia ya desplegada, al pulsar **Reconstruir**. Vea [Memoria y recursos](../instances/resources.md).

## 6. Su propio dominio { #6-your-own-domain }

Puede trabajar con la dirección que el panel dio a la instancia. Para usar la
suya, por ejemplo `erp.example.com`:

1. **Busque la dirección IP del servidor**: en **Hosts**, abra el servidor;
   es su **Dirección IP**.
2. **Abra el DNS de su dominio** allí donde se gestiona: normalmente la web de
   su registrador, en una sección llamada *DNS*, *zona DNS* o *registros DNS*.
   Si su dominio usa otro servicio de DNS, el registrador le dice cuál.
3. **Añada un registro A**:

    | Tipo | Nombre | Valor |
    |---|---|---|
    | A | `erp` | la dirección IP del servidor |

    El **Nombre** es la parte anterior a su dominio: `erp` para
    `erp.example.com`. Algunos proveedores piden el nombre completo. Deje el
    TTL como está.

4. **Espere a que se vea.** Normalmente unos minutos, a veces una hora. Una
   web de consulta de DNS, o `dig +short erp.example.com` en un terminal,
   muestra la dirección IP cuando ya se ve.
5. **Añada el nombre a la instancia**: **Red → Dominios**, **+ Agregar
   dominio**, `erp.example.com`, y pulse **Reconstruir**. El certificado para
   HTTPS se solicita solo, por eso el registro tiene que estar antes.

!!! note "Su propio servidor"
    Un servidor que conecta usted mismo necesita un registro más antes de su
    primer despliegue: un registro **comodín**, `*` (o `*.odoo` para nombres
    bajo `odoo.example.com`), que apunte a su dirección IP. Es el dominio que
    da al host en **Dominio comodín**, y cada instancia recibe un nombre bajo
    él.

Más opciones, como certificados que ya tenga, en
[Dominios y certificados propios](../instances/index.md#custom-domains-and-certificates).

## 7. Correo que sale de Odoo { #7-mail-that-leaves-odoo }

Odoo envía por correo facturas, presupuestos y restablecimientos de
contraseña. En producción los entrega a través del servidor SMTP que usted
configure en la instancia: **Correo electrónico**, campos **Host SMTP**,
**Puerto SMTP**, **Cifrado SMTP**, **Usuario SMTP** y **Contraseña SMTP**. Un
staging nunca envía correo a nadie
([por qué](../instances/index.md#email-on-staging)).

1. **Obtenga los valores de su proveedor de correo.** Sus páginas de ayuda
   indican el servidor SMTP, el puerto (normalmente 587, con STARTTLS) y cómo
   iniciar sesión. Muchos proveedores piden una *contraseña de aplicación* o
   una cuenta de envío en lugar de su propia contraseña. Con Microsoft 365, el
   relé de correo puede iniciar sesión con OAuth2 en lugar de una contraseña:
   vea [OAuth2 con Microsoft 365](../instances/mail-relay.md#oauth2-with-microsoft-365).
2. **Rellene los campos** y pulse **Reconstruir**, que los aplica a la
   instancia desplegada.
3. **Añada los registros que le dé su proveedor** al DNS de su dominio, como
   en el paso 6: normalmente un registro **SPF** (TXT) y uno **DKIM** (TXT o
   CNAME). Sin ellos, buena parte de lo que envía Odoo acaba en el spam.
4. **Pruébelo**: en Odoo, envíe un presupuesto a una dirección suya ajena a la
   empresa.

## 8. Antes de abrirlo al equipo { #8-before-you-open-it-to-the-team }

- [x] La instancia muestra **En ejecución** y se abre en su dirección con HTTPS.
- [x] La pestaña **Copias de seguridad** de la instancia muestra una primera
      copia la mañana después del despliegue; **Crear backup** hace una en el
      acto ([Configure las copias de seguridad](../backups/index.md)).
- [x] Sabe cómo se leen sus copias sin el panel
      ([Cifrado](../backups/index.md#encryption)): en un panel autoalojado, sus
      propias copias y una copia de su clave de cifrado se guardan lejos de él.
- [x] Llegó un correo de prueba, y no al spam.
- [x] Sus compañeros están invitados: los usuarios del propio Odoo se crean en
      Odoo, en *Ajustes → Usuarios*.

## ¿Viene de otro Odoo? { #coming-from-another-odoo }

Si su empresa ya trabaja en Odoo en otro sitio, haga los pasos 1 a 4 y siga
después [Migraciones](../migrations/index.md) en lugar del paso 5: el proyecto
y la instancia de producción se crean a partir de lo que ya tiene.

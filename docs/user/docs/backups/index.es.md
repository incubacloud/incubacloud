---
translates: 6597e4aec2e1
---
# Copias de seguridad { #backups }

Las copias de seguridad van a **su propio almacenamiento**: un bucket S3 (AWS,
MinIO, Backblaze B2, Wasabi o cualquier servicio compatible con S3) o un
servidor SFTP. Usted tiene las claves. Nosotros llevamos la programación y el
cifrado.

## Cómo funciona { #how-it-works }

1. Usted registra un **destino de copias** (su bucket S3 o servidor SFTP, y su
   acceso).
2. Asocia el destino a un proyecto (o lo fija como predeterminado global).
3. La plataforma ejecuta una copia nocturna en cada instancia de producción y
   sube el paquete cifrado a su destino.
4. Las copias manuales están disponibles en cualquier momento desde el detalle
   de la instancia.

El formato de la copia es el volcado estándar de Odoo (`dump.sql + filestore/`)
dentro de un archivo cifrado.

Vea las copias nocturnas, una copia manual y una restauración a cualquier minuto: [véalo en 105 segundos](https://youtu.be/vwApGdz59aA).

## Destinos de copias { #backup-destinations }

Un destino de copias es un bucket o un servidor SFTP, y la vía de acceso a él.
Una instancia de producción no se puede desplegar sin uno.

### Almacenamiento compatible con S3 o SFTP { #s3-compatible-storage-or-sftp }

Un destino es **Compatible con S3** (AWS S3 o cualquier servicio que hable su
API) o **SFTP** ([más abajo](#sftp)). El tipo se elige al crear el destino y no
cambia. **Azure Blob Storage, un disco local y FTP no son destinos.**

Las copias de cada instancia se hacen en su host, mediante un contenedor de
copias que ejecuta [duplicity](https://duplicity.us/). El panel también lee el
destino, para listar las copias y medir su tamaño, así que el endpoint debe ser
accesible **desde los hosts y desde el panel**.

El contenedor de copias conserva el nombre que recibió en la primera
construcción de la instancia: duplicity lo guarda en cada copia, y un dominio,
servidor o nombre nuevo no lo cambia, así que las copias siguen en la misma
cadena.

### Cree uno { #create-one }

1. Cree el bucket en su proveedor: el panel no lo crea.
2. Cree una clave que pueda **listar el bucket y leer, escribir y borrar
   objetos** en él: las copias escriben, el panel lista, la retención y el fin
   de una instancia borran.
3. En el panel, **Destinos de copias → Nuevo destino**: un **Nombre** en la
   pestaña **General**, y después la pestaña **Almacenamiento**:

    | Campo | Qué poner |
    |---|---|
    | **Bucket** | El nombre del bucket, nada más. |
    | **Ruta** | Un prefijo dentro de él, `backups` por defecto. Cada instancia escribe bajo `<ruta>/<carpeta del proyecto>/<instancia>/`. |
    | **URL del endpoint** | Vacío para AWS S3; el endpoint S3 del proveedor en otro caso (más abajo). |
    | **Región** | La región del bucket tal como la nombra el proveedor, por ejemplo `eu-west-par`: la recuperación continua firma sus peticiones con ella. Vacía para Cloudflare R2, y para AWS S3 en `us-east-1`. |
    | **ID de clave de acceso**, **Clave de acceso secreta** | La clave del paso 2. |

4. **Probar conexión**. Nombra lo que falla: la clave (*403*), un bucket que no
   existe (*404*) o un endpoint distinto del del bucket (*301*).

### Ejemplos { #examples }

| Proveedor | URL del endpoint | La clave |
|---|---|---|
| **Cloudflare R2** | `https://<id de cuenta>.r2.cloudflarestorage.com` | Un token de API de R2 con **Object Read & Write**, limitado al bucket. Su *Access Key ID* y su *Secret Access Key* van en los dos campos. |
| **Backblaze B2** | `https://s3.<región>.backblazeb2.com`, como lo muestra la página del bucket (por ejemplo `https://s3.us-west-004.backblazeb2.com`) | Una application key con acceso **Read and Write**, limitada al bucket: *keyID* es el ID de clave de acceso, *applicationKey* el secreto. |
| **MinIO** | La dirección de su API S3, por ejemplo `https://minio.example.com:9000`, no la de su consola web | Un usuario o clave de acceso con la política de abajo. |

Una política de MinIO que da a una clave exactamente lo que necesitan las
copias, sobre el bucket `odoo-backups`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": ["arn:aws:s3:::odoo-backups"]
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
      "Resource": ["arn:aws:s3:::odoo-backups/*"]
    }
  ]
}
```

### Úselo { #use-it }

Elija el destino en una instancia, en su proyecto, o para todas las instancias
de producción en **Configuración → General → Destino de copias por defecto**. Una
instancia usa el suyo si lo tiene, si no el de su proyecto, si no el
predeterminado.

Si las instancias de un panel pertenecen a clientes distintos, mantenga las
copias de cada cliente fuera del alcance de los demás: todo host cuyas
instancias hacen copia a un destino guarda sus claves, así que dé a cada
cliente un destino propio, con claves que lleguen solo a su propio bucket o
carpeta.

## SFTP { #sftp }

Un destino SFTP es una carpeta en un servidor al que se llega por SSH: un
servicio de almacenamiento, un NAS o un servidor que usted gestiona. El panel
inicia sesión con una clave que genera para el destino, o con una contraseña
en un servidor que no acepta claves, y comprueba la clave del propio servidor
contra la que usted confirmó: un servidor que presenta otra clave se rechaza.

### Cree uno { #create-one_1 }

1. **Destinos de copias → Nuevo destino**: un **Nombre** y el tipo **SFTP** en
   la pestaña **General**, y después la pestaña **Almacenamiento**:

    | Campo | Qué poner |
    |---|---|
    | **Servidor** | Su nombre de host o dirección IPv4. |
    | **Puerto** | 22 salvo que su proveedor diga otra cosa ([un servicio de almacenamiento](#a-storage-service)). |
    | **Usuario** | El usuario SFTP, por ejemplo `backups`. |
    | **Carpeta** | Bajo el directorio personal del usuario, `backups` por defecto; empiece por `/` para una ruta absoluta. Cada instancia escribe bajo `<carpeta>/<carpeta del proyecto>/<instancia>/`. |
    | **Autenticación** | **Clave (recomendada)**, que genera el panel, o **Contraseña** para un servidor que no acepta claves ([más abajo](#a-server-that-accepts-no-key)). |

2. **Crear destino**. El bloque **Claves** muestra ahora la clave pública, como
   una línea para `authorized_keys`. Añádala al `~/.ssh/authorized_keys` del
   usuario en el servidor (**Copiar** la pone en el portapapeles). La línea
   empieza por `restrict`, que limita la clave a transferencias de archivos;
   quítelo si su proveedor no acepta opciones.
3. **Leer la clave del servidor**. Compare la huella mostrada con la que
   publica su proveedor, o con `ssh-keygen -lf` en el servidor, y pulse después
   **Confiar en esta clave**. Hasta que se confía en una clave no se puede
   desplegar ninguna instancia que haga copias allí.
4. **Probar conexión**: el panel inicia sesión, crea la carpeta, escribe y
   elimina un archivo pequeño, e informa del espacio libre cuando el servidor
   se lo dice.

La prueba se ejecuta desde el panel; las copias se ejecutan desde cada
servidor que aloja una instancia. Un servidor que acepta solo algunas
direcciones debe aceptar ambas.

#### Un servidor que no acepta claves { #a-server-that-accepts-no-key }

Elija **Contraseña** en **Autenticación** y escriba la contraseña del usuario
SFTP; omita el paso 2. El panel la guarda cifrada y no la vuelve a mostrar, y
la clave del servidor se lee y se confía como en el paso 3. La contraseña tiene
al menos 8 caracteres y no puede contener comillas, `$`, `\` ni `#`, ni empezar
ni terminar con un espacio. Use una clave donde el servidor la acepte: no se
puede adivinar ni reutilizar de otra cuenta.

#### Un servicio de almacenamiento { #a-storage-service }

Active el acceso SSH o SFTP para el servicio, o para la subcuenta que dé a las
copias. Use el usuario y el puerto que muestra el proveedor: algunos usan un
puerto distinto del 22. Añada la clave pública como indica la documentación del
proveedor. Si el servicio no acepta opciones en `authorized_keys`, quite
`restrict` de la línea.

### Cambiarlo más tarde { #changing-it-later }

- **Otro servidor o puerto** elimina la clave de confianza: lea y confíe en la
  nueva, y reconstruya después las instancias del destino. El servidor, el
  puerto y el usuario no pueden cambiar mientras una instancia archivada
  conserve allí su copia.
- **Clave o contraseña**: cambiar elimina la otra; al volver a una clave, el
  panel genera un par nuevo para añadir al servidor. Reconstruya las
  instancias del destino: hasta entonces inician sesión como antes.
- **Regenerar clave** sustituye el par de claves. Añada la nueva clave pública
  al servidor y conserve la línea antigua hasta que todas las instancias del
  destino se hayan reconstruido: hasta entonces inician sesión con la clave
  antigua.
- **La clave del servidor cambió**: las copias fallan, y la medida diaria de
  uso y el listado de copias lanzan una alerta crítica que nombra la clave que
  presenta el servidor y la de confianza. **Probar conexión** en el destino
  dice lo mismo. No se confía en nada por sí solo: compruebe la clave nueva con
  su proveedor y confíe en ella de nuevo.
- **El destino confía en la clave RSA del servidor y las copias fallan**: las
  copias comprueban primero la clave Ed25519 o ECDSA del servidor, y un
  servidor con un OpenSSH reciente presenta esa. La alerta dice que el
  servidor sigue presentando la clave RSA de confianza: la clave no cambió, las
  copias necesitan la otra. **Leer la clave del servidor**, compruébela con su
  proveedor, **Confiar en esta clave**, y reconstruya después las instancias del
  destino.

La retención funciona como en S3, salvo que un servidor no tiene bucket para
una regla de ciclo de vida: en **Quién borra las copias antiguas**, elija **El
servicio de copias (Duplicity)** o **Nadie: se guarda todo**. Las copias se
cifran con la frase de paso de su instancia antes de salir del host, así que
el servidor SFTP solo guarda archivos cifrados.

## Cuánto tiempo se conservan las copias { #how-long-backups-are-kept }

Todo destino de copias tiene un **período de retención** (bajo **Avanzado** en
su pestaña **General**) de 3 meses salvo que lo cambie (`30D`, `3M`, `1Y`…), y
un ajuste **Quién borra las copias antiguas**, que dice quién elimina las
copias más antiguas que eso:

- **El servicio de copias (Duplicity)** (por defecto): las elimina el servicio
  de copias de la instancia.
- **Una regla de ciclo de vida del bucket**: las elimina una regla de ciclo de
  vida que usted configure en el bucket, fuera de IncubaCloud.
- **Nadie: se guarda todo**: no se elimina nada, y el archivo sigue creciendo.

Una copia manual de una instancia de producción ejecuta la misma tarea que la
nocturna, hacia el mismo destino, y caduca con las mismas reglas.

!!! info "IncubaCloud SaaS: los días de copia de su plan"
    Los días de copia de su [plan](../billing/index.md#plans) (7 en Starter, 30
    en Pro y Agency, ninguno en Free) son para las copias
    que hacemos de su **panel**, el que está en
    `<subdominio>.incubacloud.io`. No cambian cuánto tiempo se conservan las
    copias de sus instancias: eso es siempre la retención de su destino.

## Qué ocurre con las copias cuando termina una instancia { #what-happens-to-backups-when-an-instance-ends }

Las copias pertenecen a la instancia que las hizo, y nunca la sobreviven.

| Usted elige | La instancia | Sus copias |
| --- | --- | --- |
| **Eliminar completamente** | eliminada del host y del panel | **todas destruidas**, antes de que bajen los contenedores |
| **Archivar** | eliminada del host, conservada en el panel | **se conserva exactamente una copia**, hecha en ese momento |

No hay una tercera opción, ni «eliminar la instancia pero dejar las copias»:
una cadena que no es de nadie es una que nadie puede encontrar, restaurar ni
depurar, mientras sigue consumiendo su almacenamiento.

Archivar hace **primero una copia completa nueva** y depura todo lo anterior,
de modo que la copia es del momento en que archivó y no de la última ejecución
nocturna. Esa copia sigue contando contra el almacenamiento de su destino
(puede ver su tamaño en la pestaña Archivadas del proyecto) y se queda hasta
que revive la instancia o la elimina.

!!! warning "Eliminar no se puede deshacer"
    Tanto eliminar una instancia como eliminar una archivada destruyen sus
    copias en su destino. Descargue antes una copia si puede necesitar los
    datos.

## Almacenamiento gestionado de copias { #managed-backup-storage }

!!! info "IncubaCloud SaaS: complemento de pago"

Si prefiere no traer su propio bucket, la plataforma puede aprovisionar uno
para usted: un bucket dedicado con sus propias credenciales acotadas, que se le
entrega como un destino de copias listo para usar. Tres niveles:

| Nivel | Almacenamiento incluido | Mensual | Exceso |
| --- | --- | --- | --- |
| Starter | 20 GB | 2,99 € | 0,05 €/GB |
| Standard | 100 GB | 8,99 € | 0,04 €/GB |
| Pro | 500 GB | 29,99 € | 0,03 €/GB |

El bucket está en **Cloudflare R2 en la Unión Europea**, y las copias que hay
en él se cifran con la frase de paso de su instancia antes de salir del host:
vea
[Límites del servicio](../reference/limits.md#where-managed-backups-are-stored).

El uso se mide periódicamente; el almacenamiento por encima de lo incluido se
factura como exceso en la factura de su suscripción. Contratar un nivel, o
pasar a uno mayor, cobra de inmediato a su tarjeta guardada los días que
quedan de su período de facturación actual, y se renueva con su plan; un
importe inferior a 0,50 € no se cobra al instante, sino que se añade a su
próxima factura de renovación. Cancelar el complemento o pasar a un nivel
menor surte efecto en su próxima renovación; hasta entonces el almacenamiento
sigue funcionando como está, y no se reembolsa nada. Tras una cancelación, las
copias se conservan durante una ventana de retención de 30 días antes de
purgar el bucket. Un nivel menor se aplica en la renovación solo si su uso
cabe en él para entonces; si no, se queda en su nivel actual y se lo decimos.

## Cifrado { #encryption }

Toda copia se cifra antes de salir del host con una **frase de paso propia de
su instancia**: dos instancias que hacen copias en el mismo destino no pueden
leer las copias de la otra. El panel la genera al crear la instancia, y nadie
la escribe ni la ve en el panel. No la guardamos en claro y no podemos
recuperarla.

- **Dónde se guarda.** En dos sitios: la base de datos del panel, cifrada con
  la clave de cifrado del panel, y el servidor de la instancia, como la línea
  `PASSPHRASE` de `.docker/backup.env` en la carpeta de la instancia.
- **Leer las copias sin el panel.** Necesita una de las dos: una copia de la
  base de datos del panel junto con su clave de cifrado
  (`INCUBACLOUD_SECRET_KEY` en un panel autoalojado), o el
  `.docker/backup.env` de la instancia, tomado de su servidor. Sin ninguna de
  ellas, nadie puede leer las copias: ni usted, ni el panel, ni su proveedor de
  almacenamiento. En un panel autoalojado, guarde las copias del propio panel y
  una copia de su clave lejos del servidor del panel: el día en que más
  necesite las copias, puede que el panel o el host ya no existan.
- **Una instancia importada** conserva la frase de paso que ya usaba su
  servidor, así que las copias que hizo antes siguen en la misma cadena.
- **Las instancias que existían antes de la actualización** conservan la frase
  de paso de su destino, así que sus copias siguen en la misma cadena y la que
  usted tenía guardada sigue leyéndolas. Solo las instancias creadas después
  tienen una frase de paso propia, generada por el panel y que se lee como
  explica esta sección.

!!! info "IncubaCloud SaaS"
    Las copias de cada instancia se cifran con una frase de paso propia que
    genera el panel. Para obtener una copia que pueda abrir en cualquier
    sitio, use **Descargar** en la instancia: el panel la descifra por usted.
    La frase de paso está también en `.docker/backup.env`, en el servidor de
    la instancia.

## Qué vive dónde { #what-lives-where }

- **Destino de copias**: su bucket o servidor SFTP, paquetes cifrados. Nunca
  vemos los datos en bruto.
- **Base de datos de IncubaCloud**: metadatos del destino (endpoint o
  servidor, bucket, ruta) y la frase de paso de cada instancia. Las
  credenciales y las frases de paso se cifran en reposo con la clave del panel
  (`INCUBACLOUD_SECRET_KEY` en un panel autoalojado).

## Tareas habituales { #common-tasks }

- [Configurar un destino de copias](#backup-destinations)
- [Restaurar una copia de seguridad](restore.md)
- [Restaurar a cualquier minuto](any-minute.md) con la recuperación continua
- Recibir un correo cuando se completa una copia (detalle del destino → Notificaciones)
- Sustituir el destino del proyecto en una sola instancia
  (Detalle de la instancia → Copias de seguridad → Destino)

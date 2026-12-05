---
translates: 31770c4752d0
---
# Límites del servicio { #service-limits }

!!! info "IncubaCloud SaaS"
    Esta página describe el servicio alojado en incubacloud.io. Un panel que
    instale usted mismo queda detrás de lo que usted ponga delante, así que
    ninguna de estas cifras se le aplica.

Las instancias del servicio alojado se sirven a través de una CDN. Eso le da
TLS, caché y protección contra avalanchas, y trae dos límites con los que puede
toparse desde su propio Odoo.

## Una petición puede llevar como máximo 100 MB { #one-request-may-carry-at-most-100-mb }

Una sola petición HTTP no puede llevar más de **100 MB** de cuerpo. Por encima,
la CDN responde `413 Request Entity Too Large` y su Odoo nunca ve la subida.

En la práctica esto se nota cuando adjunta un archivo muy grande, o lo importa,
desde el cliente web de Odoo.

**Qué hacer en su lugar**

| Usted está… | Use |
| --- | --- |
| Restaurando un volcado de base de datos | [Restaurar una copia de seguridad](../backups/restore.md): la vía del navegador envía el archivo en trozos, de modo que el techo de 100 MB no se aplica. Para volcados muy grandes, las vías de SSH o de enlace se saltan la CDN por completo. |
| Adjuntando un documento grande | Guárdelo en un almacenamiento de objetos y adjunte el enlace, o divida el archivo. |
| Importando un archivo de datos grande | Divida la importación en varios archivos. |

## Una petición puede tardar como máximo 100 segundos { #one-request-may-take-at-most-100-seconds }

La CDN espera **100 segundos** a que su instancia empiece a responder. Si una
petición tarda más en producir su primer byte, la CDN se rinde y devuelve
`524 A timeout occurred`, aunque su Odoo suele seguir funcionando y termina el
trabajo en segundo plano.

Es un límite sobre una *sola petición*, no sobre el trabajo en sí. Aparece en
cosas como un informe sobre un rango de fechas muy grande, una importación
pesada ejecutada de forma síncrona o una consulta sin índice detrás.

**Qué hacer en su lugar**

- Reduzca el rango o el lote, y ejecute la operación en varias pasadas.
- Prefiera las acciones planificadas de Odoo para los trabajos largos: se
  ejecutan en el servidor sin que ninguna petición las espere.
- Si una operación que necesita no puede terminar de verdad en 100 segundos,
  [díganoslo](https://www.incubacloud.io/contactus): suele ser señal de que la
  operación debería pasar a un trabajo en segundo plano.

!!! note "Un 524 no significa que se perdiera el trabajo"
    Se abandonó la petición, no el trabajo. Recargue la página antes de repetir
    la operación: con bastante frecuencia se completó.

## Dónde guarda las copias el almacenamiento gestionado { #where-managed-backups-are-stored }

Si usa el **almacenamiento gestionado de copias** (el complemento de pago que
aprovisiona un bucket por usted en lugar de que usted traiga el suyo), el
bucket está en **Cloudflare R2 en la Unión Europea**: el endpoint es
`eu.r2.cloudflarestorage.com`, y los datos no salen de esa jurisdicción.

Las copias se cifran con una frase de paso propia de cada instancia antes de
salir del host, así que el proveedor de almacenamiento solo guarda texto
cifrado. Vea
[Copias de seguridad](../backups/index.md).

Si trae su propio destino, las copias viven donde viva este y esto no se
aplica.

## Terceros en el camino { #third-parties-in-the-path }

El tráfico hacia las instancias del servicio alojado lo hace pasar por un proxy
**Cloudflare**, que por tanto procesa metadatos de conexión (dirección de
origen, nombre de host, cabeceras de petición) por cuenta nuestra. Cloudflare
guarda además los buckets del almacenamiento gestionado de copias, como se
describe arriba.

Para el lado contractual (la lista completa de proveedores en los que nos
apoyamos y las condiciones de protección de datos que los rigen) vea la
[política de privacidad](https://www.incubacloud.io/privacy) y las
[condiciones del servicio](https://www.incubacloud.io/terms).

## Véase también { #see-also }

- [Restaurar una copia de seguridad](../backups/restore.md): las vías que no
  limita el tamaño de la petición.
- [Copias de seguridad](../backups/index.md): retención, cifrado y
  almacenamiento.
- [Instancias](../instances/index.md): ciclo de vida, y qué se duerme en el plan
  Free.

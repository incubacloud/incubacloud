---
translates: 5ddb6d2aeed8
---
# Límites del servicio { #service-limits }

!!! info "IncubaCloud SaaS"
    Esta página describe el servicio alojado en incubacloud.io. Un panel que
    instale usted mismo queda detrás de lo que usted ponga delante, así que
    ninguna de estas cifras se le aplica.

Su panel del servicio alojado se sirve a través de una CDN. Eso le da TLS, caché
y protección contra avalanchas, y trae los dos límites de abajo. Sus instancias
no pasan por ella: su tráfico va directo a su servidor, así que estos límites no
se aplican a su Odoo.

## Una petición puede llevar como máximo 100 MB { #one-request-may-carry-at-most-100-mb }

Una sola petición HTTP al panel no puede llevar más de **100 MB** de cuerpo. Por
encima, la CDN responde `413 Request Entity Too Large` y el panel nunca ve la
subida.

El archivo grande que puede enviar al panel es un volcado de base de datos. Para
[restaurarlo](../backups/restore.md), la vía del navegador envía el archivo en
trozos, de modo que el techo de 100 MB no se aplica. Para volcados muy grandes,
las vías de SSH o de enlace se saltan la CDN por completo.

## Una petición puede tardar como máximo 100 segundos { #one-request-may-take-at-most-100-seconds }

La CDN espera **100 segundos** a que su panel empiece a responder. Si una
petición tarda más en producir su primer byte, la CDN se rinde y devuelve
`524 A timeout occurred`.

Es un límite sobre una *sola petición*, no sobre el trabajo en sí. Los
despliegues, las reconstrucciones, las copias y las restauraciones son tareas que
ninguna petición espera, así que pueden tardar más. Si una página del panel le da
un 524, [díganoslo](https://www.incubacloud.io/contactus).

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

El tráfico hacia su panel del servicio alojado pasa por el proxy de
**Cloudflare**, que por tanto procesa metadatos de conexión (dirección de
origen, nombre de host, cabeceras de petición) por cuenta nuestra. El tráfico
hacia sus instancias no pasa por él. Cloudflare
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

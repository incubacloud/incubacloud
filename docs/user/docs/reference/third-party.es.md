---
translates: f15e224336fd
---
# Software de terceros { #third-party-software }

IncubaCloud está construido sobre software hecho por otros, y cada pieza
conserva su propia licencia. La lista completa, con cada licencia y cómo la usa
IncubaCloud, está en
[THIRD_PARTY_NOTICES.md](https://github.com/incubacloud/incubacloud/blob/19.0/THIRD_PARTY_NOTICES.md)
en el repositorio del core.

## En resumen { #in-short }

- **Odoo Community** (LGPL-3.0, Odoo S.A.) es el framework sobre el que
  funciona el panel. El panel no usa ningún módulo de Odoo Enterprise.
- **Doodba** (Apache-2.0, Tecnativa) es la imagen base de cada instancia que
  despliega el panel y de los paneles del servicio alojado, y
  **doodba-copier-template** (BSL-1.0, Tecnativa) es la plantilla a partir de
  la cual se genera el proyecto de cada instancia.
- **queue_job** (LGPL-3.0, Odoo Community Association) ejecuta las tareas en
  segundo plano del panel.
- En sus hosts, el panel instala **Traefik**, **PostgreSQL**, **WAL-G**,
  **rclone**, **Fluent Bit**, **Loki**, **VictoriaMetrics** y otras
  herramientas, tal como las publican sus autores.
- **DB-IP IP to Country Lite** (CC BY 4.0, DB-IP.com) dice al panel el país de
  las direcciones de los registros de seguridad de sus servidores cuando su
  Odoo no tiene una base GeoIP propia. El panel la descarga una vez al mes y
  consulta las direcciones en local: ninguna dirección sale del panel.

El propio código de IncubaCloud tiene una licencia aparte: vea
[Licencia](https://github.com/incubacloud/incubacloud/blob/19.0/README.md#licensing).

## Odoo Enterprise { #odoo-enterprise }

IncubaCloud despliega Odoo Community y Odoo Enterprise, pero no proporciona
Odoo Enterprise ni una licencia para él. Para desplegar Enterprise, usted
aporta su código en sus propios repositorios y necesita su propia
**suscripción de Odoo Enterprise («On-premise»)** de Odoo S.A.

## Marcas registradas { #trademarks }

Odoo es una marca registrada de Odoo S.A. IncubaCloud no está afiliada a
Odoo S.A. Doodba es un nombre de Tecnativa, usado aquí solo para describir en
qué se basa IncubaCloud.

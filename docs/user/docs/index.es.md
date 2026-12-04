---
translates: 4fb069c09bd2
---
# Documentación de IncubaCloud { #incubacloud-documentation }

**IncubaCloud** es un PaaS para Odoo: le da un plano de control para desplegar,
operar y facturar instancias de Odoo multi-tenant en su propia infraestructura
o en VPS alojados, con inicio de sesión único, copias de seguridad
automáticas, dominios propios y sin código de enlace por su parte.

Este sitio documenta la plataforma desde el punto de vista del usuario. Las
guías de inicio rápido están en [la sección `/docs` del sitio web](https://www.incubacloud.io/docs);
el resto (cada pantalla, cada opción, cada nota de resolución de problemas)
está aquí.

!!! info "Un producto, dos formas de usarlo"
    IncubaCloud es un conjunto de **módulos de Odoo que usted instala en su
    propio Odoo 19.0**: el código está en GitHub, es gratuito para instalar y
    usar, y [INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md)
    explica qué necesita. El mismo panel funciona también como **SaaS
    alojado** (incubacloud.io: alta, planes, VPS bajo demanda, almacenamiento
    gestionado de copias). El plano de control que usa a diario es el mismo en
    ambos casos. Las páginas y secciones que solo existen en el servicio
    alojado llevan una admonición *IncubaCloud SaaS* como esta.

## Por dónde empezar { #where-to-start }

<div class="grid cards" markdown>

-   :material-rocket-launch:{ .lg .middle } **¿Es nuevo aquí?**

    ---

    Recorra el alta, su primer proyecto y su primer despliegue.

    [:octicons-arrow-right-24: Primeros pasos](getting-started/index.md)

-   :material-server-network:{ .lg .middle } **Operar instancias**

    ---

    Hosts, copias de seguridad, dominios, escalado: el trabajo del día a día.

    [:octicons-arrow-right-24: Instancias](instances/index.md)

-   :material-database-arrow-down:{ .lg .middle } **¿Viene de otro sitio?**

    ---

    Traiga su proyecto desde Odoo.sh, doodba o un Odoo autoalojado.

    [:octicons-arrow-right-24: Migraciones](migrations/index.md)

-   :material-book-open-variant:{ .lg .middle } **¿Busca algo concreto?**

    ---

    Referencia de cada pantalla y función, con capturas.

    [:octicons-arrow-right-24: Referencia](reference/index.md)

</div>

## Código fuente { #source-code }

El código está en GitHub, gratuito para instalar y usar:
[github.com/incubacloud/incubacloud](https://github.com/incubacloud/incubacloud).
Para instalar el panel en su propio Odoo: [INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md).
Este sitio se construye a partir de [`docs/user/`](https://github.com/incubacloud/incubacloud/tree/19.0/docs/user)
en el mismo repositorio.

## ¿Necesita ayuda? { #need-help }

La forma más rápida de contactar con nosotros es el [formulario de contacto](https://www.incubacloud.io/contactus).
Para informar de errores y proponer funciones, abra una incidencia en
[GitHub](https://github.com/incubacloud/incubacloud/issues).

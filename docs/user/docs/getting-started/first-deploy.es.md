---
translates: c845fbfa1524
---
# Desplegar su primera instancia { #deploy-your-first-instance }

Esta guía le acompaña en el despliegue de su primera instancia de Odoo: elegir
un host y una versión de Postgres, ver el registro del despliegue en tiempo real
e instalar las aplicaciones que necesite.

!!! info "Requisitos previos"
    - Un proyecto ([cree uno](first-project.md)).
    - Un host: [su propio VPS](../hosts/connect.md) o
      [uno contratado a través de la plataforma](../hosts/hire.md).
    - Para producción, un [destino de copias](../backups/index.md#backup-destinations).

!!! warning "Antes de crear la primera instancia"
    - **Primero, producción.** Un staging es una copia de producción: hasta
      que el proyecto tiene una instancia de producción, el **+** de la
      sección de staging sigue deshabilitado. Despliegue producción y use
      después **Clonar a staging**, junto a ella en el menú lateral del
      proyecto, para obtener un staging con los datos de producción.
    - **Producción necesita un destino de copias.** Desplegarla sin ninguno se
      rechaza (*No hay destino de copias configurado para esta instancia*). Registre
      antes un destino ([Copias de seguridad](../backups/index.md#backup-destinations))
      y elíjalo en la instancia, en su proyecto, o para todas las instancias
      de producción en **Configuración → General → Destino de copias por
      defecto**.

## 1. Abra el proyecto y pulse **+** { #1-open-the-project-and-press }

En el menú lateral del proyecto, pulse **+** junto a **Producción**. El
formulario de despliegue se abre en una sola página, con secciones que se
llaman como las pestañas de la instancia: **General**, **Base de datos**,
**Red**, **Correo electrónico**, **Repositorios**, **Dependencias**,
**Recursos** y **Copias de seguridad** (**Correo electrónico** y **Copias de
seguridad** solo en producción). **Base de datos**, **Correo electrónico**,
**Dependencias** y **Recursos** empiezan plegadas bajo **Avanzado**: sus
valores por defecto sirven para la mayoría de las instancias, y un clic las
despliega. Los mismos campos están después en las pestañas de la instancia, así
que conviene familiarizarse con cada uno.

## 2. Elija el entorno { #2-pick-the-environment }

- **Producción**: la instancia que ve el cliente. Los redespliegues siguen el
  flujo de reconstrucción segura: si la nueva imagen falla su prueba de
  arranque, la versión anterior sigue sirviendo.
- **Staging**: una copia de prueba de producción: el proyecto necesita antes su
  instancia de producción. Puede tener varios. Los redespliegues pasan por la
  misma prueba de arranque.

## 3. Elija el host { #3-pick-the-host }

Seleccione uno de sus hosts registrados. La plataforma comprueba la capacidad
automáticamente e impide el sobreaprovisionamiento. Si todos sus hosts están
llenos, [contrate uno nuevo](../hosts/hire.md) o [conecte otro](../hosts/connect.md).

## 4. Versiones de Odoo y de Postgres { #4-odoo-and-postgres-versions }

La instancia ejecuta la versión de Odoo de su proyecto, que se elige en el
formulario del proyecto (**Versión de Odoo**, al crear el proyecto o más tarde
en su pestaña **General**): el panel ofrece de la 8.0 a la 20.0, y un proyecto
nuevo empieza con la más reciente (20.0) salvo que elija otra. El formulario de
despliegue no la pide: una instancia nueva toma la de su proyecto y la
conserva si el proyecto cambia después. La versión influye en qué módulos
están disponibles y en qué versiones mayores de Postgres puede elegir en la
sección **Base de datos** del formulario (en una instancia guardada como
borrador, su pestaña **Base de datos**, bajo **Más**): solo la 12 para Odoo 8.0
a 10.0, de la 12 a la 13 para 11.0 y 12.0 (13 por defecto), de la 12 a la 16
para 13.0 y 14.0 (16 por defecto), de la 12 a la 17 para 15.0 (17 por
defecto), de la 14 a la 18 para 16.0 a 19.0 y de la 16 a la 18 para 20.0, con
17 por defecto en los dos últimos rangos.

Si su proyecto tiene un repositorio conectado con `.copier-answers.yml`,
rellenamos la versión del proyecto a partir de él; aun así puede elegir otra
en el formulario del proyecto.

## 5. Elija los módulos { #5-pick-modules }

El primer despliegue deja Odoo sin aplicaciones. Cuando termine, inicie sesión
en Odoo e instale las que quiera desde **Aplicaciones** (Ventas, Facturación,
Inventario…).

Sus módulos propios, o los de OCA, vienen de repositorios, y Odoo los muestra en
**Aplicaciones** junto al resto. Añada los repositorios antes de desplegar: al
proyecto, en **Configuración → Repositorios**, o solo a esta instancia, en la
sección **Repositorios** del formulario. Vea
[qué módulos aporta un repositorio](../projects/index.md#which-modules-a-repository-brings).

## 6. Opcional: dominio propio { #6-optional-custom-domain }

Añada `app.example.com` (o cualquier dominio que controle) en **Red →
Dominios**. Su certificado es *Automático* por defecto: en un host al que sus
visitantes llegan directamente, el desplegador solicita un certificado de
Let's Encrypt y configura HTTPS. Las demás opciones se describen en
[Dominios y certificados propios](../instances/index.md#custom-domains-and-certificates).

!!! warning "El DNS debe estar listo"
    Para Let's Encrypt, el registro A o AAAA del dominio debe apuntar ya a la
    IP del host **en el momento del despliegue**; si no, la validación falla.
    Configure antes el DNS.

Si omite el dominio, la plataforma genera un subdominio bajo su dominio base
para pruebas (en el SaaS alojado: `<nombre>.<su-subdominio>.incubacloud.io`).

## 7. Pulse Desplegar { #7-hit-deploy }

Se inicia una tarea, y el panel lo indica: *Iniciado: Desplegar instancia*.
Aparece en **Actividad reciente** de la instancia; púlsela para abrir el
registro de la tarea en una pestaña nueva y seguirlo en directo. Verá los
pasos en orden:

1. Construir la imagen.
2. Arrancar la base de datos y crearla.
3. Levantar la instancia.

Cuando la tarea termina en verde, su instancia está en marcha.

Cada despliegue posterior de la instancia es una reconstrucción, y una
reconstrucción prueba la imagen nueva antes de tocar la que está en servicio:

1. Construir la imagen nueva.
2. **Prueba de arranque**: copiar la base de datos, arrancar la imagen nueva
   sobre la copia, ejecutar allí `click-odoo-update` y eliminar después la
   copia. Si falla, la reconstrucción se detiene y la instancia sigue sirviendo
   su imagen anterior. Vea [La prueba de arranque](../instances/index.md#the-boot-test)
   para saber cuánto tarda y cuánto disco necesita.
3. Actualizar los módulos cambiados en la base de datos en servicio.
4. Levantar la imagen nueva.

Vea cómo la prueba de arranque detiene un push roto mientras producción sigue
funcionando: [vea el vídeo de 98 segundos](https://youtu.be/E5u5PfTSKeo).

!!! note "¿Ya hay otra acción en curso?"
    Una instancia ejecuta una acción a la vez. Si hay otra en curso, el
    despliegue no se rechaza: espera su turno (el panel dice *En cola detrás de
    …*, y Actividad reciente lo muestra como *En cola · N por delante*) y empieza
    solo. Puede cancelarlo mientras espera. Si la acción que va delante falla,
    la cola espera hasta que reintente esa acción o descarte su alerta. Vea
    [Una acción a la vez](../instances/index.md#one-action-at-a-time).

## Compruebe que funcionó { #verify-it-worked }

- [x] La tarea muestra `Hecho` en verde.
- [x] La tarjeta de la instancia muestra `En ejecución`.
- [x] Al pulsar `Abrir` llega al inicio de sesión de Odoo.
- [x] Si fijó un dominio propio, al navegar a él se ve el mismo Odoo con HTTPS.

## Qué sigue { #what-happens-next }

- Compruebe que se ejecutan las [copias de seguridad](../backups/index.md) de
  su instancia de producción.
- Añada al resto de su equipo: en IncubaCloud SaaS, en **Usuarios**, en el menú
  lateral; en un panel que instaló usted, en Odoo, en *Ajustes → Usuarios*.
- Lea sobre los [entornos](first-project.md#environments) si va a usar
  stagings.

## Resolución de problemas { #troubleshooting }

??? note "La construcción falló: error de pip install"
    Normalmente falta una dependencia de Python para la versión de Odoo que
    eligió. Revise el registro de construcción; la línea que falla indica qué
    paquete es. Añádalo al `requirements.txt` de su repositorio y vuelva a
    desplegar.

    Cada despliegue y cada reconstrucción vuelve a leer el
    `requirements.txt` de cada uno de sus repositorios que no esté fijado a un
    commit, de modo que un paquete que añada allí se instala en la siguiente
    construcción sin tocar la lista de dependencias del proyecto. Si esa lista
    ya tiene el mismo paquete con otra versión, la construcción se detiene y
    genera en su lugar una alerta de conflicto de dependencias: ábrala y elija
    qué versión gana.

??? note "La prueba de arranque falló"
    Un script de migración de sus módulos propios lanzó un error. Revise la
    sección del registro de la prueba de arranque. Corrija la migración, haga
    push y vuelva a desplegar. Producción no se toca.

??? note "No se emitió el certificado HTTPS"
    Vuelva a comprobar la resolución DNS: `dig +short app.example.com` debe
    devolver la IP del host. Let's Encrypt tiene límites de frecuencia: si
    los alcanza, reintente pasada 1 hora.

??? note "La instancia funciona pero Odoo da errores al iniciar sesión"
    Abra `Registros` desde el detalle de la instancia. La mayoría de los
    problemas de la primera vez son extensiones de Postgres que faltan o una
    versión de Odoo que no concuerda con la de la base de datos.

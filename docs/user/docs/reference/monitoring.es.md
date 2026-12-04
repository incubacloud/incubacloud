---
translates: fa9e193425b8
---
# Monitorización { #monitoring }

Cada host que gestiona informa de su propia salud y de la de las instancias que
hay en él. No hay nada que instalar: una vez activada la observabilidad, los
hosts se inscriben solos, y todo host que no lo consigue se reintenta
automáticamente hasta que lo logra.

## Qué se mide { #what-is-measured }

**Por host**: carga, CPU, memoria y swap, cuánto esperaron sus tareas por CPU,
memoria o disco, la actividad y el rendimiento de sus discos, el tráfico de
red, la parte de todo ello que corresponde a cada instancia, y si el host
informa siquiera.

**Por instancia**: CPU y memoria de cada contenedor con sus límites, cuántas
veces la cuota de CPU la frenó, reinicios y procesos matados por falta de
memoria, disco usado por el directorio de la instancia y su tráfico HTTP:
peticiones por segundo, errores del servidor y latencia.

**Bajo demanda**: cuando lo pide, desde la pestaña **Métricas** de la
instancia: qué está haciendo su base de datos (sesiones, bloqueos, conexiones)
y adónde fue el tiempo de Odoo (rutas más lentas, acciones planificadas,
workers detenidos por un límite), leído del host y nunca guardado.

**Por petición**: el proxy registra además quién pidió qué. Eso es lo que
muestra el panel *Peticiones recientes* de una instancia: IP del cliente,
método, ruta y código de respuesta. Las métricas le dicen que una instancia
está bajo carga; solo esto le dice qué se le está haciendo.

## Dónde mirar { #where-to-look }

**Una instancia con problemas** → ábrala y vaya a la pestaña **Métricas**. Es
el sitio adecuado durante un incidente: dice con claridad qué recurso falta,
desde cuándo, compara la instancia con sus vecinas del mismo servidor, lee bajo
demanda lo que hacen su base de datos y su registro de Odoo, y debajo lista las
peticiones que le llegan ahora mismo.

**Un servidor** → ábralo en **Hosts** y vaya a su pestaña **Métricas**: qué
falta, qué instancia lo usa, sus discos, red y peticiones.

**Toda la flota** → la entrada **Monitorización** de la barra lateral, junto a
Hosts: **Flota** para todos los servidores a la vez, **Hosts** para el tablero
de un servidor. Aparece cuando la observabilidad está activada y hay una
central.

Para saber qué significa cada gráfico, cómo es uno sano y qué comprobar cuando
no lo es, vea [Paneles de monitorización](monitoring-panels.md).

**¿Se está monitorizando un host?** → su página lo dice con claridad: informa,
agentes instalados pero aún sin datos, instalación fallida y reintentándose, o
aún no inscrito.

Ambas vistas necesitan el rol de `desarrollador` o superior.

## Alertas { #alerts }

Las reglas son datos, no código: los umbrales se pueden ajustar sin una
versión. Las reglas incluidas cubren un host que dejó de informar, un disco
casi lleno, memoria casi agotada, saturación sostenida de CPU, un host cuyo
disco o memoria hace esperar a sus tareas, una instancia que dejó de informar
de contenedores, una instancia que devuelve errores del servidor, una instancia
frenada por su cuota de CPU, y un proceso del Odoo, la base de datos o el
contenedor de correo de una instancia matado por falta de memoria. Un host sin
memoria y un proceso matado son críticas.

Cada instancia se comprueba además cada cinco minutos: su Odoo por encima del
95 % de su límite de memoria durante treinta minutos lanza una advertencia, y
también más de doce workers de Odoo reciclados por memoria en una hora. Vea
[Memoria y recursos](../instances/resources.md) para saber qué fija el panel
para que Odoo se mantenga por debajo de su límite.

Los servidores que envían sus [registros de seguridad](../hosts/security.md)
lanzan además alertas de seguridad: un inicio de sesión, un comando `sudo` o un
cambio que el panel no hizo, fuerza bruta por SSH o por el inicio de sesión
web, bloqueos que no se sostienen y registros que dejan de llegar. Vea
[Alertas de seguridad](security-alerts.md).

Las alertas llegan por los mismos canales que todo lo demás (en la aplicación,
correo, Telegram o webhook, según lo configurado).

Una instancia cuyo plan la duerme cuando no se usa **no** lanza una alerta de
«dejó de informar». Dormir detiene sus contenedores a propósito, y alertar de
ello cada noche enseñaría a todos a ignorar la alerta que importa.

## Qué necesita para que funcione { #what-you-need-for-it-to-work }

**En el SaaS de IncubaCloud**: nada. Las métricas se configuran solas
al crear su panel, y los hosts que añada después se inscriben solos.

**Autoalojado**: una decisión: cuál de sus hosts ejecuta la pila central.
Configuración → Monitorización, elija el host en *Dónde corre la central* y
pulse *Activar la observabilidad*. Los endpoints y credenciales se rellenan
solos.

### Dónde ejecutar la central { #where-to-run-the-central }

La central se instala siempre en un servidor que gestiona el panel: añadido al
panel, con la Configuración completa (Full Setup) ya ejecutada en él. **Recomendamos un servidor propio**: se
puede endurecer sin tocar nada más, y no compite con Odoo por los recursos.
Un servidor compartido con instancias de Odoo que gestiona el panel también
sirve. El servidor en el que se ejecuta el propio panel no se admite.

Añada el servidor al panel como cualquier otro, ejecute **Preparar servidor** en
él y active después la observabilidad sobre él. La central no instala ningún
proxy propio: cuando la publica con un nombre público, usa el que Configuración completa
deja en todo servidor gestionado, de modo que un servidor que no ha pasado por
Configuración completa rechaza la tarea y lo dice.

Cuando elige un servidor, una nota bajo él dice si la central cabe allí: disco
libre para su número de servidores y su retención, memoria y núcleos, a partir
de lo que el servidor midió por última vez. Es un consejo; no se rechaza nada
por ello.

### El servidor de la central guarda su historial { #the-centrals-server-keeps-your-history }

El servidor que ejecuta la central guarda el historial de métricas y los
registros de seguridad, así que el panel no lo eliminará ni archivará, y
*Activar la observabilidad* en otro servidor se rechaza mientras la central
funcione. En *Dónde corre la central* tiene dos salidas, y cada una le pide
confirmación:

- **Empezar una central vacía** en otro servidor: el panel pasa a una central
  nueva y vacía. La antigua se queda en su servidor con el historial, sin leer;
  después puede eliminar ese servidor.
- **Retirar la central (se pierde el histórico)**: para una central cuyo
  servidor ya no existe, o cuando se va su único servidor. El panel la olvida y
  la observabilidad se desactiva; vuelva a activarla en otro servidor cuando
  quiera.

Para conservar el historial al cambiar de servidor, vea *Dónde corre la
central* en la [guía de operaciones](https://github.com/incubacloud/incubacloud/blob/19.0/docs/observability-operations.md#where-the-central-runs).

### El nombre público de la central { #the-centrals-public-name }

Cuando escriben en la central servidores distintos del suyo, la central
necesita un nombre público, por ejemplo `metrics.example.com`:

1. Dé al servidor de la central un puerto directo (9443, por ejemplo) y
   ejecute Configuración completa en él.
2. Cree un registro A para el nombre que apunte a ese servidor, **sin proxy de
   CDN y sin registro AAAA**.
3. En Configuración → Monitorización → *Avanzado…*, escriba el nombre en
   *Nombre público de la central*, deje activado *Un solo camino, sin CDN*,
   guarde y active la observabilidad en ese servidor.

La central responde entonces en `https://metrics.example.com:9443`, con un
certificado que su panel firma y renueva por sí mismo; sus servidores confían
en él solo para la central. El panel y los agentes pasan al nombre cuando
responde desde el servidor de la central: hasta entonces la nota bajo el nombre
dice qué registro espera, y *Comprobar ahora* lo comprueba de nuevo.

*Quién puede escribir en la central* decide quién puede llegar a ese puerto:
solo los servidores de su panel, por su dirección (el valor por defecto), o
cualquier dirección con su credencial, para servidores tras NAT o cuya
dirección cambia. Si uno de sus servidores no puede escribir, el panel lanza
una alerta con la dirección con la que sale ese servidor y la dirección que el
panel tiene para él.

### Alojado en Odoo.sh { #hosted-on-odoosh }

Odoo.sh no le deja ejecutar la central, así que un panel instalado allí
necesita un servidor de métricas propio: un servidor aparte, registrado y
preparado como se describe arriba, elegido en *Dónde corre la central*. Lo
mismo vale para cualquier panel autoalojado que no pueda ejecutar la central a
su lado. En el SaaS de IncubaCloud la central está incluida para sus tenants.

Si tiene hosts distintos del que ejecuta la central, dé a la central un nombre
público ([arriba](#the-centrals-public-name)): la dirección local que rellena
el botón solo es accesible desde el propio host de la central.

## Lo que no está aquí { #what-is-not-here }

Las cifras de base de datos por instancia a lo largo del tiempo (conexiones,
ratio de aciertos de caché, bloqueos) no se grafican ni generan alertas:
**Consultas ahora** en la pestaña Métricas las lee cuando usted lo pide. No hay
sondas sintéticas desde fuera.

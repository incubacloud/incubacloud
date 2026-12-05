---
translates: 0b6a50e18717
---
# Almacenamiento y los repositorios que necesita una instancia { #storage-and-the-repositories-an-instance-needs }

La tarjeta **Almacenamiento** de la pestaña **Resumen** de una instancia
muestra cuánto espacio ocupa: el tamaño de su base de datos y de su filestore,
cómo ha cambiado cada uno en los últimos 30 días y un gráfico de los últimos
90 días. **Detalles** abre la evolución (90 días o 2 años), las diez tablas
más grandes y los módulos instalados en la instancia, cada uno con el
repositorio del que viene su código.

Quien puede ver la instancia puede leer la tarjeta. **Medir ahora**
requiere el rol Consultor o superior.

## Cuándo mide el panel { #when-the-panel-measures }

- **Cada día**, en cada instancia desplegada que está en marcha. Una instancia
  parada o dormida no se despierta para medirla: su tarjeta conserva la última
  lectura con su fecha, y **Medir ahora** indica que antes hay que iniciar la
  instancia.
- **Cuando usted lo pide**, con **Medir ahora**, o con la herramienta
  `measure_instance_storage` de un [agente](../agents/index.md) o del
  asistente.
- **Después de una restauración, un refresco o una mudanza**, porque la base de
  datos se ha sustituido.

Una medición es un trabajo en segundo plano que no aparece en la lista de
trabajos de la instancia. Si hay un trabajo suyo en marcha en la instancia, la
medición espera a que termine, así que nunca retrasa un despliegue ni una
reconstrucción.

## Qué guarda y durante cuánto tiempo { #what-it-keeps-and-for-how-long }

| Qué | Se guarda |
| --- | --- |
| Cada lectura | 90 días |
| Una lectura por semana | hasta 2 años (730 días) |
| Los módulos y la lista de tablas | solo la última lectura |

El gráfico necesita un punto por día durante 90 días y uno por semana más
allá: datos más finos de meses antiguos solo costarían almacenamiento en el
panel. La lista de módulos describe la instancia tal como está hoy, así que no
vale la pena guardar una anterior.

## Límites de una lectura { #limits-of-a-reading }

La medición lee la instancia; nunca la cambia, y está pensada para que no se
note en el servidor.

| Límite | Valor | Por qué |
| --- | --- | --- |
| Consultas a la base de datos | 30 segundos cada una, y 5 segundos esperando un bloqueo | Una tabla que se está reconstruyendo no debe retener la lectura ni hacer esperar a su propio trabajo. La lectura se descarta y se vuelve a intentar al día siguiente. |
| Filestore | 120 segundos, con la prioridad de CPU y de disco más baja | Contar ficheros es el único paso costoso. Con cientos de miles de ficheros puede no terminar: el tamaño de la base de datos se guarda igualmente, y la tarjeta indica que el filestore tardó demasiado. |
| Tablas listadas | las 10 más grandes | La tarjeta señala lo que crece; no es un catálogo. |
| Módulos leídos | hasta 5.000, y 512 KB de salida en total | Un límite para que una base de datos dañada u hostil no pueda llenar el panel. Una lectura que lo supera se rechaza entera. |
| Nombres | letras, dígitos y unos pocos signos | Los nombres de tablas y módulos vienen de su base de datos; una entrada con cualquier otro nombre se deja fuera, y el resto de la lectura se guarda. |

Una lectura que falla no guarda nada ni genera ninguna alerta. La tarjeta le
avisa cuando la instancia está en marcha y su última lectura tiene más de
**3 días**, es decir, tres días seguidos de fallos.

## Módulos instalados que ningún repositorio sirve { #installed-modules-that-no-repository-serves }

Cada módulo instalado en la instancia viene del núcleo de Odoo, del código
privado de la propia instancia o de una de sus líneas de repositorio. La
tarjeta tiene dos avisos sobre ellos, cada uno con su lista:

- **No están en los repositorios.** Módulos instalados desde un repositorio
  que las líneas ya no sirven: después de **Refrescar desde producción**, por
  ejemplo, cuando producción tiene más módulos que los repositorios del
  staging. La siguiente reconstrucción de esa instancia fallaría. **Ajustar a
  lo instalado** aparece a su lado.
- **Sin código en esta instancia.** Módulos instalados en la base de datos cuyo
  código la instancia no tiene en absoluto. Ningún cambio de las líneas puede
  ajustarlos: añada el repositorio que los contiene o desinstálelos en Odoo.

### El panel rechaza un cambio que lo provocaría { #the-panel-refuses-a-change-that-would-cause-it }

Guardar los repositorios de una instancia (la pestaña **Repositorios**,
**Sincronizar con proyecto**, la API y los agentes por igual) se rechaza
cuando las nuevas líneas dejarían fuera un módulo que está instalado y que las
líneas actuales sí sirven. El mensaje nombra los módulos con su repositorio y
cuándo se leyeron los módulos por última vez:

> Estos cambios dejan fuera módulos instalados en esta instancia:
> web_responsive (web), sale_order_type (sale-workflow). Su siguiente
> reconstrucción fallaría. Desinstálelos antes en Odoo o manténgalos en su
> repositorio.

Cuando lo rechaza, no se escribe nada. Tres cosas que conviene saber:

- Solo se rechaza lo que el cambio deja fuera y antes no lo estaba. Una
  instancia que ya tiene el problema puede seguir guardando otros cambios.
- La decisión usa la última lectura. Una instancia que nunca se ha medido, o
  cuya base de datos se acaba de sustituir, no se comprueba hasta que se mide.
- Los módulos propios de Odoo, los privados, los que solo existen en la base
  de datos y los que no tienen código nunca forman parte de la regla.
  Enterprise es una línea como cualquier otra.
- Otra línea sirve un módulo solo si su lista lo nombra. Un patrón como
  `web_*` cubre solo módulos de su propio repositorio, como en `addons.yaml`,
  y una lista que es solo `*` significa todos sus módulos.

Cuando mueve un módulo a un repositorio que la instancia ya lista con todos
sus módulos, el panel no lee ese repositorio: reconstruya primero y vuelva a
leer los módulos. Nombrar el módulo en la lista de ese repositorio no sirve,
porque esa lista sirve todos sus módulos y nombrar solo algunos deja fuera el
resto de los instalados. Cuando el panel no puede leer el repositorio que
sustituye a otro, por ejemplo uno privado al que no tiene acceso, nombre los
módulos en su línea.

En el panel, de Jefe de proyecto hacia arriba, el rechazo también ofrece
**Guardar igualmente**: pregunta una vez más, guarda las líneas y anota en el
registro de auditoría quién guardó, la instancia, los módulos que quedaron
fuera y la lectura en la que se basó.

Un agente que lo intenta con `update_instance` recibe el mismo mensaje y un
campo `coverage` con los módulos, la antigüedad de la lectura y si la
instancia se puede volver a leer. Los agentes no pueden guardar saltándose el
rechazo.

### Ajustar a lo instalado { #fit-to-installed }

En la pestaña **Repositorios**, **Ajustar a lo instalado** propone, para cada
repositorio, la lista de los módulos instalados desde él, de modo que la
instancia construya solo lo que usa. Muestra la diferencia por repositorio,
usted elige cuáles aplicar, y el cambio pasa por la misma comprobación que
cualquier otro guardado y surte efecto en la siguiente reconstrucción. Un
repositorio del que no hay nada instalado se ofrece para quitarlo, sin marcar
por defecto.

Si la última lectura tiene más de **10 minutos**, primero mide: la propuesta y
la comprobación usan la misma lectura, y una lista de anoche dejaría fuera lo
instalado hoy.

!!! warning "Una lista más corta es un compromiso"
    Después de ajustar, Odoo solo ve los módulos de la lista. Para instalar
    otro más adelante, añádalo antes aquí a su repositorio y reconstruya. Los
    módulos puente que se instalan solos dejarán de aparecer salvo que los
    añada.

## Véase también { #see-also }

- [Registros](logs.md)
- [Memoria y recursos](resources.md)

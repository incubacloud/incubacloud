---
translates: a3a74dfcdf6c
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
  staging. La siguiente reconstrucción de esa instancia fallaría.
- **Sin código en esta instancia.** Módulos instalados en la base de datos cuyo
  código la instancia no tiene en absoluto. Ningún cambio de las líneas puede
  ajustarlos: añada el repositorio que los contiene o desinstálelos en Odoo.

## Véase también { #see-also }

- [Registros](logs.md)
- [Memoria y recursos](resources.md)

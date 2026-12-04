---
translates: d2a90a8f72fa
---
# Memoria y recursos { #memory-and-resources }

**Detalle de la instancia → Más → Recursos** fija cuánta memoria y CPU puede
usar cada contenedor de la instancia: Odoo, la base de datos, las copias de
seguridad y el relé de correo. Cuando un contenedor alcanza su límite de
memoria, el sistema mata un proceso, por lo que el panel dimensiona también
Odoo y PostgreSQL para mantenerse dentro de esos límites.

## Lo que el panel configura por usted { #what-the-panel-sets-for-you }

Cuando despliega o reconstruye una instancia, el panel deriva estos ajustes a
partir de sus límites de memoria:

| Ajuste | A partir de | Valor |
| --- | --- | --- |
| `limit_memory_soft` de Odoo | El límite de memoria de Odoo | 60 %, entre 640 MiB y 2048 MiB |
| `limit_memory_hard` de Odoo | El límite de memoria de Odoo | 150 %, entre 1536 MiB y 2560 MiB |
| `shared_buffers` de PostgreSQL | El límite de memoria de la base de datos | una cuarta parte, al menos 16 MB |
| `work_mem` de PostgreSQL | El límite de memoria de la base de datos | una dieciseisava parte, entre 4 MB y 64 MB |
| `effective_cache_size` de PostgreSQL | El límite de memoria de la base de datos | la mitad, al menos 32 MB |

Por ejemplo, con los valores por defecto (Odoo 2g, base de datos 1g): cada
proceso de Odoo se recicla al pasar de 1228 MiB y se detiene en 2560 MiB, y
PostgreSQL funciona con `shared_buffers = 256MB`, `work_mem = 64MB` y
`effective_cache_size = 512MB`. Una instancia sin límite de memoria conserva
los valores por defecto de Odoo y de PostgreSQL. Los límites de Odoo se
fijan solo cuando Odoo ejecuta workers (`workers` por encima de 0 en
**Configuración de Odoo**; un staging ejecuta siempre tres): sin workers, Odoo
mide el límite blando sobre todo el servidor y se reiniciaría una y otra vez.

**Por qué.** Los valores por defecto del propio Odoo (2 GiB blandos y 2,5 GiB
duros por worker) son más de lo que suele tener un contenedor entero, así que
ningún worker se reciclaba nunca: cada uno crecía un poco cada día, sobre todo
durante las tareas nocturnas, y la instancia quedaba cerca de su límite hasta
un reinicio. Con `limit_memory_soft`, un worker que crece más allá termina la
petición que está atendiendo y es sustituido por uno nuevo; usted no lo nota.
Los mínimos existen porque Odoo mide el límite blando contra el tamaño virtual
de un proceso, que es mayor que la memoria que realmente usa, y porque los
informes PDF se ejecutan dentro del límite duro. Los ajustes de PostgreSQL
sustituyen un `work_mem` de 512 MB, que permitía que una sola consulta grande
tomara más memoria de la que tiene el contenedor de la base de datos.

## Cuándo se aplica { #when-it-applies }

En el siguiente **Desplegar** o **Reconstruir**. Guardar un nuevo límite de
memoria no cambia nada en el servidor hasta entonces. La reconstrucción
reinicia Odoo, y la base de datos también cuando cambian sus ajustes: unos
segundos, tras los cuales Odoo se reconecta solo.

## Usar sus propios valores { #using-your-own-values }

- **Odoo:** escriba `limit_memory_soft` o `limit_memory_hard`, en bytes, en
  **Detalle de la instancia → Configuración de Odoo**. Si hay alguno de los
  dos, el panel no fija ninguno y se aplican los suyos tal como los escribió.
  `0` desactiva un límite.
- **PostgreSQL:** ejecute `ALTER SYSTEM SET work_mem = '128MB';` y después
  `SELECT pg_reload_conf();` en la base de datos de la instancia
  (`shared_buffers` necesita reiniciar la instancia). Se guarda en los propios
  datos de la base de datos y sobrevive a las reconstrucciones, pero no a un
  traslado a otro servidor ni a una restauración en otra instancia, que copian
  la base de datos y no los ajustes de su servidor: vuelva a fijarlo allí.
  `ALTER SYSTEM RESET work_mem;` vuelve al valor del panel.

## Alertas de memoria { #alerts-about-memory }

- **Memoria alta:** el contenedor de Odoo por encima del 95 % de su límite
  durante 30 minutos.
- **Workers reciclados por memoria:** más de 12 workers de Odoo sustituidos en
  una hora por superar `limit_memory_soft`. La instancia funciona, pero sus
  workers alcanzan el límite en cuanto se calientan y las peticiones caen a
  menudo en uno nuevo: suba el límite de memoria de Odoo en **Recursos**, o
  fije un `limit_memory_soft` más alto en **Configuración de Odoo**.
- **Sin memoria:** el sistema mató un proceso en el contenedor de Odoo, de la
  base de datos o del correo por falta de memoria. Esta es crítica: algo se
  detuvo a medias. Suba el límite del contenedor en **Recursos**, o busque la
  operación que necesitaba tanto.

La base de datos no tiene alerta por porcentaje: la mayor parte de lo que usa
es caché, que se libera cuando hace falta, así que siempre marca cerca de su
límite.

Vea [Monitorización](../reference/monitoring.md) para saber adónde llegan las
alertas.

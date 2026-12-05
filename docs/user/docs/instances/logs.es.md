---
translates: 72b1ed48480c
---
# Registros { #logs }

Cada instancia mantiene dos clases de registro, y el panel lee ambas desde
**Detalle de la instancia → Registros**.

## El registro de Odoo se guarda día a día { #odoos-log-is-kept-day-by-day }

Odoo escribe su registro en un archivo del host de la instancia, y ese archivo
se rota cada noche en un archivo con fecha por día. Dispone de:

- **Hoy (en vivo)**: el registro tal como se está escribiendo, actualizado
  cada pocos segundos mientras **▶ En vivo** está activado.
- **Un archivo por cada día anterior**, durante el tiempo que permita su
  ventana de retención (60 días por defecto).

Esto es lo que importa cuando nota un problema días después: el registro del
día en que ocurrió sigue ahí. Sobrevive a las reconstrucciones: una
reconstrucción sustituye los contenedores de la instancia, y lo que solo se
guarda dentro de un contenedor se va con ellos.

## Encontrar el día { #finding-the-day }

El selector de día (**Elija un día…**) filtra mientras escribe: escriba `08-17` y solo quedan los
días que coinciden. **◀** y **▶** avanzan de día en día, que es la forma más
rápida de mirar alrededor de un incidente.

Cuando no sabe la fecha, escriba lo que busca en el cuadro **Filtrar registros…** y pulse
**Intro**. El panel busca en *todos* los días archivados del host y le dice
cuáles lo mencionan, con el número de coincidencias, y los marca en el
selector de día. Pulse el mensaje del pie para saltar directamente a la
coincidencia más reciente.

Buscar dentro de un día que ya tiene abierto también se ejecuta en el host,
así que un filtro sobre un día grande devuelve solo las líneas que coinciden.

## Descargar un día { #downloading-a-day }

**⤓ Descargar** le entrega el día seleccionado como un archivo comprimido, listo
para buscar con grep en local o para adjuntar a una incidencia. Los archivos
muy grandes se truncan en el tope de descarga de la plataforma.

## Los demás contenedores { #the-other-containers }

Los contenedores de la base de datos, de copias de seguridad y de correo siguen
registrando de la forma habitual (el registro propio de Docker, limitado para
que no puedan llenar el disco del host). Elíjalos en el selector de servicio;
muestran su salida más reciente, no un archivo por día.

## Quién puede leer los registros y qué se registra { #who-can-read-logs-and-what-is-recorded }

Leer los registros requiere el rol de desarrollador o superior, y solo ve
las instancias a las que ya tiene acceso.

El acceso a los registros se anota en el registro de auditoría de la instancia
(**Detalle de la instancia → Más → Logs de auditoría**):

- abrir el visor de registros de una instancia,
- buscar en todos los días archivados (se anota el término buscado),
- descargar un día.

Las actualizaciones rutinarias de la cola en vivo no se anotan: una entrada
cada pocos segundos enterraría las que importan.

## Límites { #limits }

Leer registros cuesta trabajo al host de la instancia, así que la plataforma
lo acota. Su operador puede ajustar todo esto en **Configuración → Logs y
retención → Logs de las instancias** y **Configuración → Límites de
peticiones**:

| Límite | Por defecto | Qué hace |
|---|---|---|
| Archivo de logs de Odoo | 60 días | Cuántos días se conservan por instancia |
| Tope de descarga | 64 MB | La descarga más grande que se sirve (comprimida) |
| Búsqueda: días recorridos | 60 | Cuántos días lee una búsqueda entre días |
| Tiempo máximo de búsqueda | 30 s | Cuándo se corta una búsqueda (lo dice) |
| Lecturas de registro por usuario | 60/min | Cola en vivo, listado de días, abrir un día |
| Búsquedas y descargas de registros por usuario | 6/min | Las costosas |

Si una búsqueda se corta por su tiempo máximo, el panel lo dice en lugar de
informar de «sin coincidencias»: los días a los que aún no había llegado
simplemente se desconocen, no están vacíos.

## Cuando algo va mal { #when-something-is-wrong }

Si el visor de registros no ofrece ningún día, la instancia no se ha
reconstruido desde que se introdujeron los registros por día: su próxima
reconstrucción inicia el archivo. Su operador recibe además una alerta si una
instancia deja de escribir en su archivo de registro o si la rotación diaria
deja de ejecutarse.

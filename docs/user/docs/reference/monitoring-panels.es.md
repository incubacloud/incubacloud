---
translates: eaa5ca55d7ba
---
# Paneles de monitorización { #monitoring-panels }

Qué muestra cada gráfico, cómo es uno sano y qué hacer cuando tiene mala
pinta. Para saber qué se mide y cómo activarlo, vea
[Monitorización](monitoring.md).

El panel dibuja cada gráfico por sí mismo a partir de la central de métricas.
Un tablero se abre con la última hora y se actualiza cada 45 segundos; elija
`6 h`, `24 h` o `7 d` encima para distinguir un pico de una tendencia, o
arrastre sobre cualquier gráfico para ampliar todos a esa ventana (**Quitar el
zoom** devuelve el rango).

!!! tip "Las alertas vigilan por usted"
    Donde una tarjeta dice *esto genera alerta*, no necesita mantener la página
    abierta: la regla se comprueba cada cinco minutos y le llega por sus
    [canales de notificación](notifications.md). Las tarjetas sin esa nota son
    para que usted las lea.

## Flota { #fleet }

Abra **Monitorización** en la barra lateral; **Flota** es la primera vista.
Responde a «¿hay algo mal en alguna parte?» y no necesita selección. Muestra
los servidores de su panel (*Sus servidores*) y los de nadie más, también en el
panel que ejecuta la central de métricas.

Las cifras de arriba:

| Cifra | Qué muestra | Sano |
| --- | --- | --- |
| **Servidores que informan** | Servidores que enviaron una muestra en los últimos cinco minutos | El número de servidores que gestiona |
| **Disco raíz por encima del 90 %** | Servidores cuyo disco raíz está casi lleno | `0` |
| **Memoria por encima del 92 %** | Servidores casi sin memoria | `0` |
| **Esperando más del 20 % del tiempo** | Servidores cuyas tareas esperaron CPU, memoria o disco más de una quinta parte del tiempo | `0` |
| **Instancias desplegadas** | Instancias instaladas en sus servidores, despiertas o dormidas | Su número de instancias |
| **Instancias en marcha** | Instancias con Odoo funcionando ahora mismo | Su número de instancias, menos las dormidas |
| **Alertas activas** y **Alertas de seguridad activas** | Las alertas abiertas de este panel | `0` |

**Servidores más ocupados.** Cuatro gráficos, los diez servidores más altos en
cada uno: **Carga por núcleo** (la carga media de 15 minutos sobre los núcleos:
por debajo de `1` es cómoda, sostenida por encima de `2` es un servidor que no
da abasto; *esto genera alerta*), **Memoria en uso** y **Disco raíz en uso**
(con alerta al 92 % y al 90 %), y **Disco ocupado** (la parte del tiempo en que
el disco más ocupado del servidor tuvo trabajo).

**¿Informan los servidores?** Una tarjeta junto a los gráficos, con un carril
por servidor, verde por cada paso de la ventana con muestra y rojo donde no la
hubo. Un carril que se pone rojo significa que la máquina está caída, o solo su
agente: *esto genera alerta* tras cinco minutos. Los servidores con un silencio
van primero; un servidor abre su tablero.

**Seguridad.** Solo cifras, sin direcciones ni usuarios: inicios de sesión SSH
fallidos y bloqueos en la última hora y por hora a lo largo de la ventana, los
servidores sometidos a fuerza bruta por SSH y las instancias sometidas a fuerza
bruta en el inicio de sesión web ahora (contados con los mismos umbrales que
sus [alertas](security-alerts.md)), los servidores cuyos registros de seguridad
no llegan o están desactivados, los que no están endurecidos y sus servidores
con alertas de seguridad abiertas. Debajo, sus servidores que conviene mirar,
los peores primero, cada uno con lo que tiene; un administrador abre desde ahí
su vista Seguridad.

## Hosts { #hosts }

En **Monitorización**, **Hosts** muestra el tablero de un servidor: elíjalo con
el selector **Host**, que empieza en su primer servidor. El mismo tablero es la
pestaña **Métricas** de la página de un servidor (**Hosts**, y después el
servidor).

### ¿Qué está pasando? { #what-is-happening }

Una tarjeta con las cifras del servidor (núcleos, memoria, disco raíz) y un
veredicto sobre sus últimos 15 minutos, con la instancia que hay que mirar
cuando una tiene la culpa:

| Dice | Porque | Qué hacer |
| --- | --- | --- |
| La memoria está al N %, y qué instancia usa más | Memoria en uso por encima del 92 % | Baje los workers o la memoria de esa instancia, o mueva una instancia a otro servidor |
| Las tareas esperan memoria | El kernel informa de esperas de memoria más del 10 % del tiempo | Mueva una instancia o dé más memoria al servidor |
| El disco raíz está lleno al N %, y el directorio de instancia más grande | Disco raíz por encima del 90 % | Libere espacio o amplíe el disco: un disco lleno detiene todas las instancias |
| El servidor está saturado, y qué instancia usa más CPU | Carga por núcleo por encima de 2 | Vea la propia pestaña **Métricas** de esa instancia |
| El disco es el cuello de botella | El kernel informa de esperas de disco más del 20 % del tiempo | Espere a que termine una copia o una migración; si no, el servidor necesita un disco más rápido |
| Normal | Nada de lo anterior | — |

Debajo, hace cuánto enviaron los agentes del servidor su última muestra, en
ámbar pasados cinco minutos.

### Carga y memoria { #load-and-memory }

**Carga por núcleo** durante el último minuto y los últimos 15 minutos.
**Esperando recursos**: la parte del tiempo en que alguna tarea del servidor
esperó CPU, memoria o disco, tal como lo cuenta el kernel; esto es lo que hace
lentas a las instancias aunque ningún porcentaje parezca lleno. **Memoria en
uso**, y la parte del swap en uso en un servidor que lo tiene.

### ¿Qué instancia lo usa? { #which-instance-uses-it }

**CPU por instancia** y **Memoria por instancia**, apiladas de modo que la
línea superior es el total del servidor; pasadas nueve instancias, el resto se
suma como *otras*. **Ahora mismo** lista todas las instancias del servidor en
los últimos cinco minutos, la más ocupada primero, cada una nombrada con su
proyecto (`proyecto/instancia`), como la nombran los gráficos: CPU (100 % es un
núcleo), memoria, el tamaño de su directorio, de su base de datos y de su
filestore, sus conexiones de base de datos frente a su máximo (y cuántas
esperan un bloqueo, cuando alguna lo hace), peticiones por segundo y si
funciona. Una instancia que puede abrir enlaza con su página. Los tamaños se
miden cada diez minutos, el filestore una vez por hora en un servidor de menos
de 6 GB de memoria; las conexiones cada minuto. Cuando el servidor no pudo
admitir el programa que lee las conexiones, la tabla dice *Recolector de base
de datos no instalado* y la última instalación de agentes del servidor dice por
qué.

### Disco { #disk }

**Disco raíz en uso** (con alerta al 90 %), **Disco ocupado** por disco,
**Rendimiento del disco** leído y escrito, y **Directorio por instancia**,
medido cada diez minutos. Cuando el disco raíz sube, el último nombra al
culpable, normalmente una base de datos que ha crecido o copias guardadas en
local, vea [Copias de seguridad](../backups/index.md).

### Red y peticiones { #network-and-requests }

**Red** recibida y enviada por el propio enlace del servidor, **Peticiones por
instancia** en el proxy del servidor, y **Tiempo de petición por instancia**
(p95: el 95 % de las peticiones terminaron más rápido que la línea). Un p95 que
sube mientras las peticiones se mantienen planas es el interesante: la misma
carga cuesta más de atender.

!!! info "IncubaCloud SaaS"
    Una instancia en un plan que se duerme cuando no se usa detiene sus
    contenedores a propósito. Desaparece de estos gráficos mientras duerme y
    **no** lanza ninguna alerta por ello.

### Seguridad { #security }

La pestaña **Métricas** del servidor alterna entre *Rendimiento*, las tarjetas
de arriba, y *Seguridad*: sus inicios de sesión, `sudo`, bloqueos, cambios en
los archivos vigilados y los inicios de sesión web fallidos de sus instancias,
con tablas de direcciones para administradores. Qué muestra y quién ve qué:
[Registros de seguridad](../hosts/security.md#the-security-view).

## La pestaña Métricas de una instancia { #an-instances-metrics-tab }

Abra una instancia y vaya a **Métricas**. La pestaña es un diagnóstico de esa
instancia, ya fijada a ella y a su host: nada que seleccionar. Se lee de arriba
abajo como las preguntas que se hacen cuando una instancia va lenta.

### ¿Qué está pasando ahora? { #what-is-happening-now }

Una tarjeta con un borde de color (verde, ámbar o rojo) y unas frases sobre los
últimos 15 minutos: qué recurso falta y qué hacer al respecto. Las frases salen
de reglas fijas sobre los gráficos de abajo, con estos umbrales:

| La tarjeta dice | Cuándo |
| --- | --- |
| Odoo está frenado por su cuota de CPU | Su cuota negó CPU a Odoo más del 25 % del tiempo |
| El servidor está saturado y la mayor parte va a otra instancia | La carga del servidor está por encima de 2 por núcleo y otra instancia usa más de la mitad de la CPU del servidor |
| Falta memoria | Las tareas del servidor esperaron memoria más del 10 % del tiempo, o el kernel mató un proceso de esta instancia por falta de memoria, en los últimos 15 minutos |
| El disco del servidor es el cuello de botella | Las tareas del servidor esperaron disco más del 20 % del tiempo |
| Las peticiones tardan sin usar CPU ni la base de datos | El p95 del proxy está por encima de 2 segundos mientras Odoo y la base de datos usan cada uno menos del 30 % de un núcleo: normalmente una llamada a un servicio externo |
| Odoo se reinició hace N minutos | El contenedor de Odoo arrancó en los últimos 15 minutos |
| Ningún recurso parece saturado | Nada de lo anterior |

Ampliada hacia el pasado, la tarjeta no juzga: lee solo los últimos 15 minutos
hasta ahora. Los botones de debajo le llevan a **Consultas ahora**, **Rutas
lentas** y **Peticiones recientes**.

### ¿Desde cuándo? { #since-when }

**Tiempo de petición** (p50 y p95) y **Peticiones** (por segundo, con los
errores del servidor en rojo), medidos en el proxy solo para esta instancia.
Elija `1h`, `6h`, `24h` o `7d` (se abre en `1h`); arrastre sobre cualquier
gráfico, con el ratón o con un dedo moviéndose de lado, para ampliar todos los
gráficos a esa ventana, y *Quitar el zoom* para volver. `1h` y `6h` se
actualizan cada 45 segundos mientras la pestaña está abierta.

Dos marcas recorren los gráficos: un punto azul (●) donde se reinició un
contenedor y un triángulo rojo (▲) donde el kernel mató uno de sus procesos por
falta de memoria.

### ¿Qué recurso? { #which-resource }

**CPU por contenedor.** Una línea por contenedor, siendo `100%` un núcleo; la
línea discontinua del mismo color es la cuota de CPU del contenedor
(*Recursos*). Que Odoo haga el trabajo mientras los demás están ociosos es la
forma normal.

**Frenado por la cuota de CPU.** La parte del tiempo en que cada contenedor
quiso CPU y su cuota dijo que no. Unos pocos por ciento es normal; Odoo por
encima del 25 % durante mucho tiempo significa que sus peticiones hacen cola
tras la cuota.

**Memoria por contenedor.** Conjunto de trabajo por contenedor, con su límite
discontinuo. Un ascenso lento y permanente en el contenedor de Odoo entre
reinicios merece investigarse; una base de datos que se estabiliza en una meseta
está haciendo su trabajo. En el rango de 7 días cada punto es el valor más alto
de su intervalo, de modo que los picos cortos siguen viéndose.

**Servidor: esperando recursos.** La parte del tiempo en que alguna tarea de
todo el servidor esperó CPU, memoria o disco (las cifras de presión del
kernel). Cerca de cero es sano. Distingue un servidor al que le falta algo de
una instancia que simplemente está ocupada.

**Vecinas.** CPU de todas las instancias del mismo servidor, esta en verde.
Cuando el servidor está saturado, esta tarjeta dice si esta instancia es la
causa o lo es otra.

### ¿Qué proceso o consulta? { #which-process-or-query }

Una línea con los workers de Odoo configurados y una estimación de lo ocupados
que están (la CPU de Odoo en los últimos 15 minutos frente a un núcleo por
worker). Después dos lecturas tomadas del host solo cuando pulsa su botón; se
ejecuta una a la vez, y no se guarda nada de ellas.

**Consultas ahora** lee la base de datos de la instancia: cuántas conexiones
tiene frente a su máximo, cuántas están activas, esperando un bloqueo o
inactivas dentro de una transacción, la más larga de cada una, la ratio de
aciertos de caché y el tamaño. Después sus sesiones (estado, qué esperan,
cuánto tiempo, qué programa, quién bloquea a quién (una fila bloqueada se tiñe)
y el comienzo de su consulta) y las diez tablas con más filas muertas con su
último vacuum. Una sesión *idle in transaction* que bloquea a otras es la
causa habitual de una importación o un cron atascados. Los textos de las
consultas pueden contener datos de sus usuarios, por lo que se leen bajo
demanda y solo por el rol de `desarrollador` o superior.

**Rutas lentas** lee el propio registro de Odoo de los últimos 15 o 60 minutos:
las diez rutas que más tiempo tomaron en total, con su número, media, p95, la
parte gastada en SQL y en Python y el número medio de consultas; las acciones
planificadas con su ejecución más larga y total, y las que aún se están
ejecutando; las peticiones detenidas por un límite de tiempo; y cuántos
workers se reciclaron por memoria. Dónde estaba una petición detenida depende
de cómo ejecute Odoo: sin workers, Odoo registra su pila, y la lectura muestra
la URL que servía y sus llamadas más internas; con workers, Odoo mata al worker
sin registrar dónde estaba, así que solo están la hora y el límite. Una ruta
con una parte alta de SQL apunta a la base de datos; una parte alta de Python,
al código. Odoo anterior a la 11.0 no registra tiempos: sus peticiones se
cuentan, no se cronometran.

### Tamaño { #size }

El tamaño del directorio de la instancia en el servidor, medido cada 10
minutos.

### Peticiones recientes { #recent-requests }

Debajo del tablero, leídas en vivo del proxy del host cada vez que pulsa
*Actualizar*, y nunca guardadas. Cinco resúmenes sobre las peticiones leídas
(**Códigos de estado**, **Clientes más activos**, **Rutas más solicitadas**,
**Intentos de acceso** (envíos a la página de inicio de sesión por dirección de
cliente) y **Escáneres** (direcciones que piden archivos de otro software,
como páginas de WordPress, `.env` o `.git`, y reciben un 404)), una barra de
peticiones por minuto, con los minutos que tuvieron errores del servidor en
rojo, y después las propias peticiones con hora, dirección del cliente, método,
ruta y estado.

Esta es la mitad que los gráficos no pueden darle: dicen que una instancia está
ocupada o fallando, solo esto dice *qué se le está haciendo*. Durante un
incidente, léala en este orden:

1. **Códigos de estado**: un muro de `5xx` es la instancia fallando, no la
   carga. Una ráfaga de errores del servidor genera alerta.
2. **Clientes más activos** e **Intentos de acceso**: una dirección que domina
   es un rastreador, una integración desbocada o alguien probando contraseñas,
   no sus usuarios.
3. **Rutas más solicitadas**: el endpoint bajo presión, que suele bastar para
   nombrar la causa.

Si la tarjeta dice que no se registró ninguna petición y espera tráfico, el
proxy del host no se ha vuelto a desplegar desde que se activó el registro de
acceso.

## Lo que no encontrará aquí { #what-you-will-not-find-here }

Las cifras de base de datos como gráficos a lo largo del tiempo (conexiones,
bloqueos, ratio de aciertos de caché): la tabla **Ahora mismo** del servidor
muestra las últimas conexiones y esperas de bloqueo, dos alertas avisan cuando
las consultas esperan un bloqueo durante diez minutos o una base de datos usa
más del 85 % de sus conexiones, y **Consultas ahora** lee el resto bajo demanda.

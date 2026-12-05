---
translates: adafb4873fe2
---
# Registros de seguridad { #security-logs }

Cada servidor que gestiona su panel puede enviar sus registros de seguridad a
la central de métricas: quién inició sesión por SSH, quién usó `sudo`, qué
cambió en los archivos que deciden quién puede entrar, qué bloqueó fail2ban y
qué direcciones fallaron al iniciar sesión en sus instancias de Odoo. El panel
los lee de vuelta para mostrarlos en la vista **Métricas → Seguridad** del
servidor y para lanzar [alertas de seguridad](../reference/security-alerts.md).

## Activarlos y desactivarlos { #turning-them-on-and-off }

**Enviar registros de seguridad**, en la pestaña **Conexión** del servidor, es
el interruptor, uno por servidor. Está activado por defecto y necesita la
observabilidad activada, con una central que conserve registros
([Monitorización](../reference/monitoring.md#what-you-need-for-it-to-work)). Un
administrador puede desactivarlo en cualquier momento:

- Desactivado, el servidor deja de enviar al instante y el panel le quita el
  recolector. Nada del tiempo que estuvo desactivado se envía después.
- Lo que ya se envió se queda hasta que caduca (más abajo).
- Activado de nuevo, el servidor envía desde ese momento.

Un panel puede decir *Los registros de seguridad aún no están disponibles en
este panel*: el proveedor que ejecuta el panel no los ha permitido, y hasta
que lo haga sus servidores no envían ninguno. En el servicio alojado empiezan
cuando entra en vigor la versión de los Términos del servicio que los
describe.

## Qué sale del servidor { #what-leaves-the-server }

| Origen | Qué se envía | Qué no |
| --- | --- | --- |
| SSH (el journal del sistema) | Cada inicio de sesión y cada intento fallido: la dirección de origen, el usuario, el método y, para una clave, su huella | Contraseñas |
| `sudo` (el journal del sistema) | Quién ejecutó qué como root, y los rechazos | |
| auditd | Cambios en `passwd`, `shadow`, `sudoers` y la configuración de SSH: el archivo, el programa y el usuario que lo cambió | Los demás registros de auditd |
| fail2ban | Las líneas de la jaula de SSH, y los bloqueos y levantamientos de la jaula de inicio de sesión web, con la dirección | Otras jaulas |
| El registro de acceso del proxy | **Solo los inicios de sesión fallidos en el formulario de acceso de Odoo**, y de cada uno solo la dirección de origen, la instancia (un número) y la hora | El nombre de usuario, la contraseña, la página solicitada, el dominio, las cabeceras y todas las demás peticiones |

El resto del registro de acceso del proxy se queda en el servidor, donde se
conserva 30 días. Además de las líneas, el servidor envía contadores
(conexiones fallidas, inicios de sesión, bloqueos, inicios de sesión web
fallidos por instancia), cifras sin ninguna dirección, que leen los gráficos y
las alertas.

Algunos límites:

- **Se envían hasta 600 inicios de sesión web fallidos por minuto y
  servidor**; por encima se cuentan y no se envían, de modo que un ataque al
  puerto web no pueda desplazar las líneas de SSH y de `sudo`.
- **Detrás de una CDN**, el proxy ve las direcciones de la CDN, no las de los
  visitantes, así que las líneas de inicio de sesión web llevan las de la CDN.
  Las cifras por instancia siguen contando.
- **Un servidor que guarda su journal solo en memoria** (sin
  `/var/log/journal`) no envía líneas de SSH ni de `sudo`; la instalación de
  los agentes lo dice.

## Dónde se guardan y cuánto tiempo { #where-they-are-kept-and-for-how-long }

En la central de métricas, en su almacén de registros, bajo la cuenta de su
panel. Cada línea se **elimina automáticamente 90 días después de registrarse**;
nada elimina una antes, tampoco cuando se elimina un servidor. Un panel
autoalojado las guarda en su propia central. En el servicio alojado la central
está en la UE.

El servidor escribe con una credencial que solo puede escribir: puede añadir
líneas, no leerlas ni eliminarlas, y no puede leer los registros ni las
métricas de sus otros servidores.

## Quién ve qué { #who-sees-what }

| Quién | Qué |
| --- | --- |
| Desarrollador y superiores | Las cifras y los gráficos de la vista Seguridad, el estado de la defensa y el diagnóstico: sin direcciones y sin usuarios |
| Administrador | Además las tablas con direcciones, su país, los usuarios probados, los comandos y los cambios, y **Ver líneas** |
| Quien ve una alerta | Su texto, dondequiera que se lea |

Lo decide el panel al responder, no la pantalla: el navegador de un
desarrollador nunca recibe una dirección.

**El texto de una alerta puede llevar direcciones** que sus lectores no verían
en las tablas. Las alertas de un inicio de sesión por SSH nombran la dirección
y el usuario; las alertas de un servidor las ven los Gerentes de proyecto y
superiores. La alerta de inicio de sesión web de una instancia nombra las tres
direcciones con más intentos y su número; es de la instancia, así que la ven
los miembros de su proyecto. El texto llega tal cual a todos los canales que
los lectores hayan configurado (correo, Telegram, un webhook). Una dirección
de esa lista puede ser un usuario suyo que olvidó su contraseña.

## El país de una dirección { #the-country-of-an-address }

El panel averigua el país por sí mismo, a partir de una base de datos del
panel: la base GeoIP del propio Odoo cuando el servidor en que se ejecuta tiene
una, y si no la base de datos gratuita de países de DB-IP (CC BY 4.0), que el
panel descarga una vez al mes. Ninguna dirección sale del panel para esto. El
país se consulta cuando se muestra una tabla y nunca se guarda, y ninguna
alerta lo lleva. Cuando procede de DB-IP, la vista lo dice. El ajuste del
panel `security_geoip` (*Mostrar el país de las direcciones*) desactiva tanto
la consulta como la descarga.

## La vista Seguridad { #the-security-view }

Abra el servidor y después **Métricas → Seguridad**.

- **¿Qué está pasando?** Un veredicto sobre los últimos minutos y cuántas
  alertas de seguridad hay abiertas.
- **¿Funciona la defensa?** Cuántas direcciones pueden llegar a SSH (nunca
  cuáles), si el servidor está endurecido y al día, si está detrás de una CDN y
  su origen cerrado, si llegan sus registros de seguridad y si su recolector
  escribe con una credencial que solo puede escribir.
- **Gráficos:** conexiones SSH fallidas y bloqueos, inicios de sesión, `sudo`,
  cambios en los archivos vigilados, las líneas enviadas, y las peticiones y
  los inicios de sesión web fallidos de cada instancia.
- **Tablas, para administradores:**
    - *Direcciones con más conexiones fallidas* (24 horas), con los usuarios
      probados, el país y si fail2ban retiene ahora la dirección;
    - *Inicios de sesión por SSH*, *sudo* y *Cambios en archivos vigilados*
      (7 días), cada uno con de quién parece: del panel, del sistema, de una
      [clave conocida](#known-keys), de otra clave o usuario, o del propio
      usuario del panel fuera de toda tarea y consola del panel;
      `sudo` muestra el programa, nunca sus argumentos;
    - para el inicio de sesión web, las direcciones con más intentos con las
      instancias a las que fue cada una, y los bloqueos de los últimos 7 días
      con las instancias probadas antes; filtre por instancia para llegar a 7
      días;
    - **Ver líneas**: las últimas 200 líneas de un tipo, tal como las envió el
      servidor.

Las tablas cuentan las últimas 5 000 líneas de su ventana y lo dicen cuando
había más. La vista dice *Este servidor no envía sus registros de seguridad*
cuando su interruptor está desactivado.

## Claves conocidas { #known-keys }

Si inicia sesión en un servidor por SSH con una clave propia, cada inicio de
sesión lanza la alerta crítica `security_ssh_login_foreign`. Añada esa clave a
las **claves conocidas** del servidor: sus inicios de sesión siguen listados en
*Inicios de sesión por SSH*, como *clave conocida: <su nombre>*, y no lanzan
alerta.

En **Métricas → Seguridad**, bajo *Inicios de sesión, sudo y cambios*, un
administrador pulsa **Añadir una clave**, le pone nombre y pega la línea del
archivo `.pub` de la clave, o su huella tal como la imprime `ssh-keygen -lf`.
Solo se guarda la huella, y una clave privada se rechaza. Cada servidor tiene
su propia lista.

- **Solo desde** limita la clave a algunas direcciones o redes: un inicio de
  sesión con ella desde cualquier otro sitio lanza una alerta crítica que
  nombra la clave. Déjelo vacío para una clave que inicia sesión desde
  lugares cambiantes, como un portátil. Una dirección IPv6 cuenta con todo su
  /64; una red más ancha que un /8 (IPv4) o un /32 (IPv6) se rechaza.
- Una clave cuenta desde el momento en que se añade: los inicios de sesión
  anteriores conservan sus alertas. **Eliminar** la termina al instante, y la
  clave queda listada en *Claves quitadas* con quién la añadió, quién la quitó
  y cuándo. Una clave nunca se edita: para cambiar sus direcciones, elimínela y
  añádala de nuevo. Un servidor conserva como máximo 20 claves conocidas.
- Añadir una clave lanza la alerta crítica `security_known_key_added`, queda
  escrito en el registro de auditoría y, en un panel que envía avisos de
  acceso, se envía por correo a todos los administradores. Nadie puede
  silenciar las alertas de una clave propia sin que los demás lo sepan.
- Una clave conocida cubre solo el inicio de sesión. Los comandos `sudo` y los
  cambios en archivos vigilados de esa sesión lanzan sus alertas como los de
  cualquiera, porque los registros no dicen de qué inicio de sesión vienen.
- El gráfico *Inicios de sesión por SSH* sigue contando una clave conocida como
  *otra clave*; la tabla la nombra.
- Un desarrollador ve la lista sin sus direcciones, y no puede cambiarla. Los
  agentes y las claves de API no pueden añadir ni quitar claves.

## Lo que los registros no pueden demostrar { #what-the-logs-cannot-prove }

- **No se puede confiar en un servidor en el que pierde root, ni en lo que
  envía.** Su credencial escribe para toda su cuenta, así que quien sea root
  allí puede escribir también líneas que afirmen venir de otro de sus
  servidores. Lo mismo ocurría antes, con el nombre del servidor; no hay una
  forma barata de impedirlo. Una alerta en un servidor lanzada mientras otro
  era tomado merece una segunda mirada.
- **Una línea de `sudo` por sí sola no demuestra nada.** Cualquier usuario del
  servidor puede escribir una línea de journal que diga venir de `sudo`.
  Léala junto con los inicios de sesión y los cambios de alrededor.
- **Las alertas empiezan desde el momento en que el panel lee por primera
  vez**: nada anterior genera alertas.
- **Una alerta de evento abierta notifica de nuevo como máximo una vez por
  hora.** Mientras hay abierta una alerta de inicio de sesión, `sudo` o cambio
  en un servidor, cada nueva suma a su recuento, actualiza su texto y llega de
  nuevo a sus canales de notificación, pero no dentro de la hora siguiente al
  último aviso de ese servidor: esas se quedan en el panel. Sus propios inicios
  de sesión por SSH también cuentan, salvo que su clave sea una
  [clave conocida](#known-keys); descarte cada alerta cuando sepa qué fue.
- **Un inicio de sesión web fallido con una petición de más de 32 KB** lo
  bloquea fail2ban como cualquier otro, pero no se cuenta ni se envía.
- **Las direcciones que fail2ban nunca bloquea** (las del propio panel y los
  proxies en que confía el servidor) siguen contándose.

## Véase también { #see-also }

- [Alertas de seguridad](../reference/security-alerts.md): qué significa cada
  una y qué hacer.
- [Endurecimiento](connect.md#hardening): el cortafuegos y los bloqueos que
  estos registros muestran en acción.

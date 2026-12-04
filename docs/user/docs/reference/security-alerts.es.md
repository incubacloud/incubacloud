---
translates: be0e64d31ddc
---
# Alertas de seguridad { #security-alerts }

Las alertas que lanza el panel a partir de los
[registros de seguridad](../hosts/security.md) de sus servidores, qué significa
cada una y qué hacer. Le llegan por sus
[canales de notificación](notifications.md), como cualquier otra alerta, y
existen solo para los servidores que envían sus registros de seguridad.

Hay dos clases:

- **Eventos**, leídos de los registros cada 5 minutos: un inicio de sesión, un
  comando `sudo` o un cambio que el panel no hizo. No se cierran solos:
  descártelos cuando sepa qué fue. Si lo mismo ocurre de nuevo mientras está
  abierta, la alerta dice cuántas veces y desde cuándo, y se le notifica de
  nuevo de cada nuevo evento, como máximo una vez por hora y servidor: los que
  llegan dentro de la hora siguiente al último aviso de ese servidor solo
  actualizan la alerta en el panel.
- **Reglas**, medidas sobre los contadores de los servidores cada 5 minutos,
  como las [demás reglas de métricas](monitoring.md#alerts). Se cierran solas
  cuando la cifra vuelve a estar por debajo del umbral.

Cada texto termina señalando la vista **Métricas → Seguridad** del servidor,
donde un administrador ve las direcciones, usuarios y líneas que hay detrás.

## Inicios de sesión por SSH { #sign-ins-over-ssh }

**`security_ssh_login_foreign`** · crítica. Alguien inició sesión en el
servidor por SSH de una forma en que el panel nunca lo hace: con otra clave,
con una contraseña donde el panel usa una clave, o como otro usuario. El texto
nombra el usuario, la dirección y la hora. Una clave conocida usada desde fuera
de las direcciones desde las que puede iniciar sesión también la lanza, y el
texto nombra la clave.

- Si fue usted o un compañero (una clave propia, la consola de su proveedor),
  descártela. Para detener las alertas de una clave propia, añádala a las
  [claves conocidas](../hosts/security.md#known-keys) del servidor.
- Si no inició sesión nadie que usted conozca, trate el servidor como tomado:
  limite quién puede llegar a SSH (**Preparar servidor**, con su endurecimiento
  marcado, con las IP SSH permitidas del servidor), quite las claves que no
  conozca del `~/.ssh/authorized_keys` de todos los usuarios, y mire **Cambios
  en archivos vigilados** y **sudo** en la vista Seguridad para ver qué se hizo.

**`security_ssh_login_panel_key_elsewhere`** · crítica. La propia clave del
panel se usó desde una dirección desde la que el panel no se conecta. Antes de
lanzarla, el panel abrió una conexión propia al servidor para leer la dirección
desde la que se conecta, y era otra. La clave puede haberse copiado.

- Sustituya la clave del panel para el servidor en su pestaña **Conexión**,
  ponga la nueva clave pública en el servidor y quite la antigua de
  `authorized_keys`.
- Después mire, como arriba, qué se hizo desde esa dirección.

**`security_known_key_added`** · crítica. Un administrador añadió una clave a
las [claves conocidas](../hosts/security.md#known-keys) del servidor: sus
inicios de sesión ya no lanzan alerta. El texto nombra quién la añadió y el
nombre y la huella de la clave, y dice si la clave solo puede iniciar sesión
desde algunas direcciones, nunca cuáles. Quitar la clave no la cierra.

- Si la esperaba, descártela.
- Si no, quite la clave en **Métricas → Seguridad**, hable con quien la añadió
  o retírele el acceso al panel, y mire **Inicios de sesión por SSH** para ver
  para qué se usó la clave.

**`security_ssh_login_unconfirmed`** · advertencia. Un inicio de sesión con la
clave o el usuario del panel llegó desde una dirección que no se había visto
usar al panel, y el panel no pudo conectar con el servidor para comprobar si la
dirección es la suya. No lleva dirección. Normalmente significa que el servidor
era inaccesible en ese momento; si el servidor es accesible y se repite, mire
los inicios de sesión en la vista Seguridad.

## sudo { #sudo }

**`security_sudo_foreign`** · advertencia. Un usuario con el que el panel no
inicia sesión ejecutó un comando con `sudo`, o se le rechazó uno. El texto
nombra el usuario y el programa, nunca sus argumentos. Si ese usuario es suyo,
descártela. Una línea de `sudo` por sí sola no demuestra nada (vea
[Lo que los registros no pueden demostrar](../hosts/security.md#what-the-logs-cannot-prove)):
léala junto con los inicios de sesión de alrededor.

## Cambios en los archivos vigilados { #changes-to-the-watched-files }

**`security_sensitive_change`** · crítica. `passwd`, `shadow`, `sudoers` o la
configuración de SSH fue cambiada por otro usuario, o por el propio usuario del
panel fuera de toda tarea, consola y terminal del panel. Un cambio de `root`
fuera del trabajo del panel es una advertencia, porque las tareas programadas
del propio servidor también se ejecutan como `root`. El texto nombra el
archivo, el programa y quién.

- Si lo cambió usted (un usuario añadido a mano, un ajuste de SSH), descártela.
- Si no, abra **Cambios en archivos vigilados** e **Inicios de sesión por SSH**
  para ver quién había iniciado sesión en ese momento.

## Fuerza bruta { #brute-force }

**`security_ssh_bruteforce`** · advertencia. Más de 100 inicios de sesión SSH
fallidos en 10 minutos, dos comprobaciones seguidas. Los bots prueban todos los
servidores de internet; la alerta dice que este es ahora un objetivo. Limite
las direcciones que pueden llegar a SSH con las IP SSH permitidas del servidor
y **Preparar servidor**, con su endurecimiento marcado.

**`security_f2b_ineffective`** · crítica. Más de 20 intentos en 30 minutos
desde direcciones que fail2ban ya había bloqueado, dos comprobaciones seguidas:
los bloqueos no los detienen. Ejecute **Preparar servidor** de nuevo; si
continúa, el cortafuegos del servidor (nftables) no está cargando las reglas de
fail2ban.

**`security_weblogin_bruteforce`** · advertencia. Más de 50 inicios de sesión
fallidos en el formulario de acceso de Odoo de una instancia en 10 minutos, dos
comprobaciones seguidas. La alerta es de la instancia y nombra las tres
direcciones con más intentos, con su número; entre ellas puede haber la de un
usuario que olvidó su contraseña. fail2ban ya bloquea una dirección tras diez
fallos en diez minutos, así que una alerta significa muchas direcciones, o una
que el servidor no bloquea. Compruebe que los usuarios de la instancia tienen
contraseñas robustas o autenticación de dos factores. En un servidor detrás de
una CDN la alerta no nombra ninguna dirección, ya que el servidor solo ve las
de la CDN.

Los umbrales de estas tres son valores iniciales, que se ajustarán cuando se
mida el tráfico real; un administrador puede afinarlos como cualquier regla de
métricas.

## Cuando los registros no llegan { #when-the-logs-do-not-arrive }

**`security_logs_silent`** · advertencia. El servidor está configurado para
enviar sus registros de seguridad, pero no llegan a la central: su recolector
dejó de responder, perdió líneas, o lee líneas y no entrega ninguna. Hasta que
se arregle, nada de lo que ocurra en el servidor lanza una alerta. Ejecute de
nuevo **Instalar observabilidad** desde la página del servidor.

**`security_events_backlog`** · advertencia. Los servidores envían más inicios
de sesión, comandos `sudo` o cambios de los que el panel lee en una pasada, dos
pasadas seguidas. No se omite nada: se leen en orden, así que sus alertas
llegan tarde. Se cierra cuando una pasada lee hasta el final, o cuando ningún
servidor envía ya sus registros de seguridad.

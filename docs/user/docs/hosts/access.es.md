---
translates: 1f6ff7a9aab9
---
# Acceso { #access }

El servidor es suyo, y el panel es su herramienta en él. La pestaña **Acceso**
del servidor dice cómo inicia sesión allí el panel, quién ha iniciado sesión
últimamente y qué le quita al servidor eliminarlo del panel. La ve quien
gestiona servidores en su panel (el rol de Administrador).

## Cómo inicia sesión el panel { #how-the-panel-signs-in }

- **Cuenta**: el usuario con el que se conecta el panel: la cuenta que usted
  le dio o, cuando le dio `root` y después endureció el servidor, la cuenta
  operador que creó el endurecimiento en su lugar, que ejecuta `sudo` sin
  contraseña.
- **Dirección**: adónde se conecta, con el puerto SSH. El endurecimiento mueve
  el puerto, y el panel lo sigue.
- **Clave del panel**: la huella de la clave con la que inicia sesión el panel,
  la misma que imprime `ssh-keygen -lf` para su línea en el
  `authorized_keys` de la cuenta. El panel guarda su mitad privada cifrada y
  nunca la entrega. Un servidor que conectó con contraseña no muestra ninguna.
- **Clave de host del servidor**: la huella de la clave que presenta el
  servidor. El panel la comprueba en cada conexión y rechaza un servidor que
  presente otra.

El panel inicia sesión solo para ejecutar sus tareas, las que usted lanza y las
programadas (copias de seguridad, comprobaciones de salud, actualizaciones de
seguridad), y las consolas que abre desde el panel. El acceso root sigue siendo
suyo: puede iniciar sesión con sus propias claves en cualquier momento, y lo
que cambie fuera del panel también es suyo.

## Rotar la clave del panel { #rotating-the-panels-key }

**Rotar clave SSH**, entre las acciones del servidor, sustituye la clave con
la que inicia sesión el panel por una nueva, en el servidor y en el panel. Se
ofrece en un servidor en el que el panel inicia sesión con una clave que puede
leer y cuya clave de host conoce; no en uno que conectó con contraseña, ni en
uno cuya clave usa otro servidor del panel para iniciar sesión en la misma
máquina: la rotación también le quitaría el acceso a ese servidor. Dé antes a
cada uno su propia clave. La tarea necesita `root` en el servidor, la propia
cuenta del panel o su `sudo` sin contraseña, y `systemd`: un servidor sin
ellos se rechaza antes de cambiar nada, porque no podría volver a poner la
clave antigua por sí mismo (paso 5).

La tarea:

1. crea una clave nueva, que el panel guarda cifrada;
2. la añade junto a la actual en todas las cuentas cuyo `authorized_keys`
   lista la actual, con las mismas opciones (`from=`, `command=`,
   `restrict`). El archivo de una cuenta se cambia como esa cuenta, nunca
   como `root`, y solo donde `sshd` lo leería;
3. inicia sesión solo con la clave nueva, y ejecuta `sudo` con ella donde la
   actual podía. Si el servidor la rechaza, la clave nueva se quita y el
   panel conserva la actual;
4. pasa el panel a la clave nueva;
5. quita la clave antigua de las cuentas que tienen la nueva a su lado,
   cuando ya no se ejecuta ninguna tarea del panel que empezó con ella (6
   horas como máximo, y mientras tanto las demás tareas del servidor esperan
   detrás de la rotación). Antes copia las líneas que quita en
   `/var/lib/incubacloud/panel-key`, que solo puede leer `root`, y programa
   un temporizador de `systemd` que las vuelve a poner por sí mismo diez
   minutos después. Luego comprueba que la nueva sigue iniciando sesión, en
   una conexión propia, y solo entonces detiene el temporizador: si el panel
   pierde la conexión entretanto, el servidor vuelve a poner la clave
   antigua y la siguiente ejecución la quita de nuevo. Si la nueva no inicia
   sesión, las líneas quitadas vuelven a su sitio en el acto. Por último,
   comprueba que el servidor rechaza la antigua para la cuenta con la que
   inicia sesión el panel; hasta entonces el panel conserva la clave
   antigua, cifrada. Si para entonces otro servidor del panel inicia sesión
   en la misma máquina con la clave antigua, no se quita nada y una alerta
   de aviso nombra ese servidor.

Una rotación que se detuvo a medias la termina la siguiente. Mientras está a
medias, la clave, el tipo de inicio de sesión, la dirección y la clave de
host del servidor no se pueden cambiar en el panel hasta que acabe su tarea,
ni su usuario y su puerto mientras la tarea se ejecuta; una vez acabada, una
clave, un tipo de inicio de sesión, una dirección o una clave de host nuevos
puestos a mano abandonan la rotación, y una alerta de aviso por cada clave
que puede haber dejado en el servidor, y que el panel ya no tiene, la nombra
por su huella. Los Administradores reciben un correo cuando cambia la clave, y
**Clave cambiada por última vez** en esta pestaña dice cuándo.

La clave antigua sale de todas las cuentas que la listan: si usted, o una
herramienta suya, inicia sesión con la clave del panel, ese acceso se va con
ella, y en un servidor endurecido no queda contraseña ni inicio de sesión de
`root` a los que recurrir. Cuando la clave antigua no se pudo quitar de todas
partes (un archivo que es un enlace, que tiene otros nombres o que está en un
directorio en el que puede escribir otra cuenta; una clave que el servidor
deja entrar desde otro sitio; una cuenta en la que no se pudo añadir la
nueva), la tarea termina con una alerta de aviso, para esa clave, que dice
qué queda por quitar a mano. La comprobación de que el servidor rechaza la
clave antigua cubre la cuenta con la que inicia sesión el panel: otra cuenta,
o un `AuthorizedKeysCommand`, puede seguir dejándola entrar.

Tenga en cuenta:

- Entre el paso a la clave nueva y la retirada de la antigua, el servidor
  sigue aceptando la antigua, y un inicio de sesión con ella desde las
  direcciones del panel cuenta como del panel. El panel la conserva,
  cifrada, solo hasta comprobar que el servidor la rechaza.
- Una herramienta que reescribe `authorized_keys` (un gestor de
  configuración, un agente del proveedor) puede volver a poner la clave
  antigua o quitar la nueva.
- Una copia del panel restaurada de antes de la rotación tiene la clave
  antigua, que el servidor ya no acepta.

## Últimos inicios de sesión { #last-sign-ins }

Los últimos diez inicios de sesión por SSH de los últimos siete días, el más
reciente primero, cada uno con el usuario, la dirección de origen y de quién
parece:

| De quién | Significado |
| --- | --- |
| el panel | La clave del panel, desde la dirección desde la que se conecta el panel |
| la clave del panel desde otra dirección | La clave del panel, desde una dirección desde la que el panel no se conecta |
| otra clave | Una clave que no es la del panel |
| una contraseña | Un inicio de sesión con contraseña |
| otro usuario | En un servidor en el que el panel inicia sesión con contraseña, otra cuenta distinta de la del panel |

Cualquier fila salvo la primera clase aparece resaltada: no era el panel.
Puede ser usted, o alguien a quien dio acceso. La lista sale de los
[registros de seguridad](security.md) del servidor; con ellos desactivados, o en
un panel que no los recibe, la pestaña lo dice. **Vista Seguridad** abre la
vista completa en la pestaña **Métricas**, con `sudo`, los cambios en los
archivos que deciden quién puede entrar y los bloqueos de fail2ban.

## Cuando elimina el servidor del panel { #when-you-delete-the-server-from-the-panel }

Antes de que el panel olvide el servidor, su tarea de eliminación le quita:

- los agentes de métricas y de registros de seguridad, y sus programaciones;
- el proxy (Traefik) y su directorio, y la guarda de la red del proxy;
- la clave del panel, de todas las cuentas cuyo `authorized_keys` la lista;
- lo que una rotación de esa clave dejó a medias, su temporizador de
  `systemd` y sus copias en `/var/lib/incubacloud/panel-key`; la rotación de
  otra clave, de otro servidor del panel en la misma máquina, conserva lo
  suyo;
- la cuenta operador y su regla de `sudo`, cuando las creó el endurecimiento
  del panel y ninguna otra clave inicia sesión con esa cuenta. Si hay otra
  clave en ella, la cuenta se queda: el endurecimiento copió allí las claves
  de root cuando desactivó el propio inicio de sesión SSH de root, así que es
  la vía por la que esas claves llegan a root.

Sus cuentas, las claves de root, la configuración de SSH y las reglas de
cortafuegos que escribió el endurecimiento se quedan como están. El registro
de la tarea dice qué quitó y qué dejó.

Si el panel no puede llegar al servidor en ese momento, la tarea falla y lo
dice. Un servidor en el que el panel desplegó su proxy se queda entonces en el
panel, para que pueda intentarlo de nuevo cuando responda; uno en el que nunca
lo hizo se elimina igualmente del panel.

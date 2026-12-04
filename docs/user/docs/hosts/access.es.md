---
translates: e4d636ad4458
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

---
translates: 320547a1052c
---
# Conectar su propio VPS { #connect-your-own-vps }

Traiga cualquier VPS (Hetzner, OVH, un servidor propio) por SSH. Desplegamos el
proxy y solicitamos HTTPS automáticamente.

## Requisitos previos { #prerequisites }

- Un VPS con **Ubuntu 22.04** o posterior (Debian 12 también funciona).
- Acceso SSH de un usuario con `sudo` sin contraseña que pueda usar Docker:
  `root`, o un usuario preparado como en
  [El usuario con el que se conecta el panel](#the-user-the-panel-connects-as).
- Los puertos **80 y 443 libres**: Configuración completa (Full Setup) pone allí el proxy
  ([qué cambia](#what-full-setup-changes-on-the-host)).
- `cron`, que ejecuta los recolectores de métricas. Debian 13 ya no lo
  instala: Configuración completa lo instala, y también la instalación de los agentes de
  métricas, cuando puede; cuando no puede, esa instalación falla diciéndolo.
  Instálelo usted con `sudo apt install cron` si `sudo` o `apt` no están
  disponibles para el panel.
- HTTPS saliente desde el VPS a Docker Hub, `ghcr.io`, GitHub y PyPI, y
  durante Configuración completa a los servidores de paquetes de Docker y de la
  distribución: [la lista completa](internal-network.md#what-needs-the-internet).

!!! info "Un servidor al que solo llega su red"
    Para un host y un panel sin acceso público (una máquina virtual de
    oficina), vea también [Panel en una red interna](internal-network.md):
    nombres, certificados y qué necesita internet.

## El usuario con el que se conecta el panel { #the-user-the-panel-connects-as }

El panel necesita un usuario que pueda:

- **ejecutar `sudo` sin contraseña**: Configuración completa instala paquetes y escribe
  bajo `/etc`, y el endurecimiento comprueba `sudo -n` antes de empezar;
- **usar Docker sin `sudo`**: los despliegues ejecutan `docker compose`
  directamente, así que el usuario debe estar en el grupo `docker`.

`root` cumple ambos. Para un usuario dedicado, ejecute esto en el VPS, con la
clave pública que muestra el panel (paso 3 más abajo) en lugar de
`ssh-ed25519 AAAA...`:

```bash
sudo useradd --create-home --shell /bin/bash incubacloud
echo 'incubacloud ALL=(ALL) NOPASSWD:ALL' | sudo tee /etc/sudoers.d/incubacloud >/dev/null
sudo chmod 440 /etc/sudoers.d/incubacloud
sudo visudo -cf /etc/sudoers.d/incubacloud

# Created before Docker is: a Docker that Full Setup installs later
# already counts this user in.
sudo groupadd -f docker
sudo usermod -aG docker incubacloud

sudo install -d -m 700 -o incubacloud -g incubacloud /home/incubacloud/.ssh
echo 'ssh-ed25519 AAAA... incubacloud' | sudo tee -a /home/incubacloud/.ssh/authorized_keys >/dev/null
sudo chown incubacloud:incubacloud /home/incubacloud/.ssh/authorized_keys
sudo chmod 600 /home/incubacloud/.ssh/authorized_keys
```

Configuración completa también añade al usuario al grupo `docker`, pero un grupo cuenta
desde el siguiente inicio de sesión del usuario: añádalo antes, como arriba.

## Paso a paso { #walkthrough }

### 1. Abra la página de hosts { #1-open-the-hosts-page }

Vaya a `/cloud/hosts`. Pulse **Agregar Host**.

### 2. Rellene los datos de conexión { #2-fill-in-connection-details }

- **Nombre**: lo que le ayude a recordarlo (por ejemplo `cliente-foo-prod`).
- **Dirección IP**: la IP pública sirve perfectamente.
- **Puerto**: el puerto SSH, normalmente `22`.
- **Usuario**: `root` está bien; un usuario con `sudo` sin contraseña también.
- **Tipo de acceso**: **Clave SSH** (recomendado) o **Contraseña**. El
  endurecimiento necesita una clave, porque desactiva el acceso con contraseña:
  el panel no endurece un host en el que entra con contraseña. Añade las claves
  autorizadas de root a las del usuario operador, conservando las que ese
  usuario ya tiene, y deja fuera una clave de root con un comando forzado
  (`command=`), como la línea «Please login as the user …» que algunas imágenes
  de nube ponen en root.
- **Dominio comodín**: el dominio bajo el que sus instancias reciben su nombre
  (`example.com` o `*.example.com`): cada instancia responde en un nombre como
  `miproyecto-prod.example.com`. Apunte un registro DNS comodín
  (`*.example.com`) a la IP del host antes de desplegar.

### 3. Clave SSH (camino recomendado) { #3-ssh-key-recommended-path }

En la pestaña **Conexión**, está seleccionada **Generar una clave
automáticamente**: el panel crea un par de claves para este host y muestra su
**clave pública**, con un botón para copiarla. La mitad privada se queda en el
panel, guardada cifrada.

Ponga la clave pública en el VPS, para el usuario que escribió:

- si aún no ha creado el servidor, péguela en el campo de clave SSH de su
  proveedor al crearlo, y vuelva después a rellenar su dirección IP;
- si el servidor ya existe, ejecute el comando que el panel muestra bajo la
  clave, que la añade al `~/.ssh/authorized_keys` de ese usuario:

```bash
mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo 'ssh-ed25519 AAAA... incubacloud' >> ~/.ssh/authorized_keys
```

Mantenga abierta esta página hasta que cree el host: la clave se guarda con él.
Una vez que ha copiado la clave, el panel pregunta antes de que abandone la
página.

Para usar una clave propia, elija **Subir mi propia clave privada** y suba la
mitad privada en **Clave privada SSH**. No debe tener frase de paso (el panel
no tiene campo para una).

La pestaña **Conexión** del host sigue mostrando la clave pública, de modo que
puede copiarla de nuevo más tarde.

Cree el host y pulse después **Confiar clave SSH** en su barra de acciones
(**Preparar servidor** empieza con el mismo paso). El diálogo muestra la huella
de la clave que presenta el servidor: compárela con la que muestra su
proveedor, o con la que imprime en el servidor
`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`, y confirme. El panel
guarda esa clave, y ninguna otra, para comprobarla en cada conexión.

Si el servidor presenta después otra clave (restaurado desde una imagen,
reinstalado o sustituido), el panel se niega a conectar, revoca la clave de
confianza y lanza una alerta crítica; las tareas del host se detienen. Pulse
**Confiar clave SSH** de nuevo cuando sepa por qué cambió la clave: el diálogo
muestra la huella de la clave nueva junto a la de confianza anterior, y confía
en la nueva solo cuando usted lo confirma tras compararla con la del propio
servidor.

### 4. Ejecute `Verificar` { #4-run-check }

Esto sondea el host: kernel, distribución, disco libre, RAM, presencia de
Docker. No cambia nada en el servidor. Lo que falte aparece para que decida si
instalarlo a mano o dejar que lo instale **Preparar servidor**.

La verificación termina con un veredicto sobre el estado del host:

| Estado | Cuándo | Qué significa |
|---|---|---|
| `Compatible` | Linux, 10 GB libres o más, todas las herramientas en su sitio. | Listo para instancias. La colocación automática lo elige solo con 14 GB libres o más: la primera instancia construida en un servidor ocupa hasta 8,5 GB, y quedan 5 GB para las demás. |
| `Degradado` | Menos de 10 GB libres, o falta una herramienta. Una alerta dice cuál, y también una banda bajo la cabecera de la página del host, una línea por causa; en la lista de hosts, la píldora lo dice al pasar el cursor (en un móvil, bajo la píldora). | Las instancias que ya están siguen funcionando. Con poco disco, la colocación automática no pone ninguna nueva en él y una construcción puede quedarse sin espacio: libere espacio, con **Limpiar Docker** junto a la línea. Si falta una herramienta, ejecute **Preparar servidor**, también junto a su línea. |
| `No soportado` | No es Linux, o la verificación no pudo llegar al host o leerlo. | No se despliega nada allí. |

La tarea falla solo cuando la verificación no pudo medir el host. Cuando hay
11 GB libres, la alerta de poco disco se cierra sola en unos minutos; una
verificación la cierra desde 10 GB. **Configuración completa** en un disco de menos de
10 GB falla y deja el host `Degradado` con la misma alerta.

### 5. Ejecute `Preparar servidor` { #5-run-prepare-server }

**Preparar servidor**, el botón principal de la barra de acciones del host,
abre un diálogo que dice qué va a hacer, en este orden:

1. **Endurecimiento**: la receta de seguridad descrita en
   [Endurecimiento](#hardening).
2. **Configuración completa**: comprueba el sistema y el disco libre, instala git, Docker,
   Docker Compose, copier, invoke y pre-commit, despliega el proxy Traefik,
   configura la renovación de certificados y escribe la lista blanca (vea
   [Qué cambia Configuración completa en el host](#what-full-setup-changes-on-the-host)).

**Endurecer el servidor (recomendado)** está marcado por defecto, y ambos
pasos se ejecutan uno tras otro. Desmárquelo para ejecutar solo Configuración completa.
Cuando el servidor no admite el endurecimiento (un sistema distinto de
Ubuntu 22.04+ o Debian 12+, un usuario sin root ni `sudo` sin contraseña, o un
host en el que el panel entra con contraseña), el diálogo dice por qué y la
casilla se queda desmarcada: Configuración completa se ejecuta sola. Siga el
registro para ver cada paso.

Configuración completa se detiene antes de cambiar nada cuando el sistema no es
de los admitidos o el disco libre no alcanza, y la tarea dice cuál de los dos.

Configuración completa se ejecuta solo donde el servidor lo necesita: aún no preparado, no
`Compatible`, con cambios guardados que aún no ha aplicado, o endurecido por
primera vez (el endurecimiento traslada el inicio de sesión del panel al
usuario operador, cuyo directorio personal carece de las herramientas). Full
Setup reinicia el proxy: todas las instancias del servidor suelen estar fuera
de servicio unos segundos; el diálogo avisa cuando hay instancias en marcha. En un servidor ya
preparado y endurecido antes, **Preparar servidor** vuelve a aplicar solo el
endurecimiento, que cambia únicamente lo que difiere, y el diálogo lo dice;
con la casilla desmarcada no hay nada que ejecutar. Así que es también la
forma de reparar un host `Degradado` o de aplicar cambios guardados. Cuando
termina en verde, el host está listo para recibir instancias.

## Qué cambia Configuración completa en el host { #what-full-setup-changes-on-the-host }

Cada paso comprueba antes de cambiar nada, así que ejecutar Configuración completa de nuevo
es una reparación, no una reinstalación.

| Dónde | Qué |
|---|---|
| Paquetes | Instala git, Docker CE (mediante `get.docker.com`), el plugin Compose, `python3-pip`, `python3-venv`, pipx, zip, logrotate, cron y `postgresql-client`, cuando faltan. |
| El usuario | pipx instala copier (fijado), invoke y pre-commit en `~/.local/bin`, añadido al `PATH` en `~/.bashrc`; `git config --global init.defaultBranch master` si no está fijado; el usuario entra en el grupo `docker`. |
| `/etc/docker/daemon.json` | Solo mientras no exista ningún contenedor: el puente de Docker en 172.17.0.1/16 y un grupo de direcciones 10.200.0.0/14 en redes /24, para que el host pueda albergar muchas instancias (cada una ocupa una red). Docker se reinicia. Con contenedores en marcha, se deja como está. |
| `~/traefik/` | El proxy: Traefik y un proxy de solo lectura del socket de Docker, proyecto Compose `inverseproxy`, que publica los **puertos 80 y 443** (y el 8082 en el bucle local, para métricas). Sus ajustes son la pestaña **Traefik** del host. |
| `/var/log/traefik/` | El registro de acceso del proxy, rotado a diario y conservado 30 días. |
| `~/globalwhitelist/` | Los proxies de la pestaña **Lista blanca** del host (proyecto Compose `globalwhitelist`): los nombres a los que pueden llegar los stagings. |

Cada instancia que despliegue después vive en
`~/<carpeta del proyecto>/<nombre de la instancia>/` del mismo usuario.

!!! warning "Un servidor web ya en el 80 o el 443"
    El proxy debe ser dueño de los puertos 80 y 443, y el panel no tiene ajuste
    para moverlo. Con nginx, Apache o cualquier otra cosa asociada allí,
    *Start Traefik* falla. Vea qué los ocupa con
    `sudo ss -tlpn | grep -E ':(80|443)\s'`, y mueva antes ese servicio a otros
    puertos o a otra máquina.

!!! warning "Direcciones que su red ya usa"
    Las redes de Docker del host salen de 172.17.0.0/16 y 10.200.0.0/14, y el
    host enruta esos rangos a sus contenedores. Si máquinas de su red tienen
    direcciones allí, el host no puede alcanzarlas. Compruébelo antes de
    ejecutar Configuración completa: el panel no tiene ajuste para estos rangos.

## Endurecimiento { #hardening }

La primera vez que confía en la clave SSH de un host nuevo, el panel ofrece
prepararlo. También puede hacerlo en cualquier momento con **Preparar
servidor** en la barra de acciones del host, que endurece el servidor mientras
**Endurecer el servidor (recomendado)** esté marcado; un host que no se ha
endurecido muestra **Sin endurecer** junto a su nombre.

El endurecimiento aplica una receta de seguridad en el host:

- un usuario operador que no es root cuando se conecta como `root`, y SSH en
  un puerto rotado, solo con clave, con el inicio de sesión de root
  desactivado al final;
- un cortafuegos nftables que solo acepta SSH, HTTP y HTTPS, con un tope de
  conexiones nuevas por dirección de visitante (50 por segundo por defecto,
  fijado en **General → Borde de red → Límite de tasa de conexiones HTTP** del
  host);
- fail2ban: una dirección que falla SSH tres veces, o el formulario de inicio
  de sesión de Odoo diez veces en diez minutos, queda bloqueada una hora (el
  bloqueo por inicio de sesión está desactivado en un host detrás de una CDN);
- endurecimiento del kernel con `sysctl`, actualizaciones de seguridad
  automáticas (cuando una necesita reinicio, el panel reinicia el servidor
  dentro de su ventana de reinicio, desde las 04:00 UTC por defecto, cuando
  nada del panel se ejecuta allí), un demonio de Docker endurecido (sus ajustes
  se añaden al `/etc/docker/daemon.json` del host y los demás que haya se
  conservan; un archivo que no se puede leer detiene el endurecimiento antes de
  cambiar nada), límites de journald y reglas de auditd, con el registro de auditoría conservado durante
  semanas.

Toda instancia recibe además un límite más estricto en sus puntos de inicio de
sesión (20 intentos por minuto y dirección) además del general, desde su
siguiente despliegue o reconstrucción. El registro de acceso del proxy se
conserva 30 días en el host.

Antes de aplicarlo:

- Necesita Ubuntu 22.04+ o Debian 12+, y `root` o un usuario con `sudo` sin
  contraseña.
- Necesita que el panel entre con una clave SSH. Si el tipo de acceso del host
  es **Contraseña**, añada una clave al servidor, elija **Clave SSH** con su
  clave privada en la pestaña **Conexión** del host, y endurézcalo entonces.
- **Los servicios instalados directamente en el servidor, fuera de Docker,
  dejan de ser accesibles desde fuera**: el cortafuegos solo deja entrar SSH,
  HTTP y HTTPS.
- La primera ejecución reinicia Docker: las instancias que ya se ejecutan allí
  suelen estar fuera de servicio unos segundos.
- El endurecimiento se ejecuta antes que Configuración completa, así que Configuración completa
  instala sus herramientas en el directorio personal del usuario nuevo en lugar
  del de root. Un host preparado primero y endurecido después no las tiene:
  ejecute **Preparar servidor** de nuevo.
- **Quién puede abrir SSH después**: el diálogo lo dice. Un panel que conoce su
  propia dirección solo se permite a sí mismo y a las IP SSH permitidas del
  host; marque **Permitir también mi IP** para añadir la suya. Un panel que no
  conoce su dirección deja SSH abierto a cualquier dirección, solo con clave.
- **Si la dirección del panel cambia**, un host con una lista de direcciones
  SSH permitidas lo rechaza: la lista admite al panel por la dirección desde la
  que vino el endurecimiento. En Odoo.sh esto ocurre cuando Odoo.sh traslada la
  producción de su proyecto; Odoo.sh se lo dice al panel, y una alerta crítica
  nombra los hosts que pueden rechazarlo. El panel no cambia ningún host por
  sí mismo: vea [La dirección del panel cambió](#the-panels-address-changed).

Después el panel llega al host como el usuario operador por el puerto nuevo.
Volver a ejecutarlo es seguro: cada paso comprueba el host antes de cambiar
nada.

## Eliminar el host desde el panel { #deleting-the-host-from-the-panel }

Eliminar un host sin instancias detiene los agentes y el proxy del panel en él
y quita después el propio acceso del panel al servidor. Lo hace en cualquier
servidor en el que el panel haya iniciado sesión y pueda seguir haciéndolo,
también en uno cuya Configuración completa no terminó, como tras un endurecimiento cuyo
Configuración completa falló:

- la clave del panel sale del `authorized_keys` de todos los usuarios del
  servidor (`root`, el usuario con el que se conecta el panel, el usuario
  operador); sus claves se quedan;
- el usuario operador que creó el endurecimiento se va, con su directorio
  personal conservado, cuando ninguna otra clave inicia sesión con él. Si usted
  añadió su propia clave a `root` antes del endurecimiento, el endurecimiento
  la copió a ese usuario y desactivó el inicio de sesión SSH de root: el
  usuario se queda entonces, con su `sudo`, como su vía de entrada. Un usuario
  que usted creó para el panel, como [arriba](#the-user-the-panel-connects-as),
  también se queda;
- la concesión de `sudo` que escribió el endurecimiento
  (`/etc/sudoers.d/incubacloud-system`) se va cuando el usuario al que nombra
  sigue ejecutando `sudo` sin contraseña por una regla propia, o ya no existe.

La cuenta de root, sus demás usuarios y claves, y los ajustes de SSH,
cortafuegos y actualizaciones que aplicó el endurecimiento se quedan como
están. El registro de la tarea lista lo que se quitó y lo que se conservó. Un
host cuya Configuración completa nunca terminó sale del panel aunque no se pueda llegar al
servidor; el registro de la tarea dice entonces qué quitar a mano.

## Registros de seguridad { #security-logs }

Con la observabilidad activada, cada servidor envía sus registros de seguridad
a la central de métricas: inicios de sesión y fallos de SSH (dirección,
usuario, clave), comandos `sudo`, bloqueos de fail2ban, cambios en `passwd`,
`shadow`, `sudoers` y la configuración de SSH, y los inicios de sesión
fallidos en el formulario de acceso de Odoo de sus instancias (solo dirección,
instancia y hora). La central los conserva 90 días; el servidor puede añadir
pero no puede borrarlos. **Enviar registros de seguridad**, en la pestaña
**Conexión** del servidor, los detiene para ese servidor; lo que se envió
caduca por sí solo. Con la observabilidad desactivada, los agentes que ya hay
en un servidor siguen funcionando, y un cambio del interruptor se aplica
cuando vuelve a estar activada. SSH y `sudo` salen del journal, así que un
servidor que guarda su journal solo en memoria (sin `/var/log/journal`) envía
únicamente las líneas de fail2ban y de auditd, y la instalación de los agentes
lo dice. Qué se envía, quién lo ve y las alertas que genera: [Registros de
seguridad](security.md).

## DNS para HTTPS { #dns-for-https }

Para que Let's Encrypt emita un certificado cuando despliega un dominio en este
host, el dominio debe apuntar ya (A o AAAA) a la IP del VPS **en el momento del
despliegue**. Configure primero el DNS y despliegue después. Un host al que
internet no puede llegar nunca obtiene uno así: vea
[Panel en una red interna](internal-network.md#certificates).

## Resolución de problemas { #troubleshooting }

??? note "Conexión rechazada"
    - Compruebe el cortafuegos del VPS (`ufw` es lo más habitual): `sudo ufw status`.
    - Compruebe el servicio SSH: `sudo systemctl status ssh`.
    - Confirme que la clave pública está en el `authorized_keys` de **ese
      usuario**, no solo en el de `root`. Los usuarios que no coinciden son la
      causa más frecuente.

??? note "Falló la instalación de Docker"
    Lo más habitual es un kernel demasiado antiguo para el motor de Docker
    actual. Actualice Ubuntu a 22.04+ o Debian a 12+. No admitimos kernels
    más antiguos.

??? note "Configuración completa se queda atascada en Traefik"
    Compruebe que los puertos 80 y 443 están libres en el host (sin nginx,
    apache ni otro servidor web en marcha): `sudo ss -tulpn | grep -E ':80|:443'`.
    Si algo los ocupa, deténgalo primero.

??? note "Configuración completa falla en Docker con *permission denied* en su socket"
    El usuario aún no está en el grupo `docker` para esta conexión: añádalo
    como en [El usuario con el que se conecta el panel](#the-user-the-panel-connects-as),
    y ejecute Configuración completa de nuevo.

??? note "El endurecimiento se niega a empezar: sudo pide una contraseña"
    El usuario necesita `NOPASSWD` en su línea de sudoers.

### La dirección del panel cambió { #the-panels-address-changed }

La alerta *La dirección de salida de este panel cambió de … a …* nombra los hosts cuya lista
de direcciones SSH permitidas no incluye la nueva dirección del panel. Primero
compruebe la nueva dirección con el correo de Odoo.sh o con la página de su
proyecto en Odoo.sh: el aviso no prueba nada por sí mismo, y cuando la alerta
no da ninguna dirección, búsquela allí. Después, para cada host:

1. Abra una terminal en el host desde la consola de su proveedor y deje entrar
   la nueva dirección:
   `sudo nft add element inet filter ic_ssh_allow '{ <nueva dirección> }'`
   (`ic_ssh_allow6` para una dirección IPv6).
2. En el panel, pulse **Preparar servidor** en el host, con **Endurecer el
   servidor** marcado. La ejecución viene de la nueva dirección y la conserva
   para los próximos reinicios.

La alerta suelta un host cuando está endurecido de nuevo, y se cierra cuando
no queda ninguno. Editar solo las IP SSH permitidas del host no lo hace: el
host recibe la lista únicamente con el siguiente endurecimiento (**Preparar
servidor**). En Odoo.sh, para evitarlo, no haga de la dirección de Odoo.sh la
única vía de entrada de un host: deje la lista vacía (SSH abierto a cualquier
dirección, solo con clave) o añada una dirección suya que no cambie.

## Véase también { #see-also }

- [Contrate un VPS de Hetzner u OVHcloud](hire.md) si no quiere traer el suyo.
- [Registros de seguridad](security.md) de sus servidores.
- [Resumen de hosts](index.md).

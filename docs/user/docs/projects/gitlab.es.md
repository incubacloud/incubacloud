---
translates: 7343e8b63d46
---
# Repositorios en GitLab { #repositories-on-gitlab }

Un proyecto puede desplegar y reconstruir desde repositorios de GitLab, en
gitlab.com o en un servidor GitLab propio, solos o mezclados con repositorios
de GitHub en el mismo proyecto.

## Añada el servidor { #add-the-server }

**Configuración → Proveedores Git → Añadir un servidor GitLab.**

- **URL base**: `https://gitlab.com`, o la dirección de su servidor. Solo
  https; añada el puerto o el prefijo de ruta si su servidor lo tiene
  (`https://git.example.com:8443/gitlab`).
- **Certificado de la CA (PEM)**: solo cuando una CA privada firma el
  certificado de su servidor. Pegue el certificado de la CA (PEM); el panel
  muestra su huella SHA-256 para que pueda comprobarla. El panel nunca
  desactiva la comprobación de certificados.
- **Credenciales**: un token por espacio de nombres. El espacio de nombres
  está vacío para todo el servidor, o es un grupo, un subgrupo o una ruta de
  proyecto (`acme`, `acme/odoo`, `acme/odoo/addons`). Un repositorio usa el
  token del espacio de nombres más largo que lo cubra. Un repositorio que
  ningún token cubre se lee como público.

El token se guarda cifrado y no se vuelve a mostrar; deje el campo vacío para
conservarlo. Solo viaja a su propio servidor: en un proyecto que mezcla GitLab
y GitHub, cada repositorio se clona con su propia credencial.

**Probar conexión**, con la URL de uno de sus repositorios, comprueba dos
cosas y dice qué falló en cada una:

- **git**: el panel puede leer el repositorio con su credencial;
- **API**: el token responde en la API de GitLab, con sus permisos y su
  caducidad.

El panel tiene que llegar al servidor GitLab por la red. Un panel limitado a
direcciones públicas rechaza un servidor con una privada.

## Qué token { #which-token }

| Qué hace el panel | Permiso | Tipos de token |
|---|---|---|
| Desplegar, reconstruir, listar ramas y módulos, fijar un commit, las lecturas del asistente | `read_repository` (rol Reporter) | deploy token, token de proyecto, de grupo o personal |
| Mostrar los permisos y la caducidad de un token | cualquier permiso | token de proyecto, de grupo o personal |
| Registrar el webhook | `api` (rol Maintainer; Owner para un grupo) | token de proyecto, de grupo o personal |
| Escribir la nota de la vista previa en un merge request | `api` | token de proyecto, de grupo o personal |

- **Para desplegar** basta un **deploy token** o un **project access token**
  con `read_repository`, uno por repositorio. Un deploy token necesita su
  propio nombre de usuario (`gitlab+deploy-token-N`) y no responde en la API de
  GitLab, por lo que el panel lo muestra como *no API*; fije su caducidad a
  mano si la tiene.
- Los tokens de proyecto, de grupo y personales caducan (como máximo un año por
  defecto). El panel avisa dos semanas antes de que se agote un token cuya
  caducidad conoce.
- En gitlab.com Free no hay tokens de proyecto ni de grupo: use un deploy
  token, o un token personal de un usuario bot.

## URL de repositorios { #repository-urls }

Escriba la dirección del repositorio en la lista de repositorios del proyecto
o de la instancia, como `https://gitlab.com/acme/addons`,
`gitlab.com/acme/addons` o `git@gitlab.com:acme/addons.git`. El panel la
guarda como `https://gitlab.com/acme/addons.git`: GitLab responde con una
redirección a las direcciones sin `.git`, y el panel no sigue redirecciones.
Una línea muestra su servidor como **GitLab · gitlab.com**.

Una dirección de un servidor que no está en Configuración → Proveedores Git se
rechaza, nombrando el servidor. Importar una instancia desde un host deja
fuera esos repositorios y los lista: añada el servidor e importe de nuevo.

## Odoo 8.0 a 10.0 { #odoo-80-to-100 }

Las imágenes de estas series llevan un git demasiado antiguo para confiarle un
token. Para ellas, el panel descarga todos los repositorios de la instancia
antes de la construcción, con un git propio, y el git de la imagen no toca
ninguno: ningún token llega a la imagen. Un repositorio cuya dirección
redirige (un proyecto movido) falla: corrija su dirección.

## Reconstruir al hacer push: webhooks { #rebuild-on-push-webhooks }

Un repositorio de GitLab reconstruye sus instancias en cada push mediante un
webhook del panel. Tras guardar las líneas de GitLab, el editor de
repositorios muestra el estado del webhook de cada una:

- **Registrar webhook**: con una credencial que tenga el permiso `api` y el
  rol **Maintainer** en el proyecto (**Owner** para un grupo), el panel crea el
  webhook en el propio GitLab, con eventos de push y de merge request y
  verificación SSL. Sin ese rol, dice por qué y usted lo configura a mano.
- **Configurar a mano**: un administrador ve la URL y el secreto en
  **Configuración → Proveedores Git → Webhooks**. En GitLab, abra
  **Settings → Webhooks → Add new webhook**, pegue ambos, marque **Push
  events** y **Merge request events**, deje **Enable SSL verification** y
  guarde. Después pulse **Test → Tag push events**: nunca **Push events**, que
  repite su último push y reconstruye.
- Un administrador puede registrar un webhook para todo un **grupo**, en los
  niveles de GitLab que tienen webhooks de grupo: cubre todos los proyectos
  bajo el grupo.

**Verificar** pide a GitLab una entrega de prueba (un push de etiqueta, que no
reconstruye nada) y la lista muestra cuándo llegó. GitLab permite cinco
pruebas por minuto por webhook, así que el panel espera 15 segundos entre dos.

GitLab nunca reenvía una entrega por su cuenta: una que falló se pierde, y en
gitlab.com cuatro fallos seguidos deshabilitan el webhook durante un tiempo
(cuarenta, para siempre). El panel lo comprueba cada día y le avisa cuando
GitLab lo deshabilitó; pulse **Verificar** para habilitarlo de nuevo, y
reconstruya a mano las instancias que se perdieron un push. En un servidor
GitLab propio este interruptor está desactivado salvo que su administrador
haya activado `auto_disabling_web_hooks`.

La misma entrega enviada dos veces (el **Resend** de GitLab) o el mismo push
dos veces no reconstruye dos veces: pulse **Reconstruir** si quiere otra
construcción.

Los webhooks que llegan mientras el panel está parado (los de GitLab y los de
GitHub) se pierden: reconstruya a mano tras un push.

## Vistas previas de merge requests { #merge-request-previews }

Con **Instancias de vista previa para pull requests y merge requests**
activado en los ajustes del proyecto, un merge request recibe una vista previa
igual que un pull request de GitHub (vea
[Vistas previas de pull requests](../instances/index.md#pull-request-previews)):
un staging llamado `mr-<número>` en el host de la producción, con la rama del
merge request y una copia neutralizada de los datos de producción. Necesita el
webhook del repositorio, con **Merge request events**.

- **Abrir o reabrir** el merge request crea la vista previa, a partir de cada
  instancia de producción cuyas propias líneas de repositorio sigan al
  proyecto, sin fijar. Las líneas del proyecto, una plantilla para instancias
  nuevas, no cuentan.
- **Nuevos commits** en su rama la reconstruyen. Editar el título, las
  etiquetas o los revisores, y las aprobaciones, no hacen nada.
- **Cerrarlo o fusionarlo** elimina la vista previa, también mientras aún se
  está creando: el panel espera al paso que se esté ejecutando entonces.
- Cuando la vista previa está en marcha, el panel escribe una nota en el merge
  request con su dirección, y la retira cuando el merge request se cierra. La
  nota necesita una credencial del repositorio con el permiso `api`; sin ella
  la vista previa funciona sin su nota. Si GitLab no responde, el panel lo
  reintenta durante unos 20 minutos; después, o de inmediato si GitLab rechaza
  la nota, una alerta dice que no se pudo escribir la nota: en la vista previa,
  por su dirección; en la instancia de producción, por una nota que explique
  por qué no se creó vista previa. La siguiente nota que se escriba la
  resuelve, y también cerrar el merge request.
- **Un merge request desde un fork no recibe vista previa**: una vista previa
  ejecuta la rama con una copia de los datos de producción, así que solo
  cuentan las ramas del propio proyecto. El panel lo dice en una nota en el
  merge request.
- Si no se puede crear una vista previa, el merge request recibe una nota que
  dice por qué y la instancia de producción una alerta. Corrija la causa y
  cierre y reabra después el merge request.

## Lo que el panel no hace con GitLab { #what-the-panel-does-not-do-with-gitlab }

- Importar un proyecto desde Odoo.sh lee solo GitHub: Odoo.sh trabaja con
  GitHub.
- El asistente lee repositorios de GitLab pero no escribe en ellos: crear
  ramas, confirmar archivos y abrir merge requests no están disponibles.

---
translates: 2429a52591bb
---
# Agentes { #agents }

Un agente de IA (Claude Code, Claude, Claude Desktop, Cursor, VS Code, Codex)
puede trabajar en su panel por usted: mirar proyectos e instancias, leer
registros y métricas, desplegar, hacer copias de seguridad, clonar un staging,
cambiar ajustes. Se conecta a la **dirección MCP** del panel y actúa **como
usted**: con su rol y el acceso de sus proyectos, nunca más.

Con un rol de desarrollador, un agente también trabaja en el repositorio de
GitHub de su proyecto: lo lee, crea ramas, confirma cambios y abre pull
requests; escribir en una rama que ya existía espera su aprobación. El panel
tiene además un asistente propio, dentro del panel: vea
[Asistente](../assistant/index.md).

Lo que un agente **no** recibe:

- **Secretos.** Las contraseñas, claves y tokens nunca le llegan, y no puede
  fijarlos: los fija usted en el panel. Vea [Secretos](secrets.md).
- **Libertad total con lo que no se puede deshacer.** Eliminar, restaurar,
  mover, confiar en la clave de un servidor, iniciar sesión en una instancia,
  descargar una copia, ejecutar un comando en producción o en un servidor y
  cambiar ajustes de seguridad esperan **su aprobación**. Vea
  [Aprobaciones](confirmations.md).
- **Subidas y terminales interactivas.** Subir una copia para restaurarla y
  las terminales en vivo se quedan en el panel; los agentes ejecutan un
  comando a la vez.

Todo lo que cambia un agente queda en el registro de auditoría con su nombre,
seguido de *vía agente* y de cuál.

- [Conectar un agente](connect.md)
- [Aprobaciones](confirmations.md)
- [Secretos](secrets.md)
- [Revocar un agente](revoke.md)
- [Límites](limits.md)
- [Resolución de problemas](troubleshooting.md)

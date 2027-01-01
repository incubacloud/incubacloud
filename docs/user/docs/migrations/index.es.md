---
translates: 4c1617a49751
---
# Migraciones { #migrations }

Lleve un Odoo existente a IncubaCloud sin reconstruirlo desde cero. Todo
traslado sigue el mismo plan: traer el proyecto, traer los datos, probarlo
mientras el Odoo antiguo sigue funcionando y cambiar en un momento tranquilo.

## Elija su punto de partida { #pick-your-starting-point }

- :material-source-branch:{ .lg .middle } **Viene de Odoo.sh**: su proyecto
  vive en un repositorio Git en Odoo.sh y puede descargar copias de seguridad
  desde el panel.
  [:octicons-arrow-right-24: Paso a paso](from-odoosh.md)

- :material-server-network:{ .lg .middle } **Viene de otro proveedor**: su
  propio servidor, un proveedor de alojamiento, Docker o una instalación por
  paquetes: qué comprobar primero, las tres formas de traer el proyecto, los
  datos, una prueba y el cambio.
  [:octicons-arrow-right-24: Paso a paso](from-another-host.md)

- :material-server:{ .lg .middle } **Importar una instancia que ya se ejecuta
  en un VPS**: doodba ya desplegado en un host al que puede entrar por SSH, y
  quiere ponerlo bajo la gestión de IncubaCloud sin volver a desplegar. Use
  **Detalle del host → Importar instancia** en la SPA. Leemos directamente
  `.copier-answers.yml`, `repos.yaml`, `addons.yaml`, `.env` y el archivo
  docker-compose.

- :material-database-arrow-up:{ .lg .middle } **Importar un proyecto desde
  Git**: su código propio está en un repositorio Git (estructura doodba por
  `.copier-answers.yml` o estructura Odoo.sh por `.gitmodules`) y restaurará los
  datos después con el flujo Copias de seguridad → Restaurar. En **Proyectos**,
  pulse **Importar desde GitHub** y pegue la URL del repositorio.

## Lo que no podemos hacer (todavía) { #what-we-cannot-do-yet }

- **Sincronización en vivo**: no replicamos de forma continua desde una
  instancia en marcha.
- **Detección a partir de una URL `*.odoo.sh`**: debe pegar la URL Git del
  repositorio, no la URL del panel de Odoo.sh.
- **Cambio sin interrupción**: la instancia suele estar fuera de servicio unos
  minutos durante la restauración de la base de datos; una base grande tarda
  más.
- **Neutralización automática de las bases restauradas en producción**: una
  base de datos restaurada en una producción conserva sus tareas cron,
  servidores de correo y usuarios administradores originales (en un staging se
  neutraliza siempre). Para neutralizarla allí, descargue en su lugar la
  [copia neutralizada](../backups/restore.md) e impórtela.

## Véase también { #see-also }

- [Copias de seguridad → Restaurar](../backups/restore.md): la segunda mitad de
  toda migración de datos.
- [Hosts → Conectar](../hosts/connect.md): necesario si sus datos están en un
  VPS que aún no gestionamos.

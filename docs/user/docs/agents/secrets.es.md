---
translates: 92b1173ed31b
---
# Secretos { #secrets }

Las contraseñas, claves y tokens (contraseñas y claves SSH de servidores,
contraseñas de bases de datos, claves de destinos de copias, la clave de la
GitHub App, tokens de notificaciones) **nunca van a un agente y nunca vienen de
uno**.

- Donde el panel muestra un secreto como *fijado* o *no fijado*, el agente ve
  lo mismo: si está fijado, nunca su valor.
- Un agente que intenta fijar uno es rechazado: *Los secretos se cambian en
  el panel*, nombrando el argumento que lo llevaba. Un servidor que añade un
  agente no tiene credenciales SSH hasta que usted las fija en el panel; un
  destino de copias necesita que su clave se fije en el panel.
- Todo lo que lee un agente (registros, salida de comandos, registros de
  trabajos, alertas, correo recogido) tiene todos los secretos que guarda el
  panel sustituidos por `[secreto]`, igual que una contraseña o un token
  escritos en una dirección web. En el correo recogido, también se sustituyen
  los enlaces que inician sesión a alguien o restablecen una contraseña.

!!! note "Una red de seguridad, no una garantía"
    Un agente al que se permite ejecutar comandos en una instancia puede leer
    los secretos de esa instancia, exactamente igual que la terminal, y podría
    cambiarlos antes de mostrarlos. Dé ese rol a agentes en los que confíe.

---
translates: 4849c44be078
---
# Revocar un agente { #revoke-an-agent }

!!! info "IncubaCloud SaaS"
    Abra **Agentes conectados** en su cuenta de IncubaCloud (la página
    *Conectar un agente* del panel lo enlaza). Lista cada agente con su panel,
    cuándo lo autorizó y cuándo se usó por última vez. **Revocar** lo
    desconecta: su acceso termina en cinco minutos, y no puede renovarlo.

    Cerrar la sesión de su cuenta de IncubaCloud **no** desconecta a sus
    agentes: no dependen de la sesión de su navegador. Un agente sin usar
    durante 30 días se desconecta solo.

En un panel autoalojado:

- **Con claves de API**, elimine la clave del agente en sus preferencias
  (**Seguridad**, **Claves API**): su siguiente llamada falla.
- **Con su propio proveedor OAuth**, revoque allí la concesión del agente; su
  acceso termina cuando caduca su token actual.

Sea cual sea lo que tenga el agente, un usuario que se desactiva, o que ya no
tiene un rol en el panel, es rechazado de inmediato.

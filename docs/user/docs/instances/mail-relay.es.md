---
translates: e482bc5ba1a9
---
# Relé de correo { #mail-relay }

Una instancia de producción envía su correo a través de un **relé de correo**:
un pequeño servidor de correo junto a Odoo que entrega cada mensaje al
servidor SMTP de su proveedor. Odoo siempre envía al relé; lo que cambia es
cómo inicia sesión el relé en su proveedor. Se configura en **Detalle de la
instancia → Correo electrónico**, y una **reconstrucción** lo aplica.

El relé inicia sesión de una de dos maneras:

- **Contraseña**: un usuario y una contraseña del servidor SMTP de su
  proveedor.
- **OAuth2 – Microsoft 365**: una aplicación registrada en Microsoft Entra ID,
  para un buzón de Exchange Online. Microsoft
  [retira el inicio de sesión SMTP con contraseñas](https://learn.microsoft.com/en-us/exchange/clients-and-mobile-in-exchange-online/deprecation-of-basic-authentication-exchange-online)
  en Exchange Online, por lo que un relé a través de `smtp.office365.com` con
  contraseña deja de enviar cuando se desactiva para su organización.

Un staging nunca usa el relé: su correo se recoge en el servidor y se muestra
en su pestaña **Correos**.

## OAuth2 con Microsoft 365 { #oauth2-with-microsoft-365 }

El relé envía como un buzón de Microsoft 365, el **buzón remitente**, a través
de `smtp.office365.com`, puerto 587, con STARTTLS. Inicia sesión con las
credenciales de cliente de una aplicación que usted registra en su
organización de Microsoft 365. Necesita un administrador que pueda registrar
aplicaciones en Entra ID y ejecutar PowerShell de Exchange Online.

### 1. Registre la aplicación en Entra ID { #1-register-the-app-in-entra-id }

1. En el [centro de administración de Microsoft Entra](https://entra.microsoft.com),
   abra **App registrations → New registration**. Póngale un nombre (por
   ejemplo *Odoo mail relay*), deje **Single tenant** y regístrela.
2. En el **Overview** de la aplicación, copie el **Application (client) ID** y
   el **Directory (tenant) ID**.
3. Abra **API permissions → Add a permission → APIs my organization uses**,
   busque **Office 365 Exchange Online**, elija **Application permissions** y
   marque **SMTP.SendAsApp**. Después **Grant admin consent**.
4. Abra **Certificates & secrets → New client secret**. Copie su **Value** (no
   su *Secret ID*) de inmediato: Entra ID lo muestra solo ahora. Un secreto
   dura como máximo 24 meses; anote cuándo caduca.

### 2. Dé el buzón a la aplicación en Exchange Online { #2-give-the-app-the-mailbox-in-exchange-online }

Conéctese con `Connect-ExchangeOnline` como administrador y después:

1. Registre el service principal de la aplicación. Use el **Object ID** que
   aparece en **Enterprise applications** (busque allí el nombre de la
   aplicación), no el de App registrations: el equivocado hace que falle el
   inicio de sesión.

    !!! tip
        Una aplicación recién registrada no aparece al principio en
        **Enterprise applications**: la lista está filtrada por *Application
        type: Enterprise Applications*. Cambie el filtro a **All applications**.

        Con el Object ID de App registrations, `New-ServicePrincipal` falla con
        `AADServicePrincipalNotFound`.

    ```powershell
    New-ServicePrincipal -AppId <Application (client) ID> -ObjectId <Object ID from Enterprise applications>
    ```

2. Dele el buzón remitente:

    ```powershell
    Add-MailboxPermission -Identity notifications@example.com -User <Object ID from Enterprise applications> -AccessRights FullAccess
    ```

3. Active el inicio de sesión SMTP para ese buzón. OAuth2 también lo necesita
   activado:

    ```powershell
    Set-CASMailbox -Identity notifications@example.com -SmtpClientAuthenticationDisabled $false
    ```

    Si el inicio de sesión SMTP está desactivado para toda la organización,
    actívelo también allí
    (`Set-TransportConfig -SmtpClientAuthenticationDisabled $false`).

4. Compruebe cómo protege su organización los inicios de sesión en Entra ID.
   Microsoft bloquea el inicio de sesión SMTP con `535 5.7.139` digan lo que
   digan los ajustes anteriores en un caso: mientras estén activados los
   [security defaults](https://learn.microsoft.com/en-us/entra/fundamentals/security-defaults)
   de Entra ID.
    - Con **Conditional Access**, los security defaults ya están
      desactivados: permita SMTP para esta aplicación en sus políticas y no
      cambia nada más.
    - Con los **security defaults** activados y sin Conditional Access, hay
      que desactivarlos (centro de administración de Entra → Overview →
      Properties → Manage security defaults). Proteja entonces los inicios de
      sesión con políticas de Conditional Access, como la autenticación
      multifactor para sus usuarios.

    El cambio puede tardar unos minutos en aplicarse.

Dé a la aplicación solo este buzón: quien tenga su secreto puede enviar como
él.

### 3. Rellene el relé { #3-fill-in-the-relay }

En **Detalle de la instancia → Correo electrónico**:

1. **Autenticación SMTP**: *OAuth2 – Microsoft 365*. El host, el puerto y el
   cifrado se rellenan solos.
2. **Buzón remitente**: el buzón del paso 2.
3. **ID de directorio** e **ID de la aplicación (cliente)**: los dos
   identificadores del paso 1.
4. **Secreto de cliente**: el valor del secreto. Una vez guardado, no se
   vuelve a mostrar.
5. **Guardar** y después **Reconstruir** la instancia.

El correo saliente de Odoo debe enviarse como el buzón remitente. Para enviar
como otra dirección, dé al buzón *Send As* sobre ella
(`Add-RecipientPermission -Identity sales@example.com -Trustee notifications@example.com -AccessRights SendAs`);
sin ello, Microsoft rechaza el correo con `5.2.252 SendAsDenied`.

La contraseña que tenía se conserva: al volver a **Contraseña** la encuentra.

### 4. En Odoo { #4-on-the-odoo-side }

Odoo usa el relé solo cuando no tiene un servidor de correo saliente propio que
usar. Un servidor de correo saliente **activo** en Odoo (**Ajustes → Técnico →
Servidores de correo saliente**) se elige antes que el relé, así que mientras
uno coincida con el remitente, el relé no cambia nada. En Odoo:

1. **Archive** los servidores de correo saliente que enviaban como el buzón
   remitente, como un antiguo servidor SMTP o de Outlook. Los servidores
   archivados nunca se usan.
2. Ponga en el parámetro del sistema `mail.default.from_filter` (**Ajustes →
   Técnico → Parámetros del sistema**) el buzón remitente. Un mensaje desde
   otra dirección, como un usuario sin conexión propia con Microsoft, no
   coincide con él, y Odoo lo envía como la dirección de notificaciones en
   lugar de entregar al relé una dirección como la que no puede enviar, que
   Microsoft rechaza con `5.2.252 SendAsDenied`. La dirección de
   notificaciones tiene que ser la del buzón remitente.

Los usuarios que conectaron su propia cuenta de Outlook en Odoo siguen
enviando a través de ella.

## Enviar correo de prueba { #send-test-mail }

Bajo los campos del relé, **Enviar correo de prueba** envía un correo a su
propia dirección a través del relé, y la tarea dice si el servidor de su
proveedor lo aceptó, con su respuesta. Está disponible cuando la instancia
está desplegada, en marcha y con sus cambios aplicados, cinco veces por hora.
Un correo que no salió se retira de la cola del relé; uno que sí salió envía
además de inmediato el correo que estaba esperando. Cuando el servidor solo
aplaza el correo por un motivo que el panel no reconoce, la tarea no da
veredicto y deciden las comprobaciones habituales.

Su propia dirección es la de su usuario de Odoo, a la que también van las
alertas: fíjela en **Mis preferencias** en Odoo. Sin una, el menú de usuario
lo dice y enlaza allí, y el rechazo del botón ofrece **Abrir Mis
preferencias**. En un panel gestionado, es la dirección con la que inicia
sesión.

## Cuando el relé no entrega { #when-the-relay-does-not-deliver }

El panel comprueba cada relé de producción cada pocos minutos. Cuando no puede
entregar correo al servidor de su proveedor en dos comprobaciones seguidas,
contando solo el correo que el relé ya ha reintentado, lanza una alerta
crítica, **smtp_relay_failing**, con la causa y qué hacer. Mientras tanto el
correo no se pierde: espera en la cola del relé hasta 5 días y se envía en
cuanto el relé puede; pasado ese plazo vuelve a su remitente. Que el servidor
rechace a un destinatario (un buzón lleno o desconocido) no es un fallo del
relé y no lanza nada.

La alerta solo se cierra cuando el correo vuelve a salir: un correo de prueba
que se envió, o cualquier correo que el relé entregue después del último
fallo que vio el panel.

| Qué dice la alerta | Qué hacer |
|---|---|
| SMTP AUTH está desactivado (`535 5.7.139`) | Active el inicio de sesión SMTP para el buzón y para la organización, y desactive los security defaults (paso 2). |
| El servidor rechaza el token de la aplicación (`535 5.7.3`) | Registre el service principal con el Object ID de Enterprise applications y dele FullAccess sobre el buzón (paso 2). |
| Entra ID rechaza el secreto de cliente | Copie en el relé el **Value** del secreto, no su *Secret ID*. |
| El secreto de cliente ha caducado | Cree un secreto nuevo en Entra ID, guárdelo en el relé y reconstruya. |
| Entra ID no encuentra la aplicación o el directorio | Compruebe ambos identificadores en el Overview de la aplicación. |
| El servidor rechaza al remitente (`5.2.252 SendAsDenied`) | Envíe desde el buzón, o dele Send As sobre la otra dirección. |
| Microsoft ya no admite contraseñas | Cambie el relé a OAuth2 – Microsoft 365. |
| El servidor rechaza la conexión, no responde o no se resuelve | Compruebe el host y el puerto SMTP, y que el cortafuegos del servidor deja salir al servidor de la instancia por ese puerto. |
| Falla TLS, o el servidor no ofrece STARTTLS | Compruebe el puerto y el cifrado. |
| El filtro de contenido del relé (Amavis) no acepta el correo | Reinicie la instancia; si continúa, reconstrúyala. |

Exchange Online limita cuánto envía un buzón (vea los
[límites de envío](https://learn.microsoft.com/en-us/office365/servicedescriptions/exchange-online-service-description/exchange-online-limits#sending-limits)
de Microsoft). Por encima de ellos aplaza el correo, que el relé vuelve a
enviar más tarde.

---
translates: edd4d4064119
---
# Contratar un VPS a través de la plataforma { #order-a-vps-through-the-platform }

!!! info "IncubaCloud SaaS: planes de pago"
    La contratación de VPS bajo demanda está disponible en el servicio
    alojado, en planes de pago (Starter y superiores). Los despliegues
    autoalojados y las cuentas del plan Free
    [conectan su propio VPS](connect.md) en su lugar.

Contrate un VPS de Hetzner Cloud o de OVHcloud Public Cloud sin salir de
IncubaCloud. La plataforma crea el servidor, bloquea SSH solo para la
plataforma, instala Docker y el proxy, y lo registra como un host listo para
recibir instancias.

## Precios { #pricing }

El pedido muestra el proveedor, la región, el tamaño, el precio y la facturación
del servidor antes de pagar. El precio es el de lista del proveedor sin IVA, más un
margen de gestión, el mismo en todos los planes; el IVA se añade en nuestra
factura.

Con facturación por horas, el servidor se **paga por adelantado, por meses**, al
precio mensual que indica el pedido. Un mes es un mes de su suscripción, de una
renovación a la siguiente, no un mes natural:

- **Al contratarlo**, cobramos los días que van desde ese día hasta su siguiente
  renovación, en proporción al precio mensual. Si ese cobro falla, el servidor
  no se crea. Contratar un servidor y eliminarlo el mismo día cuesta un día.
- **Cada renovación** cobra entonces, junto con su plan y su almacenamiento de
  copias, el mes siguiente de cada servidor de este tipo que tenga, o su año
  siguiente si su plan es anual.
- **Si su proveedor sube el precio**, podemos aplicar el precio nuevo desde su
  siguiente renovación, avisándole con al menos 30 días de antelación. El precio
  de un servidor no cambia durante el período que ha pagado.

La facturación mensual, donde el pedido la ofrece, se describe en los Términos
del servicio (Sección 4 bis).

Un VPS contratado no cuenta en su plan, así que nunca añade un extra (vea
[Facturación → Extras](../billing/index.md#extras)).

## Paso a paso { #walkthrough }

### 1. Abra su panel de Hosts { #1-open-your-hosts-dashboard }

En su panel, vaya a `/cloud/hosts` y pulse **Contratar VPS**.

### 2. Elija proveedor, ubicación y tamaño { #2-pick-provider-location-and-size }

El formulario sigue ese orden. Primero el proveedor, Hetzner u OVHcloud: uno
viene elegido; cámbielo si prefiere el otro. Las ubicaciones y los tamaños
son entonces los que el proveedor tiene en existencias ahora mismo, leídos de
él al abrir el formulario y cada vez que cambia de proveedor, de modo que nada
de lo que elija está ya agotado. Elija una ubicación en la región que quiera, cerca de
sus usuarios. Cada tamaño muestra el precio exacto por hora y por mes para esa
ubicación, antes de IVA, y eso es lo que pagará.

Si el proveedor no tiene nada en existencias, el formulario lo dice con
claridad y no contrata nada; inténtelo más tarde o elija otro proveedor.

Cada tamaño indica también para cuántos usuarios a la vez está
**recomendado**, o que es solo para pruebas. Escriba el número de personas que
trabajarán en Odoo al mismo tiempo en **¿Cuántas personas usarán Odoo a la
vez?** y, una vez elegida una ubicación, se marca automáticamente el tamaño más
barato recomendado para ellas; uno menor lo dice bajo la lista. La cifra sigue
la fórmula del propio Odoo, explicada en
[De cero a Odoo](../getting-started/zero-to-odoo.md#2-choose-the-server).

### 3. Elija el nombre de host { #3-choose-the-hostname }

Si la plataforma gestiona su DNS, el host nuevo recibe automáticamente un
nombre como `vps1.<su-subdominio>.incubacloud.io`. Más adelante puede apuntar
su propio DNS a él para dominios propios.

### 4. Confirme { #4-confirm }

Si el panel aún no tiene destino de copias, **Configurar el almacenamiento
gestionado de copias a continuación** está marcado bajo el tamaño: una
instancia de producción no se puede desplegar sin uno. Una vez contratado el
servidor, la ventana siguiente ofrece el
[almacenamiento gestionado de copias](../backups/index.md#managed-backup-storage)
con el precio de cada nivel, y ninguno elegido. Elija uno y confírmelo para
contratarlo, y pasa a ser el destino por defecto del panel; **Omitir** no
contrata nada.

El aprovisionamiento tarda un par de minutos de principio a fin:

1. Crear el servidor en el proveedor.
2. Generar un par de claves SSH y dejar SSH solo con clave, con
   un cortafuegos que solo deja entrar a la plataforma.
3. Endurecer el host y después instalar Docker y Traefik: la Configuración completa (Full Setup).
4. Ejecutar la sonda de salud.

Cuando la tarea termina en verde, el host aparece en su lista, listo para
despliegues.

**Monitorización.** El servidor envía sus métricas a la plataforma por el
puerto 9443. Si restringe su tráfico saliente, permita ese puerto.

## Cancelación { #cancellation }

Abra el host y elimínelo o libérelo desde las acciones del host. Si elimina un
servidor con facturación por horas antes del final del período que pagó, los
días posteriores al día en que lo elimina quedan a su favor, en proporción a lo
que pagó, con una factura rectificativa. Ese saldo se descuenta automáticamente
de su siguiente factura; si al descontarlo quedaran menos de 0,50 € por pagar,
espera a la siguiente. Si su suscripción termina sin una factura siguiente
(porque cierra su cuenta, pasa al plan Free o termina su prueba de Starter), le
devolvemos el saldo en su tarjeta en 1–2 días laborables.

En un plan anual, el servidor se paga con el plan: al contratarlo cobramos los
días hasta su siguiente renovación, y cada renovación cobra el año siguiente. Si
lo elimina antes del final del período, sus días no usados quedan a su favor al
precio que pagó, sin recalcular nada y sin penalización. Como su siguiente
factura puede estar a un año, puede pedirnos en cualquier momento, escribiendo a
support@incubacloud.io, que le devolvamos ese saldo en su tarjeta, y lo hacemos
en 1–2 días laborables.

No surge saldo de un servidor que eliminamos por impago, al terminar una prueba
de Starter o junto con su cuenta. Vea
[Facturación → Cancelación](../billing/index.md#cancellation) para saber qué
ocurre con sus servidores al cerrar su cuenta.

## Resolución de problemas { #troubleshooting }

??? note "El pedido se rechaza en mi plan"
    El plan Free no puede contratar VPS bajo demanda. Pase a un plan de pago o
    [conecte su propio servidor](connect.md). En un plan de pago, contratar
    necesita una tarjeta guardada para su suscripción y ninguna factura sin
    pagar: añada la tarjeta en `Mi cuenta → IncubaCloud → Método de pago`, o
    pague la factura en `Mi cuenta → Facturas`, y vuelva a contratar.

??? note "El pedido se rechaza: sin existencias"
    El proveedor agotó un tamaño en esa ubicación después de que el formulario
    leyera sus existencias. El formulario las lee de nuevo y ofrece solo lo que
    queda; elija otra ubicación o tamaño y vuelva a contratar. Un
    aprovisionamiento fallido ofrece **Reintentar en otra ubicación**, con
    solo las ubicaciones con existencias para ese tamaño. Si le cobramos un
    servidor y no se puede entregar, porque el pedido falla o se cancela antes
    de que el servidor esté listo, le devolvemos el importe íntegro en su
    tarjeta en 1–2 días laborables.

??? note "El aprovisionamiento falló: límite de frecuencia"
    Hetzner aplica límites de frecuencia a la creación. Espere 5 minutos y
    reintente.

??? note "Quiero almacenamiento extra o un servicio de instantáneas"
    Por ahora no está disponible. Use el disco local del host más
    [destinos de copias](../backups/index.md) que apunten a almacenamiento
    compatible con S3 o a un servidor SFTP: mismo resultado, portable entre
    proveedores.

## Véase también { #see-also }

- [Conectar su propio VPS](connect.md) si ya tiene infraestructura.
- [Resumen de hosts](index.md).

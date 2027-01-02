---
translates: 07d49e76ee95
---
# Facturación { #billing }

!!! info "IncubaCloud SaaS"
    La facturación se aplica al servicio alojado. Un panel que instale usted
    mismo no tiene planes ni facturas.

## Planes { #plans }

| Plan | Mensual | Anual (al mes) | Odoo de producción | Copias del panel |
| --- | --- | --- | --- | --- |
| Free | 0 € | 0 € | 1 | — |
| Starter | 19 € | 15,83 € | 5 | 7 días |
| Pro | 49 € | 40,83 € | 50 | 30 días |
| Agency | 149 € | 124,17 € | 150 | 30 días |

Los precios no incluyen IVA.

- Los **Odoo de producción** son lo que cuenta su plan: las instancias de Odoo
  que ejecuta en producción.
- Los **servidores** que [contrate con nosotros](../hosts/hire.md) no cuentan
  para su plan. Servidores propios que puede conectar: 1 en Free, 5 en Starter,
  50 en Pro y 100 en Agency.
- Cuando añade un servidor propio o un Odoo de producción y su plan ya no tiene
  sitio, el panel le dice antes del formulario cómo ampliarlo.
- Las **copias del panel** son las copias automáticas que hacemos de
  su panel. Las copias de sus instancias conservan la retención de
  su destino de copias: vea
  [Copias de seguridad](../backups/index.md#how-long-backups-are-kept).
- En Free, el panel se duerme cuando no se usa y se despierta con la
  siguiente petición.
- **Agency** incluye un servidor propio para su panel: un servidor
  que ejecuta solo su panel, listo en 1 día laborable desde que se
  suscribe a Agency o pasa a él. Se conserva mientras su suscripción siga en
  Agency.

!!! tip "Los stagings y las vistas previas no cuentan"

    Solo los Odoo de **producción** consumen el cupo. Los stagings (las copias
    de prueba que clona de producción) y las vistas previas de las pull
    requests se ejecutan en servidores que ya paga, así que no cobramos una
    plaza por ellos. Tampoco cuentan para el límite de Odoo extra de más
    abajo.

La facturación anual se paga una vez al año y cuesta diez pagos mensuales: dos
meses gratis. Usted elige facturación mensual o anual al pagar. Cambiar de plan
mantiene ese período de facturación.

Puede cambiar entre facturación mensual y anual desde su panel o su portal de
cliente. El cambio a facturación anual surte efecto de inmediato: se le muestra
el importe y el año se cobra ese día, y el año empieza cuando termina el mes que
ya ha pagado, así que su día de renovación no cambia. El cambio a facturación
mensual surte efecto en su siguiente renovación, al final del año que ha
pagado, y hasta entonces puede cancelarlo. Cuando el cambio a facturación anual
no está disponible, su panel le dice por qué.

## Extras { #extras }

Si necesita más capacidad sin saltar de nivel, añada Odoo de producción o
servidores propios extra desde `Mi cuenta → IncubaCloud → Extras`. Por unidad y
mes:

| Plan | Odoo extra | Servidor propio extra |
| --- | --- | --- |
| Starter | 1,50 € | 3 € |
| Pro | 1 € | 2 € |
| Agency | No se vende | 1,50 € |

Los precios no incluyen IVA.

Free no tiene extras. En Agency solo se pueden añadir servidores propios: sus
150 Odoo de producción son fijos.

- **Añadir uno** cobra de inmediato a su tarjeta guardada los días que quedan
  de su período de facturación actual: el precio por unidad de su período de
  facturación × días restantes ÷ días del período. Por ejemplo, un Odoo extra en
  una suscripción mensual Starter con 12 de sus 31 días restantes cuesta
  1,50 € × 12 ÷ 31 = 0,58 €, más IVA. Un importe inferior a 0,50 € no se cobra al
  instante: se añade a su próxima factura de renovación. A partir de entonces se
  renueva con su plan.
- **Quitar uno** surte efecto en su próxima renovación: lo conserva hasta
  entonces, y no se vuelve a facturar. No se reembolsa nada. Uno que sigue
  usando no se puede quitar; libere antes el Odoo o el servidor.
- El precio de los extras sigue a su plan: tras un cambio de plan, sus extras
  se renuevan al precio del plan nuevo.

## Facturación de VPS { #vps-billing }

Si [contrata un VPS](../hosts/hire.md) a través de la plataforma con
facturación por horas, se **paga por adelantado, por meses**, al precio mensual
que indica el pedido. El precio es el de lista del proveedor sin IVA, más un margen
de gestión, el mismo en todos los planes. Su panel muestra el precio exacto por
hora y por mes antes de contratar. El IVA se añade en nuestra factura.

Un mes es un mes de su suscripción, de una renovación a la siguiente. Al
contratar el servidor cobramos los días hasta su siguiente renovación; cada
renovación cobra entonces el mes siguiente de cada servidor de este tipo junto
con su plan, o su año siguiente si su plan es anual. Si elimina un servidor
antes del final del período que pagó, sus días no usados quedan a su favor y se
descuentan de su siguiente factura, o se le devuelven en su tarjeta si no hay
ninguna (vea [Cancelación](../hosts/hire.md#cancellation)). Un servidor que
cobramos y no pudimos entregar se devuelve íntegro. Un VPS contratado no cuenta
en su plan, así que nunca añade una línea de extra.

Si [trae su propio VPS](../hosts/connect.md), no facturamos nada por los que
incluye su plan. [Su plan](#plans) indica cuántos puede conectar, y
[Extras](#extras), lo que cuesta cada uno de más.

## Pago { #payment }

Usamos [Stripe](https://stripe.com). El pago es con tarjeta; la tarjeta se
guarda (tokenizada por Stripe) para cobrar la suscripción recurrente.

## Facturas { #invoices }

Las facturas se generan automáticamente y se guardan en `Mi cuenta → Facturas`.
Cumplen con el IVA para clientes de la UE. Lo que se cobra en el acto (una
mejora de plan, un extra, o un almacenamiento gestionado de copias contratado,
reactivado o pasado a un nivel mayor) recibe allí su propia factura, con los
mismos impuestos que las facturas de su suscripción.

Los precios se muestran sin IVA. A los clientes de España, y a los de otros
lugares de la UE sin un número de IVA de la UE validado en VIES, se les cobra
el IVA español (21 %); a las empresas de otros lugares de la UE con un número
de IVA validado en VIES se les factura con inversión del sujeto pasivo; a los
clientes de fuera de la UE no se les cobra IVA. Introduzca su número de IVA en
la dirección de facturación al pagar; lo comprobamos en VIES, y mientras la
comprobación está pendiente se le cobra IVA. Tras su primer pedido solo
podemos cambiarlo nosotros: contacte con nosotros, y el cambio se aplica desde
su próxima factura.

## Soporte { #support }

El soporte cubre solo la plataforma de gestión, no la consultoría funcional de
Odoo ni el soporte de código a medida. El soporte por correo está en
[support@incubacloud.io](mailto:support@incubacloud.io), y los plazos son hasta
nuestra primera respuesta:

| Plan | Soporte |
| --- | --- |
| Free | Documentación |
| Starter | Correo, primera respuesta en 3 días laborables |
| Pro | Correo prioritario, primera respuesta en 1 día laborable |
| Agency | Correo, primera respuesta el mismo día laborable, y chat en vivo |

- El **chat en vivo** (Agency) se abre desde su portal de cliente,
  `Mi cuenta`, en horario laboral.
- Los **días laborables** son de lunes a viernes, salvo los festivos de Barcelona
  (España). El **horario laboral** es de 9:00 a 18:00, hora de Madrid.

## Cambiar de plan { #changing-plans }

`Mi cuenta → IncubaCloud → Cambiar plan`, o desde su panel.

- **Subir de plan**: surte efecto de inmediato: los límites se suben en el acto, y su
  panel suele estar fuera de servicio unos 2 minutos mientras se aplica el
  plan nuevo. Antes de aplicarlo le mostramos lo que cuesta, y a su tarjeta
  guardada se le cobra la diferencia de precio entre los dos planes por los
  días que quedan de su período de facturación actual: (precio nuevo − precio
  actual) × días restantes ÷ días del período, con los mismos impuestos que
  las facturas de su suscripción. Por ejemplo, pasar de Starter a Pro
  en una suscripción mensual con 12 de sus 31 días restantes cuesta
  (49 € − 19 €) × 12 ÷ 31 = 11,61 €. Un importe inferior a 0,50 € no se cobra al
  instante: se añade a su próxima factura de renovación. Desde su próxima
  renovación la suscripción factura el precio del plan nuevo. Si el pago falla,
  su plan no cambia y se le avisa; actualice su tarjeta en
  `Mi cuenta → IncubaCloud → Método de pago` e inténtelo de nuevo. El precio de
  los extras sigue a su plan: tras un cambio de plan, sus extras se renuevan al
  precio del plan nuevo.
- **Desde Free**: pasar de Free a un plan de pago se hace en la página de pago: el plan
  nuevo se aplica cuando ese pago se completa.
- **Bajar de plan**: se programa para el inicio de su próximo ciclo de
  facturación, si su uso cabe entonces; conserva el nivel superior hasta ese día.
  Puede cancelar una bajada pendiente en cualquier momento antes de que se
  aplique. No se reembolsa nada cuando baja de plan, quita o cancela algo:
  conserva lo que pagó hasta su próxima renovación, y el cambio se aplica
  entonces. La excepción es un cambio [en espera](#change-on-hold).

!!! warning "Bajar de plan con demasiados recursos"
    Una bajada se rechaza mientras use más Odoo de producción de los que
    permite el plan de destino; hacia un plan de pago puede elegir en su lugar
    conservar el exceso como extras de pago. Un paso a Free también se
    rechaza mientras tenga aún un VPS bajo demanda, almacenamiento gestionado de
    copias activo o extras: libérelos, cancélelos o quítelos primero.

### Un cambio que no cabe en la renovación { #change-on-hold }

Su uso puede crecer después de programar una bajada. Su panel y su portal de
cliente lo dicen mientras no quepa, y le escribimos 7, 3 y 1 días antes de la
renovación (en un plan anual, también 15 días antes). Puede quitar lo que sobra,
conservarlo como extras al precio que se le muestra o anular el cambio. Nunca
añadimos extras que no haya aceptado.

Si el día de la renovación sigue sin caber:

- Su plan actual se renueva por otro período, mensual o anual, y el cambio queda
  **en espera**.
- Revisamos su uso cada día y aplicamos el cambio en cuanto quepa. Se lo decimos
  por correo en cada renovación en que siga en espera.
- Le abonamos entonces la diferencia entre los dos planes por los días que queden
  de ese período, como saldo a favor: se descuenta de su próxima factura o, si no
  hay otra factura, como al pasar a Free, se le devuelve en su tarjeta en 1–2 días
  laborables.

La retirada de un extra que aún usa sigue la misma regla.

## Saldo a favor { #credit-balance }

Cuando borra un servidor antes de que acabe el período que pagó, o se aplica una
bajada de plan que estaba en espera, los días que quedan se le abonan como saldo
a favor, con una factura rectificativa. Se descuenta de su próxima factura. Su
portal y la página **Plan** de su panel lo muestran con cada factura
rectificativa: el motivo, la fecha y el importe.

También puede recibirlo en su tarjeta en cualquier momento: abra **Plan** en su
panel, o la página de su cuenta, y pulse **Devolver a mi tarjeta**. La devolución
va a la tarjeta con la que pagó y suele tardar entre 5 y 10 días laborables en
aparecer en su extracto, según su banco. No se emite ninguna factura nueva.

El botón no se ofrece mientras tenga una factura sin pagar, que su saldo paga
primero, mientras uno de sus pagos esté sin confirmar o mientras su cuenta tenga
el cierre programado. Lo que no se pagó con tarjeta se lo devolvemos por
transferencia.

## Si falla un pago { #if-a-payment-fails }

Reintentamos y se lo notificamos. Si la suscripción sigue sin pagarse, la
plataforma interviene de forma progresiva, contando desde el día en que se
detectó el impago:

- **Tras unos 7 días**: se liberan los VPS bajo demanda y el almacenamiento
  gestionado de copias. Un VPS se destruye una vez hecha una instantánea de su
  disco; el almacenamiento gestionado de copias conserva su bucket, pero se le
  revoca su acceso a él.
- **Tras unos 14 días**: su panel se suspende: detenido, con sus
  datos conservados.
- **Tras unos 30 días**: su panel se elimina, junto con esas
  instantáneas de VPS y los buckets de almacenamiento. Conservamos una copia
  del panel durante 30 días: vea [Volver](#coming-back).

Pagar antes de la eliminación recupera su panel y le devuelve el
acceso a su almacenamiento gestionado de copias. No reconstruimos el VPS
liberado: una vez pagado, ábralo en su panel y use **Restaurar
servidor** para recuperar su disco desde la instantánea. Los servidores que
conectó usted mismo no se tocan en ningún paso.

## Un panel Free sin uso { #an-unused-free-control-plane }

Un panel Free que nadie usa durante 14 días se suspende; le
escribimos tres días antes. Puede reactivarlo con un clic desde
`Mi cuenta → IncubaCloud`. Si sigue suspendido 30 días se elimina, con un
recordatorio una semana antes.

Free no incluye copias que usted pueda recuperar. Guardamos copias diarias de
recuperación del panel durante 3 días, solo para averías nuestras, y se eliminan
con él.

## Cancelación { #cancellation }

Puede cancelar en cualquier momento desde `Mi cuenta → IncubaCloud → Cancelar
suscripción`; solo puede hacerlo el propietario de la cuenta. Antes de que
confirme, la página lista lo que tiene su cuenta (instancias, servidores,
almacenamiento gestionado de copias y extras) para que pueda descargar antes lo
que necesite.

- **Un plan de pago cuyo período actual está pagado**: su suscripción no se
  renueva: conserva el servicio hasta el último día que pagó, y no se reembolsa
  nada. Hasta entonces puede deshacer la cancelación desde la misma página;
  mientras está programada no puede cambiar su plan ni comprar nada. Al día
  siguiente eliminamos su panel y sus instancias, todo VPS que
  [contratara a través de la plataforma](../hosts/hire.md) (sin instantánea),
  su almacenamiento gestionado de copias y toda copia que conservemos de ellos,
  y no guardamos ninguna copia. El almacenamiento por encima de su nivel hasta
  ese día, las horas de todo VPS que aún no se pague por adelantado y cualquier
  importe trasladado a su próxima renovación se facturan entonces y se cobran a
  su tarjeta guardada; esa factura sigue pendiente si el cobro falla. Su
  saldo a favor, si lo tiene, se aplica primero a esa factura, y le devolvemos el
  resto en su tarjeta en 1–2 días laborables.
- **Eliminar ahora**: la misma página puede eliminarlo todo de inmediato;
  escriba su subdominio para confirmar. Renuncia al resto del período que
  pagó y no se reembolsa nada por él, lo que incluye los días ya pagados de sus
  servidores, salvo en un plan anual: allí, los días no usados de sus
  servidores con facturación por horas quedan a su favor, se aplican a su
  factura final si la hay y el resto se le devuelve en su tarjeta en 1–2 días
  laborables. Se facturan las horas de todo VPS que aún no se pague por
  adelantado y cualquier importe trasladado a su próxima renovación, y le
  devolvemos en su tarjeta, en 1–2 días laborables, su saldo a favor, si lo
  tiene.
- **Free, un período sin pagar o un panel que aún no funciona**: no
  hay período pagado que conservar, así que su cuenta se cierra y se elimina
  al instante. Cualquier factura sin pagar sigue pendiente.

Si contrató como consumidor, puede desistir en los 14 días siguientes. Tras el
mes gratis de Starter, puede pedir el reembolso completo del primer cobro en los
7 días siguientes a este. Vea los
[Términos](https://www.incubacloud.io/es/terms), sección 5.

Los servidores que conectó usted mismo, y las copias que envía a un
almacenamiento propio, no se tocan. Una eliminación que usted pide no se puede
deshacer, y no se puede recuperar nada después. Le escribimos cuando termina.

### Volver { #coming-back }

Tras una cancelación que usted pidió, no se conserva nada: inicie sesión y
elija un plan cuando quiera para empezar de nuevo con un panel
nuevo y vacío.

Cuando eliminamos el panel de un plan de pago por otro motivo (por
ejemplo, por impago), conservamos **una copia durante 30 días**. La
instantánea del disco de un VPS liberado con él, la dirección IPv4 del
servidor (cuando se pudo conservar) y su cortafuegos se conservan los mismos 30
días, y después se eliminan. Si vuelve dentro de esa ventana, iniciar sesión y
elegir un plan le ofrece dos caminos:

- **Recuperar mis datos**: volvemos a desplegar su panel y
  restauramos esa copia en él. Su subdominio, sus datos y sus ajustes vuelven
  como estaban en el momento de la eliminación. Recuperar necesita un plan de
  pago: Free no tiene servicio de copias con el que restaurar la copia. No
  reconstruimos el VPS liberado con la eliminación: ábralo en su panel y
  use **Restaurar servidor** para recuperarlo desde la instantánea de su disco,
  con la misma dirección IP cuando se pudo conservar.
- **Empezar de cero**: un panel nuevo y vacío en el mismo
  subdominio. La copia se elimina, así que esta opción le pide que escriba su
  subdominio para confirmar.

Pasados los 30 días la copia se destruye y no se puede recuperar. Free no tiene
una copia que usted pueda recuperar, así que volver significa siempre empezar de
cero.

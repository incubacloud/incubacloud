---
translates: c249a14bcaa0
---
# Crear su cuenta { #create-your-account }

!!! info "IncubaCloud SaaS"
    Esta página se aplica al servicio alojado en incubacloud.io. En un panel
    que instale usted mismo no hay alta: siga
    [INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md) y abra `/cloud`.

Esta guía le acompaña en el registro, la elección de un plan, el pago (si
procede) y la llegada a su propio panel de IncubaCloud.

## 1. Elija un plan { #1-pick-a-plan }

Abra [la página de precios](https://www.incubacloud.io/pricing) y pulse el
botón del plan que se ajuste a su etapa. Hay cuatro:

| Plan | Ideal para | Qué incluye |
| --- | --- | --- |
| **Free** | Echar un vistazo | 1 Odoo de producción; el panel se duerme cuando no se usa y no tiene copias de seguridad automáticas |
| **Starter** | Autónomos y desarrolladores en solitario | 5 Odoo de producción, copias del panel de 7 días |
| **Pro** | Pequeñas y medianas empresas | 50 Odoo de producción, copias del panel de 30 días |
| **Agency** | Agencias que operan Odoo para muchos clientes | 150 Odoo de producción, copias del panel de 30 días, servidor propio para su panel (listo en 1 día laborable) |

Los días de copia son para las copias que hacemos de su panel. Las
copias de sus instancias van al destino de copias que configure y conservan su
retención: vea [Copias de seguridad](../backups/index.md#how-long-backups-are-kept).

Puede [cambiar de plan](../billing/index.md#changing-plans) más adelante. Free
no exige tarjeta. Starter se puede probar gratis su primer mes, con un
servidor: vea [Probar Starter gratis un mes](free-month.md).

!!! note "En Free, el panel se duerme"
    En el plan Free su panel se suspende tras unos 30 minutos sin
    tráfico y se despierta solo con la siguiente petición (la primera después
    de dormir suele tardar unos segundos). Las instancias que despliegue siguen
    funcionando. En los planes de pago el panel funciona de forma
    continua.

    Un panel Free que nadie usa durante 14 días se suspende hasta
    que lo reactive, y se elimina tras 30 días suspendido. Le escribimos antes
    de cada paso: vea
    [Facturación](../billing/index.md#an-unused-free-control-plane).

## 2. Inicie sesión y elija su subdominio { #2-choose-your-subdomain-and-sign-in }

Pulse el botón de la cuenta que quiere usar, **GitHub** o **Google**. Después
escriba el subdominio que quiere para su panel (por ejemplo `acme`
→ `acme.incubacloud.io`), acepte los Términos del servicio y pulse
**Continuar**: el proveedor que eligió le pide iniciar sesión. No hay formulario
de correo y contraseña ni un correo de verificación aparte: su identidad viene
de ese proveedor.

Reglas del subdominio: de 3 a 50 caracteres, letras, dígitos y guiones (una
etiqueta DNS). Los nombres reservados (`www`, `api`, `admin`, …) y los que se
repiten a ambos lados de un guion (`acme-acme`) no están disponibles.

## 3. Complete el pago (solo planes de pago) { #3-complete-payment-paid-plans-only }

Usamos [Stripe](https://stripe.com); el pago es con tarjeta, guardada para la
suscripción recurrente. La plataforma empieza a aprovisionar su panel en
cuanto se confirma el pago. En el plan Free se omite este paso y el
aprovisionamiento empieza de inmediato.

Las facturas se generan automáticamente y están disponibles en
`Mi cuenta → Facturas` en incubacloud.io. Cumplen con el IVA para clientes de
la UE.

## 4. Abra su panel { #4-open-your-control-plane }

Cuando termina el aprovisionamiento, tiene su propio IncubaCloud en
`https://<su-subdominio>.incubacloud.io`. Inicie sesión con la misma cuenta
social: las instancias de los tenants usan el inicio de sesión único de
IncubaCloud.

Su panel en `/cloud` está vacío. Es lo esperado.

[:octicons-arrow-right-24: Siguiente: cree su primer proyecto](first-project.md)

## Compruebe que funcionó { #verify-it-worked }

- [x] `https://<su-subdominio>.incubacloud.io` carga y puede iniciar sesión.
- [x] Su panel en `/cloud` se abre sin errores.
- [x] `Mi cuenta` en incubacloud.io muestra su plan (y, en los planes de pago, la suscripción).

## Resolución de problemas { #troubleshooting }

??? note "El subdominio que quiero está ocupado o rechazado"
    Las etiquetas deben tener de 3 a 50 caracteres y ser únicas; algunos
    nombres están reservados. Elija una variante (por ejemplo `acme-erp`).

??? note "El pago se realizó pero mi panel aún no está listo"
    `Mi cuenta → IncubaCloud` muestra el avance, y le escribimos cuando está
    listo. Si muestra un error, o el panel no se abre después de ese correo,
    [contacte con nosotros](https://www.incubacloud.io/contactus) con el
    identificador del recibo de Stripe.

??? note "¿Pueden iniciar sesión también mis compañeros?"
    Sí: invítelos desde su panel. Los usuarios adicionales se unen
    por invitación (su instancia no tiene alta abierta).

---
translates: 0ab77808f037
---
# Cree su cuenta { #create-your-account }

!!! info "IncubaCloud SaaS"
    Esta página se aplica al servicio alojado en incubacloud.io. En un panel
    que instale usted mismo no hay alta: siga
    [INSTALL.md](https://github.com/incubacloud/incubacloud/blob/19.0/INSTALL.md) y abra `/cloud`.

Esta guía le acompaña en el registro, la elección de un plan, el pago (si
procede) y la llegada a su propio plano de control de IncubaCloud.

## 1. Elija un plan { #1-pick-a-plan }

Abra [la página de precios](https://www.incubacloud.io/pricing) y pulse el
botón del plan que se ajuste a su etapa. Hay cinco:

| Plan | Ideal para | Qué incluye |
| --- | --- | --- |
| **Free** | Echar un vistazo | 1 host, 1 instancia; el plano de control se duerme cuando no se usa y no tiene copias de seguridad automáticas |
| **Starter** | Autónomos y desarrolladores en solitario | 3 hosts, 5 instancias, copias del plano de control de 7 días |
| **Professional** | Pequeñas empresas | 10 hosts, 20 instancias, copias del plano de control de 30 días |
| **Business** | Empresas medianas y equipos en crecimiento | 25 hosts, 50 instancias, copias del plano de control de 30 días |
| **Agency** | Agencias que operan Odoo para muchos clientes | 100 hosts, 150 instancias, copias del plano de control de 30 días, servidor propio para su plano de control (listo en 1 día hábil) |

Los días de copia son para las copias que hacemos de su plano de control. Las
copias de sus instancias van al destino de copias que configure y conservan su
retención: vea [Copias de seguridad](../backups/index.md#how-long-backups-are-kept).

Puede [cambiar de plan](../billing/index.md#changing-plans) más adelante. Free
no exige tarjeta.

!!! note "En Free, el plano de control se duerme"
    En el plan Free su plano de control se suspende tras unos 30 minutos sin
    tráfico y se despierta solo con la siguiente petición (la primera después
    de dormir tarda unos segundos). Las instancias que despliegue siguen
    funcionando. En los planes de pago el plano de control funciona las 24
    horas.

    Un plano de control Free que nadie usa durante 14 días se suspende hasta
    que lo reactive, y se elimina tras 30 días suspendido. Le escribimos antes
    de cada paso: vea
    [Facturación](../billing/index.md#an-unused-free-control-plane).

## 2. Elija su subdominio e inicie sesión { #2-choose-your-subdomain-and-sign-in }

Escriba el subdominio que quiere para su plano de control (por ejemplo `acme`
→ `acme.incubacloud.io`) y continúe con uno de los proveedores de identidad
que aparecen en la página, como **GitHub**. No hay formulario de correo y
contraseña ni un correo de verificación aparte: su identidad viene del
proveedor que elija.

Reglas del subdominio: de 3 a 63 caracteres, letras, dígitos y guiones (una
etiqueta DNS). Los nombres reservados (`www`, `api`, `admin`, …) no están
disponibles.

## 3. Complete el pago (solo planes de pago) { #3-complete-payment-paid-plans-only }

Usamos [Stripe](https://stripe.com); el pago es con tarjeta, guardada para la
suscripción recurrente. La plataforma aprovisiona su plano de control en
cuanto se confirma el pago, normalmente en pocos segundos. En el plan Free se
omite este paso y el aprovisionamiento empieza de inmediato.

Las facturas se generan automáticamente y están disponibles en
`Mi cuenta → Facturas` en incubacloud.io. Cumplen con el IVA para clientes de
la UE.

## 4. Abra su plano de control { #4-open-your-control-plane }

Cuando termina el aprovisionamiento, tiene su propio IncubaCloud en
`https://<su-subdominio>.incubacloud.io`. Inicie sesión con la misma cuenta
social: las instancias de los tenants usan el inicio de sesión único de
IncubaCloud.

Su panel de control en `/cloud` está vacío. Es lo esperado.

[:octicons-arrow-right-24: Siguiente: cree su primer proyecto](first-project.md)

## Compruebe que funcionó { #verify-it-worked }

- [x] `https://<su-subdominio>.incubacloud.io` carga y puede iniciar sesión.
- [x] El panel de control en `/cloud` se abre sin errores.
- [x] `Mi cuenta` en incubacloud.io muestra su plan (y, en los planes de pago, la suscripción).

## Resolución de problemas { #troubleshooting }

??? note "El subdominio que quiero está ocupado o rechazado"
    Las etiquetas deben tener de 3 a 63 caracteres y ser únicas; algunos
    nombres están reservados. Elija una variante (por ejemplo `acme-erp`).

??? note "El pago se realizó pero mi plano de control aún no está listo"
    El aprovisionamiento normalmente tarda menos de un minuto. Si pasados unos
    minutos sigue sin responder, [contacte con nosotros](https://www.incubacloud.io/contactus)
    con el identificador del recibo de Stripe.

??? note "¿Pueden iniciar sesión también mis compañeros?"
    Sí: invítelos desde su plano de control. Los usuarios adicionales se unen
    por invitación (su instancia no tiene alta abierta).

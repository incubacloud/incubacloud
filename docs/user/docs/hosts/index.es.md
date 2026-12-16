---
translates: 9e125a5eab7a
---
# Hosts { #hosts }

Un **host** es un servidor (VPS o físico) donde se ejecutan las instancias.
Puede conectar su propio VPS o contratar uno a través de la plataforma.

## Dos caminos { #two-paths }

- **Conectar el suyo**: para cualquier VPS que ya tenga. Hetzner, OVH,
  DigitalOcean, AWS EC2, local propio: cualquier cosa que ofrezca SSH.
  [:octicons-arrow-right-24: Paso a paso](connect.md)
- **Contratarlo a través de la plataforma** *(SaaS, planes de pago)*:
  aprovisionamos un VPS de Hetzner u OVHcloud, cerramos SSH, configuramos el
  proxy y lo registramos listo para usar. Con facturación por horas, se paga
  por meses por adelantado.
  [:octicons-arrow-right-24: Paso a paso](hire.md)

## Qué instalamos { #what-we-install }

Una vez registrado un host y ejecutado **Preparar servidor**, desplegamos:

- **Docker + docker-compose** (si faltan).
- **Traefik** como proxy de red. Termina HTTPS y enruta el tráfico a la
  instancia correcta según el dominio.
- **Gestor de certificados de Let's Encrypt**. HTTPS es automático cuando
  añade un dominio propio.
- **La guarda de borde** (`~/traefik/dynamic/ic_guard.yml`), que hace que
  Traefik rechace la página pública `/website/info` de Odoo en todas las
  instancias. Una instancia puede permitirla
  ([cómo](../instances/index.md#odoos-website-info-page-is-blocked)).

El host sigue bajo su control: el acceso root es suyo. Su pestaña **Acceso**
dice cómo inicia sesión el panel y quién ha entrado últimamente
([Acceso](access.md)). Los VPS contratados a través de la plataforma se
facturan en la factura de su suscripción de IncubaCloud.

## Hosts detrás de una CDN { #hosts-behind-a-cdn }

A un host se puede llegar directamente por sus visitantes, o a través de una CDN
o proxy inverso que responde por él. La pestaña **General** tiene un
interruptor para esto, *Se llega a través de una CDN*, en **Borde de red →
Avanzado**, y decide tres cosas:

- **Quién cuenta como visitante.** Con el interruptor activado, el límite de
  tasa cuenta al cliente que reenvía la CDN; desactivado, la dirección que
  abrió la conexión. Activarlo en un host al que el mundo llega directamente es
  el error que más cuesta: una petición directa no lleva cadena de reenvío,
  así que todos los visitantes se cuentan como el mismo y comparten un único
  límite.
- **Si se puede llegar al origen.** Con rangos de proxies de confianza
  fijados, *Aceptar tráfico solo de los proxies aplicados arriba* rechaza
  todo lo que no haya pasado por ellos, de modo que la dirección del host no
  sirve para saltarse el borde.
- **De dónde viene el certificado.** Una CDN termina el TLS, así que el reto que
  un host usa para obtener su propio certificado nunca le llega. A un host así
  se le da un certificado: un certificado de origen que cubre todo el dominio y
  que solo tiene que satisfacer a la CDN. Los dominios que dejó con el
  certificado *Automático* cambian a él por sí solos en su siguiente
  despliegue, para los nombres que cubre.

!!! warning "El orden importa"
    Dé al host su certificado y sus rangos de confianza *antes* de apuntar el
    dominio a la CDN, y rechace el tráfico directo solo cuando el tráfico ya
    llegue de verdad a través de él. El otro orden deja al host sin responder a
    nadie.

## El certificado por defecto del host { #the-hosts-default-certificate }

**Detalle del host → Traefik → Certificado por defecto** guarda el certificado
que sirve el host cuando un enrutador no tiene uno propio: aquello a lo que se
conecta una CDN delante del host, y lo que se sirve a un dominio configurado
como *Certificado existente*. Pegue la cadena completa y su clave privada, y
guarde.

- Un par que no puede servir se rechaza con el motivo: la mitad de uno, un PEM
  ilegible, una clave protegida con frase de paso o una clave que pertenece a
  otro certificado.
- Una vez guardado, la pestaña muestra qué nombres cubre el certificado,
  cuándo caduca y quién lo emitió. La clave no se vuelve a mostrar; deje su
  cuadro vacío para conservarla, o borre el certificado para quitar ambos.
- Guardar marca la configuración del host como no desplegada. **Enviar ajustes
  de proxies de confianza** (o **Preparar servidor**) la envía al host.

En el servicio alojado la plataforma proporciona el certificado de origen a
sus propios hosts detrás de la CDN; un certificado fijado aquí en un host tiene
prioridad sobre él.

## Abrir una terminal en un host { #open-a-shell-on-a-host }

**Shell del host**, en la barra de acciones del host, abre una terminal en la
propia máquina (no dentro del contenedor de una instancia) como el usuario SSH
con el que está registrado el host. Sirve para lo que un panel no cubre: mirar
el disco, el demonio de Docker o un servicio del sistema.

- **Quién puede**: solo los administradores, el mismo rol que puede preparar
  el host. Un desarrollador conserva la terminal de cada instancia, que se
  queda dentro de su contenedor.
- **Qué se registra**: quién la abrió, cuándo, desde qué dirección y
  navegador, y cuándo se cerró. Lo que escribe y lo que responde el servidor
  **no** se registra, porque una terminal es donde se teclean contraseñas. Por
  defecto el registro se conserva un año tras cerrarse la terminal
  (Configuración → Logs y retención → Retención de las sesiones de shell del
  host), y después se elimina.
- **Límites**: una terminal abierta por persona y host, y como máximo 3
  abiertas por minuto (ajustable en Configuración → Límites de peticiones). Una
  terminal sin pulsaciones ni salida durante 2 minutos se cierra sola.

Todo lo que ejecute allí afecta a todo el servidor y a todas las instancias
que hay en él.

## Tareas habituales { #common-tasks }

- [Conectar su propio VPS](connect.md)
- [Contratar un VPS a través de la plataforma](hire.md)
- Preparar un host: endurecimiento y después Configuración completa (Full Setup), desde Detalle del host → Preparar servidor
- Comprobar la salud del host (Detalle del host → Verificar)
- Poner en lista blanca dominios externos por los que se puede pasar
  (Detalle del host → Lista blanca). Es también la lista con la que empieza un
  staging nuevo en este host; cada staging conserva después la suya, en su
  propia pestaña **Lista blanca**.
- Auditar quién hizo qué en el host (Detalle del host → Logs de auditoría)
- Ver quién inició sesión por SSH, usó `sudo` o falló al iniciar sesión en una
  instancia (Detalle del host → Métricas → Seguridad, [Registros de seguridad](security.md))
- Importar una instancia que ya se ejecutaba en el host
  (Detalle del host → Importar instancia)

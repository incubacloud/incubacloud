---
translates: 2a0cba8d9a86
---
# Restaurar a cualquier minuto { #restore-to-any-minute }

Una copia nocturna le lleva a anoche. La **recuperación continua** lleva una
instancia de producción a **cualquier minuto** de su ventana de copias: los
cambios de la base de datos se archivan a medida que ocurren y los archivos se
copian a medida que cambian, de modo que un error a las 11:42 se puede deshacer
volviendo a las 11:41.

Está en la pestaña **Copias de seguridad** de la instancia, en la tarjeta
*Recuperación continua* sobre la lista de copias. Necesita un destino de
copias compatible con S3 o SFTP, y guarda allí su archivo, junto a las copias
nocturnas (vea [En un destino SFTP](#on-an-sftp-destination)).

!!! info "IncubaCloud SaaS"
    En el servicio alojado está disponible en todos los planes, pero no viene
    activada: actívela en cada instancia de producción, en su pestaña **Copias
    de seguridad**. El objetivo lo elige usted en **Pierde como máximo**.

## Qué muestra la tarjeta { #what-the-card-shows }

| Campo | Significado |
|---|---|
| **Estado** | `OK · Archivando`: se está archivando todo. `Con retraso`: el archivo lleva más de tres objetivos de retraso; se nos avisa, y normalmente se pone al día solo. `Fallando`: no se archiva nada; se nos avisa de inmediato. `Activándose…` / `Desactivada`. |
| **Restaurable a** | El minuto más antiguo al que puede volver, y cuántos días se conservan (la retención de las copias). La ventana crece desde el momento en que se activó hasta que cubre la retención. |
| **Último archivado** | Cuándo llegó al archivo el último trozo del registro de la base de datos. |
| **Comprobado** | Cuándo preguntó la plataforma al servidor por última vez. *Último archivado* es tan reciente como esto: la comprobación se ejecuta cada diez minutos, así que una lectura de hace unos minutos es normal. |
| **Pierde como máximo** | El objetivo de recuperación: cuánto puede ir el archivo por detrás en el peor caso, de 1 minuto a 1 hora. Más corto significa subidas más frecuentes. Cambiarlo reconstruye la pila de la instancia, con una breve pausa. |

## Restaurar a un momento { #restore-to-a-moment }

1. Abra la instancia, vaya a **Copias de seguridad** y pulse **Restaurar a un
   momento…**.
2. Elija el **momento**, en su hora local. Debe estar dentro de la ventana que
   muestra la tarjeta; el diálogo se abre en el presente.
3. Escriba el nombre de la instancia para confirmar y pulse **Restaurar**.

Lo que ocurre después, en orden:

1. Primero se hace una copia del presente, de modo que también se pueda
   restaurar el estado que abandona.
2. Se detiene Odoo. Mientras tanto no se ejecuta nada de la instancia.
3. La base de datos vuelve al momento elegido y los archivos con ella. Todo lo
   ocurrido después de ese momento se deshace.
4. Los módulos de la base de datos restaurada se actualizan al código que
   ejecuta ahora la instancia, como hace una reconstrucción (salvo que
   **Auto-actualizar módulos al reconstruir** esté desactivado); el registro de
   la tarea nombra las ramas y los commits fijados.
5. La instancia se arranca de nuevo, y se hace una copia base nueva: la ventana
   continúa ahora desde el momento restaurado.

Una restauración no cambia el código: para deshacer un despliegue, revierta
primero su código, o su migración se ejecutará de nuevo sobre la base de datos
restaurada. Si la actualización falla, o no ha terminado en una hora, la
instancia arranca igualmente, sobre la base de datos parcialmente
actualizada, y un aviso nombra el módulo en el registro de la tarea: corríjalo
y reconstruya la instancia.

Cuánto tarda depende del tamaño de la base de datos, normalmente unos minutos.
El registro de la tarea muestra cada paso; si la base de datos restaurada no
arranca, se devuelven los datos anteriores y se arranca de nuevo la instancia,
y la tarea lo dice.

**Cancelarla.** **Cancelar** en la restauración en **Actividad reciente** la
detiene donde esté, se devuelven los datos anteriores y la instancia se arranca
de nuevo; el registro de la tarea lo dice, normalmente en menos de un minuto.
Una vez que la base de datos restaurada está en marcha, el último paso, la
restauración ya no se deshace: termina, con los archivos y la actualización de
sus módulos incluidos, y el registro dice que ya se había aplicado.

!!! warning "Una restauración deshace todo lo posterior al momento"
    Pedidos, facturas, mensajes, todo lo escrito después del momento elegido
    desaparece de la instancia, aunque sigue en la copia hecha primero. Si
    tiene dudas, retroceda menos: puede restaurar de nuevo, a un momento
    posterior, dentro de la ventana que muestra la tarjeta.

## Activarla o desactivarla { #switching-it-on-or-off }

**Activar** reconstruye la pila de la instancia y reinicia una vez su base de
datos; a partir de entonces archiva. La primera copia base suele tardar unos minutos,
y la tarjeta dice *Activándose…* hasta que termina.

**Desactivar** detiene el archivado y deja que el archivo caduque con la
retención de las copias: se conserva durante la ventana de copias y después se
vacía. Si se vuelve a activar antes, se conserva. Las copias nocturnas siguen
como antes.

## En un destino SFTP { #on-an-sftp-destination }

Funciona como en S3, con algunas particularidades:

- **Qué necesita.** Las copias de la instancia van a ese destino, y la clave
  del servidor del destino está confirmada. La tarjeta dice qué falta y enlaza
  el destino.
- **Qué escribe.** Junto a la carpeta de copias de la instancia, una carpeta
  propia que termina en `-pitr`: el registro de la base de datos, un archivo
  por intervalo de recuperación, las copias base diarias y los archivos,
  cifrado.
- **Conexiones.** En reposo, queda abierta una conexión por instancia mientras
  se archiva la base de datos, y copiar archivos nuevos abre una más. Una
  copia base o una restauración usa hasta tres. En un servicio que limita las
  conexiones por cuenta, como una
  [Hetzner Storage Box](https://docs.hetzner.com/storage/storage-box/general),
  dé a cada instancia con recuperación continua una cuenta o subcuenta propia.
- **La clave del servidor.** Se comprueba en cada conexión, como en las copias
  nocturnas. Si el servidor presenta otra clave, no se archiva nada y la
  tarjeta dice *Fallando* y por qué: compruebe la clave en el destino, confíe
  en ella y reconstruya la instancia. Mientras tanto la base de datos conserva
  su registro en el servidor de la instancia, y no se pierde nada.
- **Editar el destino.** Trasladarlo a otro servidor o puerto mantiene activada
  la recuperación continua, igual que una contraseña que el panel le pide
  volver a introducir. Hasta que se confirme la clave del servidor nuevo, o se
  introduzca la contraseña, la tarjeta lo dice y la instancia no se puede
  reconstruir; el archivado continúa con los ajustes que tenía hasta entonces.
- **Velocidad.** Una restauración lee el archivo de su servidor: cuánto tarda
  depende de él.

Trasladar una instancia a otro destino hace que su ventana empiece de nuevo
desde allí; lo que archivó antes se queda donde estaba.

## Véase también { #see-also }

- [Copias de seguridad](index.md)
- [Restaurar una copia de seguridad](restore.md)

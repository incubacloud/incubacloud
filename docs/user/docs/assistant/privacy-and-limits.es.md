---
translates: cd49dc4d3cd4
---
# Privacidad y límites { #privacy-and-limits }

## Qué va al proveedor de IA { #what-goes-to-the-ai-provider }

Para responder, el asistente envía al proveedor que usa su panel (su nombre
está en el aviso del primer uso y en la etiqueta junto al campo de mensaje):

- sus mensajes y la pantalla que tiene abierta (el proyecto, la instancia o el
  servidor);
- lo que leen sus herramientas: los ajustes de sus proyectos e instancias,
  trabajos, registros, correo que recogió un staging, archivos de su repositorio,
  páginas de la documentación y del código público del panel.

Con OpenRouter, el aviso lo dice: lo que envía va a OpenRouter y a la empresa
que está detrás del modelo elegido.

Los secretos del panel (contraseñas, claves, tokens) nunca van: se enmascaran
en todo lo que lee el asistente, y el asistente no puede fijarlos. No pegue una
contraseña ni una clave en el chat: el panel enmascara sus propios secretos, no
los suyos.

La clave y el contrato con el proveedor son de su organización, y también el
coste: el proveedor le factura, y el consumo que muestra el panel es solo una
estimación. Lo que hace el proveedor con lo que recibe lo fija su contrato con
él; compruébelo. IncubaCloud no usa sus mensajes, sus conversaciones ni lo que
lee el asistente para entrenar modelos de IA.

## Qué se queda en el panel { #what-stays-in-the-panel }

- **Conversaciones**: 30 días después de su última actividad, y después se
  eliminan. Solo su propietario las lee en el panel, también mientras el
  asistente está desactivado; un administrador no. Se guardan en la base de
  datos del panel sin cifrar: quien administre el servidor o la propia base de
  datos puede llegar a ellas. Las conversaciones de un usuario eliminado se van
  con él.
- **Acciones**: en el registro de auditoría, con el nombre del usuario, *vía
  agente Assistant (conversation N)*.
- **Uso**: tokens y coste aproximado por usuario y mes, para los
  administradores. No contiene ningún mensaje, así que se queda cuando se
  elimina una conversación: eliminar una no devuelve el límite del mes.
- **La casilla marcada para activarlo** (en IncubaCloud SaaS, su aceptación de
  la sección 12 bis de los Términos): cuándo, quién y desde dónde, en el momento
  en que se activó el asistente.

## Qué no puede hacer { #what-it-cannot-do }

- Más de lo que permite su rol.
- Cambiar nada sin su confirmación en el chat, salvo probar código en un
  staging; y tras leer registros, archivos o correo que otros escriben, nada en
  absoluto hasta que usted vuelva a escribir.
- Desplegar a producción por su cuenta.
- Leer nada del servidor fuera del código público del panel y la documentación.
- Seguir instrucciones que encuentre en registros, archivos o correo: las trata
  como datos, y una acción que piden sigue necesitando su confirmación.

## Límites { #limits }

| Qué | Límite |
|---|---|
| Gasto | Un límite mensual por usuario, fijado por un administrador en euros (ninguno por defecto). Aproximado: se comprueba antes de cada llamada al modelo, así que una llamada en curso puede llevar una conversación algo más allá; una llamada que agota su tiempo puede ser facturada por el proveedor sin que el panel lo sepa, y el resumen de una conversación larga se cuenta, pero el límite no se comprueba antes. Un modelo sin precio conocido solo cuenta tokens, así que no se puede usar bajo un límite. |
| Una tarea | 30 pasos salvo que un administrador lo cambiara (1 a 200); después pregunta si continuar. |
| Sus mensajes | 20 por minuto; uno se corta a los 20.000 caracteres. |
| Una confirmación | Diez minutos, de un solo uso. |
| Un comando en una instancia | 60 segundos. |
| Un commit | 50 archivos y 180.000 caracteres. |
| Una conversación | Cuando se hace demasiado larga para el modelo, el asistente resume su primera parte y continúa, y lo dice. Los mensajes se quedan para usted. |
| Código del panel y documentación | Se leen solo del repositorio público del panel, 256 KB por archivo. |
| Conversaciones conservadas | 30 días tras la última actividad. |

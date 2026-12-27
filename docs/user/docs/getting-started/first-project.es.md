---
translates: d0854c107a5e
---
# Crear su primer proyecto { #create-your-first-project }

Un proyecto agrupa todo lo que pertenece a un cliente o a un producto: sus
instancias, sus repositorios, sus entornos. Todo despliegue de Odoo en
IncubaCloud vive bajo un proyecto.

!!! info "¿Para qué sirven los proyectos?"
    Un proyecto reúne lo que pertenece a un mismo cliente, y sus entornos
    (staging y producción). También delimita qué puede ver cada miembro del
    equipo.

## 1. Abra el panel { #1-open-the-dashboard }

Desde `/cloud`, pulse **Nuevo proyecto** arriba a la derecha. Se desliza un
panel lateral con el formulario del proyecto.

## 2. Rellene lo básico { #2-fill-in-the-basics }

- **Nombre**: el nombre de su cliente o del producto. Aparece en listados y
  migas de pan.
- **Descripción** (opcional): una nota breve para su equipo.

## 3. Conecte un repositorio Git (opcional, recomendado) { #3-connect-a-git-repository-optional-recommended }

Si su código ya está en GitHub, en **Proyectos** pulse **Importar desde GitHub**
en vez de **Nuevo proyecto**, y pegue la URL del repositorio. El panel lee la
estructura del proyecto y lo crea con sus repositorios y su instancia de
producción:

- `.copier-answers.yml` → estructura **doodba**. Tomamos las respuestas
  (versión de Odoo, versión de Postgres, repositorios, addons) y le rellenamos
  los valores por defecto.
- `.gitmodules` → estructura **Odoo.sh**. Registramos los módulos para que su
  código propio esté disponible en el despliegue.

**Nuevo proyecto** no lee ninguna estructura: añada sus repositorios a mano en su
pestaña **Repositorios**. Si aún no tiene repositorio, omita este paso: podrá
añadirlo más tarde en la misma pestaña, en la **Configuración** del proyecto.

!!! warning "Repositorios privados"
    Para repositorios privados de GitHub, instale la **GitHub App** de la
    plataforma (`Configuración → GitHub`), que concede acceso al repositorio
    sin compartir credenciales, o guarde un token de acceso personal en
    `Configuración → GitHub`. Una URL con un token dentro
    (`https://<token>@github.com/su-org/su-repo.git`) se rechaza: las
    credenciales nunca viajan en la URL.

## 4. Elija un destino de copias { #4-pick-a-backup-destination }

El **Destino de copias** se aplica a toda instancia de producción del
proyecto, salvo que una instancia fije el suyo. Una instancia de producción no
puede desplegarse sin destino: elija uno aquí, en la instancia, o para todas
las instancias de producción en **Configuración → General → Destino de copias
por defecto**. Vea [Configure las copias de seguridad](../backups/index.md)
para el recorrido completo, y
[Antes de crear la primera instancia](../instances/index.md) para lo que
necesita el primer despliegue.

## 5. Guarde { #5-save }

Llega a la página de detalle del proyecto. La barra lateral lista los entornos
(ninguno todavía) y un botón le invita a desplegar la primera instancia.

[:octicons-arrow-right-24: Siguiente: despliegue su primera instancia](first-deploy.md)

## Entornos { #environments }

Cada proyecto admite:

- **Una instancia de producción.** La que ve el cliente. Sus despliegues
  siguen el flujo de reconstrucción segura (prueba de arranque antes del
  cambio).
- **Muchas instancias de staging.** Para copias de prueba. Comparten la
  configuración con producción pero usan bases de datos independientes. Sus
  despliegues pasan por la misma prueba de arranque.

Puede clonar los datos de producción a una instancia de staging en cualquier
momento (vea [Copias de seguridad → Restaurar](../backups/restore.md)).

## Compruebe que funcionó { #verify-it-worked }

- [x] El nuevo proyecto aparece en la lista de su panel `/cloud`.
- [x] Al abrirlo se ven la barra lateral y una llamada a `Desplegar instancia`.
- [x] Si importó un repositorio, el proyecto muestra sus repositorios y su instancia de producción.

## Resolución de problemas { #troubleshooting }

??? note "La conexión al repositorio dice \"unable to authenticate\""
    Compruebe primero que la URL funciona desde su terminal:
    `git clone <su-url> /tmp/test-clone`. Si funciona, verifique que la
    instalación de la GitHub App cubre este repositorio (o que el token está
    activo).

??? note "Estructura no detectada"
    Buscamos `.copier-answers.yml` y `.gitmodules` en la raíz del
    repositorio. Si no hay ninguno, tratamos el repositorio como un código
    genérico: puede desplegar igualmente, pero pierde el autorrelleno de
    versiones y de la lista de módulos.

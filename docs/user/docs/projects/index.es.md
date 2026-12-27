---
translates: 15f78c4c21cd
---
# Proyectos { #projects }

Un **proyecto** agrupa todo lo que pertenece a un cliente o a un producto: sus
instancias, sus repositorios, sus entornos.

## Conceptos { #concepts }

- **Proyecto**: contenedor de nivel superior. Pertenece a su cuenta.
- **Entorno**: producción o staging. Cada proyecto tiene una producción y
  cualquier número de stagings.
- **Repositorio**: URL de Git donde viven sus módulos propios, en GitHub o en
  [GitLab](gitlab.md). Se detecta como doodba (por `.copier-answers.yml`) o
  como Odoo.sh (por `.gitmodules`).
- **Destino de copias**: adónde van las copias de seguridad: un bucket
  compatible con S3 o un servidor SFTP. Se hereda del proyecto salvo que se
  sustituya por instancia.

!!! note "Odoo Enterprise"
    Un proyecto puede desplegar Odoo Community u Odoo Enterprise. El propio
    panel funciona solo sobre Community, e IncubaCloud no proporciona
    Enterprise: para una instancia Enterprise, usted aporta su código en sus
    repositorios y necesita su propia suscripción de Odoo Enterprise
    («On-premise») de Odoo S.A. Vea
    [Software de terceros](../reference/third-party.md#odoo-enterprise).

## Repositorios { #repositories }

Los repositorios de un proyecto son repositorios de **GitHub**, escritos
`https://github.com/<propietario>/<repo>` (otras formas de escribir una
dirección de GitHub se reescriben a esta), o los de un servidor de GitLab
[añadido al panel](gitlab.md). Cualquier otro host se rechaza. La
lista del proyecto se copia a cada instancia creada en él; la lista propia de
una instancia es la que usan sus despliegues.

### Repositorios privados { #private-repositories }

El panel lee un repositorio privado con credenciales de **Configuración →
GitHub**: la **GitHub App** o un **Token de acceso personal**, que además llega a
repositorios que la App no alcanza (`odoo/enterprise`, por ejemplo). Un token
escrito dentro de la URL del repositorio se rechaza.

Cuando crea la App desde **Configuración → GitHub**, la página de preparación
pregunta dónde crearla: **Mi cuenta** o **Una organización**, con el nombre
que aparece en su URL de GitHub. Crearla bajo una organización requiere que
usted sea propietario o gestor de apps de esa organización; de lo contrario,
GitHub la rechaza. Una App creada bajo su cuenta puede instalarse igualmente
en cualquier organización, porque es pública.

Solo la App recibe las notificaciones de push y de pull request de GitHub, que
necesitan la **Reconstrucción automática al hacer push** y las
[vistas previas de pull requests](../instances/index.md#pull-request-previews),
y solo en un panel al que GitHub pueda llegar desde internet. Un token da
acceso, con despliegues y reconstrucciones manuales.

### Qué módulos aporta un repositorio { #which-modules-a-repository-brings }

Cada fila de repositorio tiene **Módulos** y **Excluir**:

- **Módulos** vacío (se muestra `ALL`) hace que todos los módulos del
  repositorio estén disponibles para la instancia.
- **Módulos** con nombres hace disponibles **solo esos**: la lista sustituye a
  `ALL`, no se suma a él.
- **Excluir** quita módulos de `ALL`. Solo tiene sentido mientras **Módulos**
  está vacío.

*Disponible* no es *instalado*. El primer despliegue instala solo `base` y el
módulo de inicio de sesión del panel; el resto lo instala usted desde las
**Aplicaciones** de Odoo, o vienen instalados con una base de datos que
restaure.

!!! note "Módulos `auto_install` y `ALL`"
    Odoo instala por sí mismo un módulo marcado como `auto_install` en cuanto
    están instalados todos los módulos de los que depende: en el primer
    despliegue, o más tarde cuando instala algo desde **Aplicaciones**. Con
    `ALL`, todos los módulos así del repositorio están disponibles, de modo
    que se instalan en cuanto lo están sus dependencias, lo quiera o no. Para
    dejar uno fuera, liste en su lugar los módulos que quiere o póngalo en
    **Excluir**.

Dos repositorios que aportan un módulo con el mismo nombre detienen el
despliegue con una alerta de conflicto; **Excluir** en uno de ellos es la
salida habitual.

### Módulos en subcarpetas { #modules-in-subfolders }

Un repositorio puede guardar módulos en carpetas por debajo de su raíz, como
`addons_external` o `vendor/oca`. Solo se cargan los módulos de la raíz salvo
que la fila nombre esas carpetas: **Añadir subcarpeta**, bajo **Módulos** y
**Excluir**, añade una con sus propios **Módulos** y **Excluir**, que se leen
como los de la raíz. Una vez leída la rama, las carpetas de la rama que
contienen módulos aparecen al lado, listas para añadir. Una subcarpeta sin
módulos no carga nada, y el registro del despliegue lo dice.

- Al importar un proyecto Doodba, las claves `repositorio/carpeta` de su
  `addons.yaml` se leen como subcarpetas de ese repositorio.
- Al importar un repositorio de Odoo.sh, se añaden como subcarpetas del
  repositorio principal todas sus carpetas que contienen módulos, fuera de
  sus submódulos.
- Cuando hay módulos instalados sin código, la tarjeta **Almacenamiento**
  nombra los que contiene una subcarpeta de un repositorio que su fila aún no
  nombra.

### Congelar un repositorio { #freezing-a-repository }

Cada fila de repositorio de una instancia muestra el commit que la
instancia ejecuta, leído de su imagen tras su último despliegue o
reconstrucción, con un enlace a él. Odoo tiene su propia fila, la primera
de la lista. Una instancia que no se ha reconstruido desde que el panel lo
registra muestra **Aún sin registrar** hasta su próxima reconstrucción.

**Congelar** (el candado de una fila de repositorio o de la de Odoo, o
**Congelar todos**, que incluye Odoo) fija el repositorio al commit que la
instancia ejecuta. Cuando ese commit no se conoce (una fila añadida o
cambiada desde la última reconstrucción, una instancia aún sin
reconstruir), fija el commit al que apunta su rama en ese momento, y lo
indica. Mientras haya un despliegue o una reconstrucción de la instancia en
cola o en curso, congelar espera a que termine. Una vez congelado:

- cada despliegue y reconstrucción construye ese commit, no el más reciente de
  la rama;
- un push a la rama no reconstruye la instancia;
- el `requirements.txt` del repositorio no se vuelve a leer.

Descongele para volver a seguir la rama. En las filas de un proyecto, que
no ejecuta nada, **Congelar** fija el commit actual de la rama.

### Paquetes de Python y del sistema { #python-and-system-packages }

- El propio **`requirements.txt`** de un repositorio se lee en cada despliegue
  y reconstrucción (salvo en repositorios congelados), y lo que lista se
  instala.
- La pestaña **Dependencias**, del proyecto (como valor por defecto de las
  instancias nuevas) o de una instancia, tiene **pip.txt — Python** y
  **apt.txt — Sistema**: un paquete por línea, instalado en la imagen de la
  instancia en el siguiente despliegue o reconstrucción. **Sincronizar con
  proyecto**, en una instancia, trae las listas del proyecto.

Un paquete listado en un `requirements.txt` y en la pestaña Dependencias con
versiones distintas detiene la construcción con una alerta de conflicto de
dependencias: ábrala y elija cuál gana.

## Tareas habituales { #common-tasks }

- [Crear su primer proyecto](../getting-started/first-project.md)
- Añadir un repositorio a un proyecto existente (en el proyecto, **Configuración → Repositorios**)
- Llevar a producción lo que probó en un staging: fusione su rama en la de
  producción y reconstruya producción
- Dar acceso a un proyecto a un miembro del equipo (en el proyecto,
  **Configuración → Miembros**)

## Véase también { #see-also }

- [Instancias](../instances/index.md): lo que vive dentro de un proyecto.
- [Copias de seguridad](../backups/index.md): configuración por proyecto o por instancia.
- [Crear su primer proyecto](https://www.incubacloud.io/docs/first-project): el flujo más habitual, paso a paso.

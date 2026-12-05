---
translates: d401d391ab7c
---
# Límites { #limits }

| Qué | Límite |
|---|---|
| Llamadas de todos sus agentes juntos | 120 por minuto por defecto (los administradores lo cambian en **Configuración → Límites de peticiones**) |
| Una respuesta | 20 KB, por debajo de los 25.000 tokens que Claude Code toma de una herramienta por defecto; los registros, listas y correos más largos vienen en páginas, y el agente pide la siguiente; la salida de un comando se corta y lo dice |
| Un comando (`run_command`, `run_host_command`) | 60 segundos; lo que deja ejecutándose en segundo plano no se detiene. Se aplican los límites de peticiones de la terminal |
| Una aprobación | 10 minutos, de un solo uso |
| Un enlace de descarga de copia | 15 minutos, de un solo uso |
| Un enlace de inicio de sesión a una instancia | 60 segundos, de un solo uso |
| El acceso de un agente (IncubaCloud SaaS) | Renovado por el cliente cada pocos minutos mientras no lo revoque; desconectado tras 30 días sin usar |

Las operaciones largas (desplegar, reconstruir, copias de seguridad, clones,
restauraciones, traslados) responden al instante con un trabajo, que el agente
sigue hasta que termina.

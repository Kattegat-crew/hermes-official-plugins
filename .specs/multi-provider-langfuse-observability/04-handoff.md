# Langfuse multiproveedor — relevo del 29 de noviembre de 2026

> **Estado vigente — actualización del 30 de noviembre de 2026.** Este bloque reemplaza el
> estado operativo del snapshot histórico que sigue debajo; se conserva ese relato para
> trazabilidad, no como descripción del estado actual.

## Estado actual

- La especificación y el diseño siguen aprobados; los ocho grupos de tareas T-01–T-08 están
  completos. El código de telemetría multiproveedor está en `89ef052a` (`feat(langfuse-fleet):
  add multi-provider telemetry`). La rama autorizada es
  `feat/langfuse-multiprovider-observability`; los 14 commits de implementación que ya tenía son
  cambios Langfuse relacionados. Esta actualización de handoff se entrega en un commit documental
  separado. Se publica solo esa rama, nunca `main`; está basada en una base anterior y no se rebasó
  en esta operación.
- **DEV:** el plugin se activó para los perfiles DEV configurados, sin incluir Nancy; el par de
  mapeos de Nancy y el archivo generado que agregó este rollout se retiraron sin tocar su estado
  previo. Hay trazas reales posteriores al reinicio de Roshi, con `bot:roshi`, entorno `development`,
  proveedor `custom` y modelo `deepseek-v4-flash`. No se generaron eventos sintéticos.
- **PROD:** el runtime ya tenía `langfuse-fleet` instalado y enlazado a 13 perfiles; 11 archivos de
  configuración lo habilitan explícitamente y 12 deshabilitan el plugin oficial. Se reemplazaron
  únicamente `__init__.py` y `legacy_ingestion.py` y se añadió `telemetry.py` desde el commit indicado.
  El SDK aislado `langfuse==4.15.2` ya existía en el store Python 3.14; no se instaló ninguna
  dependencia ni se modificaron perfiles, mapeos o credenciales.
- Se preservó la política PROD existente `HERMES_LANGFUSE_CAPTURE=sanitized`; no se cambió a
  `metadata` ni a `full`. **`sanitized` no es captura sin contenido:** conserva contenido tras
  aplicar la sanitización configurada. El cambio multiproveedor añade identidad/uso de generaciones
  sin ampliar la política de captura.
- La importación del plugin nuevo pasó con el intérprete Hermes real y el SDK existente. El contenedor
  compartido `hermes-agent` se reinició con espera de 30 s a las `2026-11-30 20:04:28 UTC` y quedó
  activo. El journal posterior no muestra avisos/error de Langfuse. Aún no hay una traza real posterior
  a ese reinicio; no se enviará tráfico sintético. La entrega efectiva PROD queda pendiente de la
  siguiente interacción real y de su comprobación por metadatos únicamente.
- Rollback de código respaldado en
  `/opt/hermes/data/backups/langfuse-fleet-before-multiprovider-20261130T200216Z` (directorio `0700`,
  archivos `0600`, root). Restaurar los dos archivos respaldados, retirar `telemetry.py` y reiniciar
  `hermes-agent`; no tocar el spool existente.
- La nota histórica sobre Council en la sección inferior registra el estado del recibo en ese
  momento. El usuario declinó papeleo adicional de Council; no es una tarea técnica pendiente ni un
  gate de esta entrega.

## Snapshot histórico del 29 de noviembre

**Para retomar:** la implementación local está verificada y una traza sintética llegó a Langfuse PROD.
El plugin **no está desplegado ni activado** en el runtime de Hermes de DEV o PROD. No hubo commit
ni push. El primer paso operativo es conseguir la aprobación para un despliegue acotado en DEV; la
autorización del canario no se extiende al despliegue ni a otra ejecución.

## Candidato y evidencia local

- Worktree: `/opt/hermes-agent-data/repos/hermes-official-plugins-worktrees/langfuse-multiprovider`. Rama: `feat/langfuse-multiprovider-observability`. `HEAD` sigue en la base `f59887e36a940dfd6546704f28f1b9e59eaae843` de `fix/langfuse-v2-rest-02-hermes-hooks`, no en `main`.
- Estado al cierre: índice vacío; seis archivos modificados y dos nuevos bajo `langfuse-fleet/`; `.atl/` y la carpeta de esta especificación siguen sin seguimiento. No confundir este candidato con el contenido de `HEAD`.
- [T-08](03-tasks.md#stage-4--local-closeout): suite independiente con SDK **4.15.2**, sin red (`unshare -n`): **1.483 pasaron, 2 se omitieron, 0 fallaron** (16,44 s). Las omisiones corresponden al fallback sin SDK, inalcanzable en ese intérprete, y al almacén externo del SDK, no aprovisionado. `git diff --check` no reportó errores.
- Las revisiones independientes verificaron las correcciones de privacidad de nombres, cálculo de costo frente a uso y alias de resumen; la revisión de los contratos REST legacy y OTLP simulado no encontró un bloqueo atribuible al candidato. **El Council final no devolvió `listo`**: esas revisiones y el canario no sustituyen esa puerta. El apartado operativo de `03-tasks.md` describe el cierre local anterior al canario; el despliegue que allí queda pendiente sigue abierto.

## Canario único: DEV aislado → Langfuse Hermes-Casinos en PROD

El candidato se ejecutó fuera del runtime activo en un home temporal de DEV, con spool nuevo, captura limitada a metadatos y eventos de hooks sintéticos. Se verificó la ingesta **REST legacy** real: GET de proyecto **200**, un POST **207** con **7/7 eventos confirmados**, cero errores y cero eventos pendientes en el spool. El GET por ID exacto devolvió **200** para la traza `7210c493c97642e7b8eca21f2f67709b`: una raíz, dos generaciones cerradas, proveedor solicitado diferenciado del que atendió y proveedor efectivo no inferido cuando faltaba. La caché de lectura reportada como **3** se distinguió de la no disponible; esta última no se convirtió en cero. No se observaron prompts, respuestas ni marcadores sintéticos de privacidad.

Esto prueba el trayecto de ingesta y lectura del candidato aislado. **No** prueba llamadas reales a modelos, gateways o perfiles, compatibilidad OTLP en el servidor ni un despliegue de Hermes. No se activaron perfiles ni se reiniciaron servicios.

**Trazabilidad:** SHA-256 del manifiesto de seis archivos de runtime: `aab4a0057827c9def8b49b9d8e996ed23c7f4ffdfddae65fa291f35c301955ce`. Los marcadores y el manifiesto del canario están en `/tmp/hermes-langfuse-canary.MVSTKtAG/`; el recibo final de Council, en `/tmp/langfuse-multiprovider-plan-review-final/receipt.json`. Son archivos efímeros de DEV. No volver a ejecutar el driver con la autorización ya consumida.

## Qué falta antes de operar

1. **DEV:** recabar autorización del perfil, alcance del despliegue y posible reinicio; confirmar el diff y el candidato contra el manifiesto, y conciliar las objeciones pendientes de Council con el plan corregido. Definir comprobaciones y reversión antes de activar.
2. **Credenciales y privacidad:** el par acotado existe en una fuente local de DEV con modo `0600`; no se encontró en la búsqueda de Vaultwarden. La excepción de uso fue de una sola vez; registrar el par en Vaultwarden conforme al alcance autorizado antes de reutilizarlo. Validar el tratamiento de metadatos de atribución y `userId`, y revisar el spool histórico: el cambio no lo reescribe ni lo anonimiza.
3. **Validación DEV y decisión PROD:** tras la autorización, verificar telemetría con tráfico controlado del runtime de DEV y observar errores, spool y reversión. Solo con evidencia DEV y autorización explícita de PROD, evaluar una activación acotada en producción. No volver a pedir aprobación de la especificación, el diseño o la implementación local ya autorizados; sí respetar las puertas de operación, credenciales y publicación que aún aplican.

# Auditoría de uso de las herramientas del hub

2026-12-02. **Fase 1 (captura) implementada. Fase 2: informe en `/usage`, búsqueda de cambios, CSV e histórico parcial implementados; faltan los agregados diarios y la purga.** La sección 2 describe la situación previa.

## 1. Qué debe responder

1. **Uso:** qué herramientas se usan, cuánto, desde qué canal y cuáles no se usan.
2. **Cambios:** qué se ha escrito en Shopify, en qué tienda y recurso, cuándo, desde qué canal y con qué resultado.
3. **Fiabilidad:** qué falla, con qué error y cuánto tarda.

**Actualización 2026-12-17:** con el hub tras el SSO, cada acción se atribuye al usuario (`actor`: correo del SSO, `mcp:<etiqueta>` para el MCP con token personal, `sistema` para procesos de fondo). Sigue sin guardarse IPs ni identificadores de equipo. Antes de esa fecha el campo `actor` es nulo. Se audita el uso y quién lo hace. El informe semanal queda fuera por ahora.

## 2. Situación actual (comprobada en código, base de datos y contenedores)

### Rastro por herramienta

| Herramienta | Rastro actual | Carencia |
|---|---|---|
| Administración (producto, colección, variante, metacampos, global, duplicados, rejilla, precios, valores, categorías) | `admin_operations` + `admin_operation_items`, con antes/después | Solo cubre esta herramienta |
| Traducción en lote, campañas, revisión | `translation_batches`, `translation_batch_items`, `translation_campaigns` | Estado del trabajo, no desde qué canal |
| Galería de variantes | `gallery_jobs` | Sin canal de origen |
| Cola de traducción antigua | `localization_jobs`, `publication_records` | Casi sin uso (9 trabajos, 2 publicaciones, 24-09) |
| Stock | `stock_schedules` (solo programaciones); el cambio inmediato va al log | El cambio inmediato no queda en la base de datos |
| Etiquetado masivo, traducir colecciones | Solo log | Se pierde con el log |
| Edición directa de traducción (`/api/shopify/translations`) | `product_field_sync_state` (último estado) | Sin historial |
| **GraphQL genérico (`/api/shopify/graphql`, usado por el MCP)** | Solo la línea de acceso | **No se sabe qué se escribió** |
| Configuración de tiendas (`PUT /api/stores`), glosario, emparejado de SKU | Como mucho, el estado final | Sin historial de cambios |

### Otros hechos relevantes

- **Los logs no sirven como auditoría.** Docker usa `json-file` sin configuración y, tras el despliegue de hoy, los logs de `app` empiezan en el contenedor nuevo (09:06 UTC).
- **Hay consumidores que no son ni la web ni el MCP.** `marketing-tools-web-1` está conectado a la red del hub, y entre las 09:08 y las 09:10 UTC de hoy un contenedor temporal de esa red hizo 338 llamadas a `/api/shopify/graphql`. El log no permite saber si eran lecturas o escrituras.

### Histórico recuperable

| Fuente | Registros | Desde |
|---|---|---|
| `admin_operations` (894 operaciones, unos 15.800 elementos) | detalle con antes/después | 16-11 |
| `translation_batches` (389) y sus elementos (9.217) | estado por campo | 06-10 |
| `translation_campaigns` | 37 | 15-10 |
| `stock_schedules` | 39 | 10-11 |
| `gallery_jobs` | 5 | 02-12 |

No se puede reconstruir: lecturas, etiquetado, stock inmediato, colecciones y escrituras por GraphQL genérico.

## 3. Principios

- **No bloquea ni añade pasos.** Sin confirmaciones nuevas (política de dirección). Si falla la auditoría, la operación sigue y se anota el fallo.
- **Captura central**, no ruta por ruta: una herramienta nueva queda auditada sin código adicional.
- **Sin secretos:** nunca tokens ni cabeceras de autorización; cuerpos recortados y campos personales (email, teléfono, dirección, nombre de cliente) enmascarados.

## 4. Arquitectura

```
Web ─────────┐
MCP ─────────┼─► middleware HTTP ──► audit_events        (qué se usa)
Otras apps ──┘          │ request_id
Procesos de fondo ──────┤
                        ▼
        shopify_graphql_payload()  ─► audit_shopify_writes (qué se cambió)
        gallery_app_call(POST)     ─┘
                        ▼
              /usage  ·  CSV
```

### 4.1 Capa de uso: middleware en FastAPI

Un evento por petición a `/api/*` y por apertura de pantalla. Se excluyen `/health`, favicon y los sondeos de estado (`/api/process`, estado de trabajos), que solo meten ruido.

Un catálogo único (`hub/audit.py`) traduce `(método, ruta)` a herramienta, acción y tipo (`lectura` / `escritura`). Una ruta sin catalogar se registra como `sin_clasificar` y aparece destacada en el informe.

### 4.2 Capa de cambios: el punto de salida a Shopify

Las llamadas GraphQL a Shopify pasan por `shopify_graphql_payload()`; las minigalerías, por `gallery_app_call()`. Registrando ahí cada **mutación** se cubren de una vez el MCP, etiquetas, stock, colecciones, traducciones, lotes y procesos de fondo.

Se guarda: tienda, nombre de la mutación, GIDs afectados, variables (recortadas y enmascaradas), resultado, `userErrors` y duración. Las subidas de ficheros se registran a través de las mutaciones que las crean y asocian, sin guardar binarios.

- **Límite:** de una mutación genérica se sabe lo que se envió, no el valor anterior. Leerlo antes duplicaría llamadas. El antes/después se mantiene donde ya existe (`admin_operations`), enlazado por `request_id`.
- **Detalle técnico:** el contexto de la petición (`contextvars`) no pasa solo a los `ThreadPoolExecutor`. Hay que copiarlo al lanzar cada tarea; si no, las escrituras en paralelo quedan huérfanas.
- **Fuera de alcance:** cambios hechos directamente en el admin de Shopify o por apps que no pasan por el hub.

### 4.3 Canal

| Canal | Cómo se detecta |
|---|---|
| `web` | cabecera o cookie fija que pone la propia interfaz |
| `mcp` | el servidor MCP reenvía `X-Hub-Channel` y el nombre de la herramienta |
| `api` | resto: otras apps y scripts |
| `fondo` | campañas, reaprovisionamientos, galería y worker |

La herramienta MCP real (`edit_translation`, `search_orders`…) solo la conoce el servidor MCP; por eso tiene que enviarla él.

El canal `api` no distingue una aplicación de otra. Si hiciera falta, cada una podría enviar su nombre en una cabecera (identifica el sistema, no a una persona).

### 4.4 Datos (migración `023_usage_audit.sql`)

```sql
CREATE TABLE audit_events (
  id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  request_id uuid NOT NULL,
  channel text NOT NULL CHECK (channel IN ('web','mcp','api','fondo')),
  tool text NOT NULL,
  action text NOT NULL,
  mcp_tool text,
  is_write boolean NOT NULL,
  status integer,
  duration_ms integer,
  stores text[] NOT NULL DEFAULT '{}',
  detail jsonb NOT NULL DEFAULT '{}',
  error text
);
CREATE INDEX ON audit_events (at);
CREATE INDEX ON audit_events (tool, at);
CREATE INDEX ON audit_events (request_id);

CREATE TABLE audit_shopify_writes (
  id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  request_id uuid NOT NULL,
  store_code text NOT NULL,
  mutation text NOT NULL,
  resource_gids text[] NOT NULL DEFAULT '{}',
  document text,           -- texto de la mutación
  variables jsonb,
  ok boolean,              -- NULL: sin respuesta, resultado desconocido
  errors jsonb,
  duration_ms integer
);
CREATE INDEX ON audit_shopify_writes (at);
CREATE INDEX ON audit_shopify_writes (request_id);
CREATE INDEX ON audit_shopify_writes USING gin (resource_gids);

ALTER TABLE admin_operations ADD COLUMN request_id uuid;
```

La escritura de eventos va a una cola en memoria que un hilo vuelca por lotes. Las mutaciones de Shopify se insertan antes de enviar (`ok` nulo) y se completan con la respuesta, para que un reinicio no borre la prueba de un intento.

**Retención:** eventos de lectura 90 días, escrituras 12 meses, agregados diarios (`audit_daily`, fase 2) sin caducidad. La purga diaria llega con la fase 2. El tamaño se revisa tras dos semanas de datos reales (hoy la base ocupa 53 MB).

## 5. El informe

### 5.1 Pantalla `/usage` («Uso y auditoría»)

Filtros: periodo, herramienta, canal, tienda y resultado.

| Bloque | Contenido |
|---|---|
| Resumen | usos, escrituras en Shopify y % de fallos, comparados con el periodo anterior |
| Adopción | usos y días activos por herramienta; herramientas sin uso; evolución semanal |
| Cambios | escrituras por tienda y herramienta: correctas, fallidas, omitidas, desconocidas |
| Fiabilidad | errores más repetidos, herramientas con más fallos, duración mediana y p95, trabajos interrumpidos |
| Trazabilidad | buscar por GID o SKU y ver la cronología de cambios sobre ese producto |
| Cobertura | rutas sin clasificar, eventos perdidos |

La búsqueda por SKU requiere resolver SKU → GID, porque muchas mutaciones solo llevan el GID.

### 5.2 Salidas

- `GET /api/usage/summary?from&to`: JSON del resumen.
- `GET /api/usage/events.csv` y `/api/usage/writes.csv`: exportación.

### 5.3 Cómo leerlo

- Un uso es una **acción** (aplicar, publicar, buscar), no cada petición interna; un lote de 250 variantes cuenta como un uso y 250 elementos.
- No calcular «horas ahorradas»: los datos no lo sustentan.
- El histórico anterior a la implantación se muestra aparte y marcado como parcial.

## 6. Privacidad

No se registra quién usa las herramientas. Las variables de las mutaciones pueden contener datos de clientes, así que se enmascaran antes de guardarlas (principio de «sin secretos»). La columna `operator` de `admin_operations` se queda como está, con su valor fijo `local`.

## 7. Plan por fases

| Fase | Alcance | Se da por hecha cuando |
|---|---|---|
| 1. Captura (hecha) | migración, `hub/audit.py`, middleware, registro en los dos puntos de salida, cabeceras MCP | una acción de prueba por herramienta y canal aparece con sus mutaciones; con la tabla de auditoría fallando, la operación sigue funcionando |
| 2. Informe | `/usage`, CSV, histórico parcial, agregados y purga | las cifras de un día cuadran con las tablas existentes |

La fase 1 va primero porque lo que no se registre ahora no se podrá recuperar. Antes de desplegar la migración, copia con `scripts/backup.sh`. Un push a `main` despliega solo.

## 8. Comportamiento de la captura

- Las escrituras del hub que no son mutaciones de Shopify (glosario, tiendas, emparejado de SKU…) guardan parámetros y cuerpo enmascarados en `audit_events.detail`.
- Si la base de datos de auditoría falla, la operación sigue. Los eventos de uso esperan en memoria; las mutaciones enviadas durante el fallo (y los 30 s siguientes) no se guardan, quedan en el log y se contabilizan en el evento «registros perdidos».
- Cada reintento ante `THROTTLED` aparece como un intento propio.
- Los trabajos de fondo dejan un evento por paso con actividad. No guardan el canal de quien creó el trabajo.
- Las pestañas abiertas antes del despliegue se reconocen como `web` por la cabecera `Referer`.

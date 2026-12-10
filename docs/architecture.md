# Diseño y arquitectura — PoE2-RAG

> Estado: **diseño del MVP acordado; ingesta, recuperación léxica, recuperación densa, reranking,
> generación y CLI implementados**.
> Implementados el modelo de dominio de §4, el puerto `PatchCatalog` con su adaptador TOML, el caso de uso
> `AnswerQuestion` de §5.1 con sus puertos de consulta (probado con *fakes*), el primer corte de ingesta de
> §5.2: `IngestSource`, el repositorio JSON de chunks, el fetcher de snapshots locales, el parser de notas de
> parche y la fuente poe2db (fetcher HTTP respetuoso con caché y parser de páginas de gemas), los dos índices
> de §5.3 a §5.5: `ReindexCorpus`, el tokenizador determinista, el adaptador BM25
> Okapi, el embedder local `bge-base-en-v1.5` y el índice vectorial sobre Chroma embebido, el reranker
> cross-encoder y el adaptador de Claude con citas nativas, todos probados con fakes, con un embedder
> determinista y, de punta a punta, sobre el repositorio JSON del corpus. La configuración (`config.py`), el
> composition root (`bootstrap.py`) y los comandos `ingest`, `ask` y `eval` de la CLI de
> [ADR-0006](adr/0006-cli-como-interfaz.md) cierran el recorrido de §5: `eval` implementa la mitad de
> recuperación de la evaluación de §8 (Hit@K, MRR y tasa de recuperación obsoleta, §5.6) a costo cero de
> API. Todavía no: el adaptador de poe2wiki.net y la evaluación de generación.
> Las decisiones se registran como ADR en [`docs/adr/`](adr/). Pendiente antes de implementar el adaptador de poe2wiki.net: una vía de acceso autorizada ([ADR-0002](adr/0002-fuentes-de-datos-mvp.md)).

---

## 1. Objetivo y alcance

Responder preguntas sobre *Path of Exile 2* con respuestas **correctas para un parche concreto** y **citadas** a su fuente.

**En alcance (v1):**
- Gemas de habilidad (activas y de soporte) y notas de parche.
- Consultas en lenguaje natural con respuesta generada y fuentes citadas.
- Filtrado determinista por versión de parche.
- Evaluación automática de recuperación y fidelidad.

**Fuera de alcance (v1):**
- Árbol de pasivas como grafo (GraphRAG).
- Cálculo de daño o de tiers de modificadores.
- Interfaz gráfica, multiusuario y despliegue en la nube.

---

## 2. Drivers de arquitectura

Ordenados por prioridad. Cada decisión de diseño se justifica contra esta lista.

| # | Driver | Por qué importa |
|---|---|---|
| D1 | **Vigencia temporal** | Una respuesta correcta para `0.1.1` puede ser falsa en `0.2.0`. Un dato obsoleto es peor que ninguno. |
| D2 | **Precisión léxica** | `increased` (aditivo) y `more` (multiplicativo) no son sinónimos. Los nombres propios requieren coincidencia exacta. |
| D3 | **Trazabilidad** | Toda afirmación de la respuesta debe poder rastrearse a un chunk y a su fuente. |
| D4 | **Evaluabilidad** | Cada cambio en el pipeline se mide contra un dataset fijo antes de aceptarse. |
| D5 | **Reemplazabilidad** | El vector store, el modelo de embeddings, el reranker y el LLM deben poder cambiarse sin tocar la lógica de negocio. |

---

## 3. Estilo arquitectónico

**Arquitectura hexagonal (puertos y adaptadores)** con dos flujos separados que comparten el modelo de dominio:

- **Ingesta (offline, escritura):** fuente → parseo → normalización → chunking → indexación.
- **Consulta (online, lectura):** pregunta → análisis → recuperación → reranking → generación → respuesta citada.
- **Evaluación:** consume el flujo de consulta como caja negra y mide resultados.

La ingesta y la consulta no se llaman entre sí: se comunican solo a través de los índices. Esto permite reindexar sin afectar la consulta y probar cada flujo por separado.

```text
              ┌──────────────── Dominio (sin dependencias externas) ────────────────┐
              │  Chunk · PatchVersion · Validity · Modifier · Query · Answer · ...  │
              └─────────────────────────────────────────────────────────────────────┘
                         ▲                                        ▲
   ┌─────────────────────┴─────────┐              ┌───────────────┴─────────────────┐
   │ Aplicación: Ingesta           │              │ Aplicación: Consulta            │
   │  IngestSource, ReindexCorpus  │              │  AnswerQuestion                 │
   └───────┬───────────────┬───────┘              └──────┬──────────────────┬───────┘
           │ puertos       │                             │ puertos          │
   SourceFetcher      LexicalIndex  ◄── índices ──►  LexicalIndex        LanguageModel
   DocumentParser     VectorIndex     compartidos     VectorIndex         Reranker
   Embedder           PatchCatalog                    PatchCatalog        Embedder
           ▲                                                 ▲
   Adaptadores: poe2db, wiki,                       Adaptadores: BM25, Chroma/Qdrant,
   patch notes, BM25, Chroma/Qdrant                 cross-encoder, proveedor de LLM
```

**Compromiso:** la hexagonal agrega interfaces y archivos comparado con un script lineal. Se acepta porque D4 y D5 exigen poder sustituir cada componente por un *fake* en tests y por otra implementación en producción.

---

## 4. Modelo de dominio

### 4.1 Cambios respecto del esquema del README

El esquema actual del README tiene dos problemas de diseño:

1. **`is_current_patch: true` es estado derivado guardado en el dato.** Se vuelve falso en cada parche nuevo y obliga a reescribir todo el corpus. Se reemplaza por un **rango de vigencia** y un **catálogo de parches** que sabe cuál es el actual.
2. **`doc_id: "gem_spark_v012"` mezcla identidad y versión.** Se separa en `entity` (estable: `active_gem:spark`) y la versión. Así se puede pedir "Spark en cualquier versión" o "todas las versiones de Spark".

### 4.2 Conceptos

| Concepto | Tipo | Responsabilidad e invariantes |
|---|---|---|
| `PatchVersion` | Value object | Versión `major.minor.patch` con hotfix opcional de una letra (`0.5.5e`), comparable (`0.5.5 < 0.5.5a < ... < 0.5.5z < 0.5.6`). Inmutable. Rechaza formatos inválidos: minúscula simple `a-z`, sin mayúsculas, sin dos letras, sin dígitos después de la letra y sin ceros a la izquierda. Un hotfix es una versión propia, nunca un alias de su parche base, porque cambia números de balance y D1 exige validez exacta. |
| `Validity` | Value object | Rango `[valid_from, valid_until)`. `valid_until` vacío = vigente. Responde `is_valid_at(version)`. Invariante: `valid_from < valid_until`. |
| `PatchRelease` | Value object | Un parche conocido y el día en que se publicó. El catálogo se construye con estas values, así que un parche conocido sin fecha no es representable y las fechas deben crecer estrictamente con las versiones. |
| `PatchCatalog` | Puerto de dominio | Parches conocidos, cuál es el actual (`current()`, el puntero configurado), cuál regía en una fecha (`current_at(day)`, la última publicación en o antes de ese día) y cuál es la primera versión declarada después de otra (`next_release(version)`). Esta última devuelve `None` solo cuando no hay una versión posterior; una versión no declarada o de otro tipo aborta con `InvalidPatchCatalogError`. Única fuente de verdad de "actual". |
| `EntityRef` | Value object | Identidad estable de lo que describe el chunk: `kind` (gema, soporte, mecánica, ítem, notas de parche) + `slug`. |
| `Modifier` | Value object | Modificador estructurado: `stat`, `value`, `kind` ∈ {`increased`, `reduced`, `more`, `less`, `added`, `flat`}. Resuelve D2 por estructura, no solo por búsqueda. |
| `Chunk` | Entidad | Unidad indexable: `chunk_id`, `EntityRef`, `Validity`, `section`, `text`, `tags`, `modifiers`, `SourceRef`. |
| `SourceRef` | Value object | URL, tipo de fuente y fecha de captura. Base de las citas (D3). |
| `Query` | Value object | Texto + `target_version` (por defecto, la actual del catálogo). La detección de entidades todavía no existe: es trabajo futuro, no una capacidad de este value object. |
| `RetrievedChunk` | Value object | `Chunk` + puntajes por etapa (léxico, denso, fusión, rerank). Permite depurar y evaluar. |
| `Answer` | Value object | Texto generado + lista de `Citation` que apuntan a `chunk_id`. Invariante: una respuesta sin citas se marca como "sin respaldo". |

### 4.3 Esquema de chunk propuesto

> Ejemplo ilustrativo. El parche que el sistema considera actual lo declara `current` en
> `config/patches.toml`; un chunk es vigente por su rango de `Validity`, nunca por una marca propia.
> El tramo de versión del `chunk_id` y de `validity` es el texto canónico de `PatchVersion`, así que
> puede llevar hotfix (`patch_notes:patch_notes:0-5-5e@0.5.5e#notes`). En las notas de parche, la
> clave de la entidad también lo lleva (`0-5-5e`): cada hilo del foro, incluido cada hotfix, es un
> delta que solo lista sus propios cambios. Por eso el hilo de `0.5.5e` no supersede al de `0.5.5` y
> ambos quedan abiertos. Solo una recaptura del mismo hilo supersede a la anterior.

El `text` de todo chunk empieza con **una** línea de contexto: `<Gema> — <Sección>` en poe2db
(`Spark — Properties`) y `Patch <versión> — <Encabezado>` en las notas (`Patch 0.5.5 — Ritual
Changes`), o `Patch 0.5.5b — Notes` en un hilo de hotfix sin encabezados. Cuando la página no trae ese
título, la línea usa el que el parser sintetiza: `Overview` si el hilo arranca con texto antes del
primer encabezado, y `rows <a>–<b>` si la primera columna de la tabla no numera niveles. Debajo va el
texto de la página tal cual, porque la cita lo copia. Esa línea cuenta para el presupuesto de tokens
del splitter y pone la entidad y la sección dentro del texto, porque el embedder denso y el reranker
puntúan solo el texto: el índice léxico además le concatena la entidad y la sección, y el LLM recibe
el `chunk_id` como título del documento con la entidad en su contexto, pero ninguno de esos
metadatos llega al denso ni al reranker. Los bloques en que se parte una sección larga ya llevaban la
suya con el rango o la parte (`Spark — levels 11–20`, `Patch 0.5.5 — Endgame Changes (part 2/3)`);
nunca se emiten dos y el `chunk_id` no cambia.

Cuando una sola línea supera el presupuesto —un `<li>` que el mirror trae como un párrafo de 7 000
caracteres—, esa línea se corta en pedazos en un límite seguro: primero fin de oración, después el
espacio entre palabras, y evitando las cláusulas con números mientras la ventana ofrezca otro
límite, para que `+12% to Fire Resistance` siga siendo la unidad que una cita o una consulta de
modificador necesita. Esa evitación es una preferencia, no una garantía: cuando todos los límites de
la ventana caen dentro de una cláusula numerada gana la ventana, porque un pedazo por encima del
presupuesto llega truncado al embedder y se pierde entero. Cada pedazo
es un bloque propio con la línea de contexto y conserva el espacio de su final, así que los cuerpos
concatenados reproducen la línea original carácter por carácter: no se pierde ni se duplica nada. Sin
una línea sobredimensionada ese camino no se ejecuta y los `chunk_id` quedan byte a byte como estaban.

```json
{
  "chunk_id": "poe2db:active_gem:spark@0.1.1#description",
  "entity": { "kind": "active_gem", "slug": "spark", "name": "Spark" },
  "validity": { "valid_from": "0.1.1", "valid_until": null },
  "section": "description",
  "tags": ["Spell", "Lightning", "Projectile"],
  "modifiers": [
    { "stat": "mana_cost", "value": 12, "kind": "flat" }
  ],
  "source": {
    "type": "poe2db",
    "url": "https://poe2db.tw/us/Spark",
    "captured_at": "2026-10-29"
  },
  "text": "Spark — Description\nLaunch a spray of sparking Projectiles ..."
}
```

---

## 5. Casos de uso

| Caso de uso | Flujo | Entrada → Salida |
|---|---|---|
| `IngestSource` | Ingesta | Identificador de fuente → chunks persistidos en `data/processed/` |
| `ReindexCorpus` | Ingesta | Corpus procesado → índices reconstruidos (el léxico y el denso) |
| `RetrieveContext` | Consulta | `(texto, versión)` → `RetrievalResult`: parche objetivo + chunks entregados, en el orden exacto que usa la generación |
| `AnswerQuestion` | Consulta | `(texto, versión)` → `AnswerResult`: `Answer` con citas + chunks entregados; delega la recuperación en `RetrieveContext` |
| `RunEvaluation` | Evaluación | Dataset de evaluación → reporte de métricas de recuperación |

La CLI de [ADR-0006](adr/0006-cli-como-interfaz.md) es el **adaptador de entrada** de esos casos de uso:
`ingest <fuente> <ruta>` encadena `IngestSource` y `ReindexCorpus`, `ask "<pregunta>" [--patch <versión>]`
llama a `AnswerQuestion` y `eval [--dataset <ruta>] [--k 1,3,5] [--output-dir <ruta>]` llama a
`RunEvaluation`. No contiene lógica de negocio: traduce argumentos, presenta el resultado y traduce
los errores esperados a una línea y un código de salida. `config.py` resuelve la configuración desde el
entorno y `bootstrap.py` es el composition root: el único módulo que arma los adaptadores (§7).

### 5.1 Flujo de `AnswerQuestion`

1. **Análisis de la consulta:** detectar entidades (nombres de gemas), tipo de modificador mencionado y versión objetivo. Sin versión explícita, usar la actual del `PatchCatalog`.
2. **Pre-filtrado por vigencia:** ambos índices reciben el filtro `is_valid_at(target_version)`. **El filtro se aplica antes de la fusión**, nunca después: si se filtra tarde, RRF ya mezcló rankings con datos obsoletos y el top-K queda con huecos. Si un índice devuelve un chunk que no es vigente para la versión objetivo, `AnswerQuestion` falla con `StaleChunkError` en vez de descartarlo: el contrato del índice está roto y descartar dejaría el mismo hueco. El adaptador léxico del MVP filtra sobre los objetos de dominio (`Chunk.is_valid_at`) y rankea solo los candidatos vigentes; el adaptador de Chroma filtra **dentro de la consulta** con el entero ordenable de [ADR-0003](adr/0003-vector-store-chroma.md), que es un detalle suyo y no del puerto.
3. **Recuperación híbrida:** BM25 (top-N) y vectorial (top-N). En el MVP las dos búsquedas corren en serie; paralelizarlas es una decisión del adaptador, no del caso de uso. Las dos están implementadas: el índice léxico de §5.4 y el denso de §5.5.
4. **Fusión:** Reciprocal Rank Fusion sobre ambos rankings.
5. **Reranking:** un cross-encoder (`BAAI/bge-reranker-base` en el MVP) puntúa cada par `(consulta, texto del chunk)` sobre el top-M fusionado y devuelve como mucho el top-K final. El adaptador carga el modelo perezosamente y solo agrega `scores.rerank`: los puntajes de las etapas anteriores se conservan, así un chunk que el reranker bajó pero la fusión puso primero sigue siendo visible (§4.2). El orden es total — puntaje descendente y, en empate, `chunk_id` ascendente — de modo que dos corridas sobre los mismos candidatos devuelven el mismo ranking; un `limit` no positivo falla en vez de devolver vacío, y una lista vacía de candidatos devuelve vacío sin cargar el modelo.
6. **Construcción de contexto:** cada chunk se entrega al LLM en el orden del contexto, con su `chunk_id` como `title` del documento y un `context` con nombre de la entidad, vigencia y URL de la fuente (se le muestra al modelo, nunca se cita). El texto del chunk se parte en un bloque `text` por línea no vacía, porque el bloque es la unidad citable mínima: así la cita queda fina y `cited_text` llega exacto.
7. **Generación:** cada chunk se envía como documento con citas nativas habilitadas ([ADR-0005](adr/0005-llm-por-api.md)); el prompt del sistema, constante congelada del adaptador, exige usar solo los documentos, citar cada afirmación y responder con la **misma frase fija** que devuelve `AnswerQuestion` cuando no entregó nada si el contexto no alcanza. La petición no lleva `temperature`, `top_p`, `top_k` ni `thinking` (Sonnet 5.5 los rechaza) y controla la profundidad con `output_config.effort`; nunca combina citas con `output_config.format`. El adaptador revisa `stop_reason` **antes** de leer el contenido — un rechazo o un `max_tokens` son errores propios, nunca una respuesta a medias — y traduce `document_index` a `chunk_id` sin filtrar ni reparar citas.
8. **Validación de citas:** las citas se validan contra los chunks entregados. El dominio (`Answer.build`) **rechaza** la respuesta con `InvalidCitationError` cuando una cita nombra un chunk que no se entregó: no descarta en silencio, porque una cita sin respaldo invalida la respuesta ([ADR-0005](adr/0005-llm-por-api.md)). `AnswerQuestion` deja propagar ese rechazo: cualquier cita a un chunk no entregado invalida la respuesta completa; una respuesta sin citas se construye con `supported=False` ("sin respaldo"). Una cita de tipo desconocido o con `document_index` fuera de rango es un error del **adaptador** (`LanguageModelResponseError`), no una cita que se descarte: si la API devolviera una forma que el adaptador no sabe mapear, el problema es de traducción, no de respaldo.

Cada etapa es un componente con su propio puerto: se pueden medir y reemplazar por separado.

### 5.2 Flujo de `IngestSource`

1. **Fetch:** el `SourceFetcher` devuelve un `RawDocument` con el contenido, el locator, la fecha de captura (en el snapshot local, la del sidecar de metadatos, nunca el mtime), el tipo de fuente y, cuando la fuente la conoce, `source_url`, la dirección real donde el contenido se publicó.
2. **Parse:** el `DocumentParser` del tipo de fuente devuelve los chunks del dominio, en orden de documento. El parser de notas de parche toma el título del `h1` de `topBar`, o `og:title` y luego `<title>` en los hilos de Content Update que no tienen `h1`. Lee solo el primer post de staff: usa el layout de noticia (`tr.newsPost > td > div.content`) en los Content Update, y `tr.staff` en los demás. Desempaqueta los contenedores que envuelven un encabezado, descarta el banner inicial, omite la tabla de contenidos y el encabezado de reporte, y fusiona las secciones que resuelven al mismo slug. Cada sección sale con su línea de contexto al frente (`Patch 0.5.5 — Ritual Changes`); un hilo de hotfix sin encabezados la usa con `Notes` como título.
3. **Vigencia conocida:** un chunk cuyo `valid_from` no está en el `PatchCatalog` aborta la corrida con `UnknownPatchError`; no se descarta, porque un chunk fuera de la línea de tiempo haría que el corpus afirmara un parche que el sistema no reconoce (D1).
4. **Identidad única:** si un documento produce dos chunks con el mismo `chunk_id`, `DuplicateChunkIdError` aborta antes de escribir; guardar el último dejaría el corpus en silencio con una sola sección.
5. **Identidad por documento:** un `chunk_id` ya almacenado desde otra URL de origen aborta con `ChunkIdentityConflictError`; pisarlo movería la cita del primer hilo al segundo. Una recaptura de la misma URL sí es un update.
6. **Supersesión del snapshot:** se leen los chunks ya persistidos y se comparan con el documento por identidad de snapshot, `(source.type, entity.key)` — exactamente la parte de `chunk_id` que antecede a `@`. Los rangos abiertos de esa identidad que empiezan antes de la versión `V` del documento se cierran en ella con `dataclasses.replace` (`valid_until = V`, mismo `chunk_id`, porque `valid_until` no es parte del id); los chunks de esa identidad en la misma versión que el documento ya no trae se eliminan con `ChunkRepository.remove`; un chunk almacenado que llega más allá de `V`, por `valid_from` o por `valid_until`, prueba que ya hay un snapshot más nuevo y aborta con `OutOfOrderSnapshotError`; los chunks de otras identidades no se tocan. Un documento que describe una identidad en dos versiones aborta con `MixedSnapshotVersionError`. Toda la validación corre antes de la primera escritura, así que un documento rechazado deja el corpus intacto; después se escribe el upsert (nuevos, cambiados y rangos cerrados) y al final la eliminación. Un documento ya ingestado no reescribe nada, reporta sus chunks como `skipped`, y el reporte cuenta los rangos cerrados (`closed`) y los chunks eliminados (`removed`).

Las notas de parche son la primera fuente implementada; el modelo de vigencia que usan se registra en §10.1.

Las dos fuentes HTTP reutilizan los seis pasos con dos diferencias. El `PoliteHttpFetcher` aplica una
política cerrada que recibe como valor (`HttpSourcePolicy`: host, prefijo y patrón del path, tipo de fuente
y segmento de caché), así que la regla de cada host se declara una vez en el composition root en lugar de
ramificarse en el adaptador; el esquema queda fijo en https para todas. Con esa política valida el locator
antes de tocar la red, consulta `robots.txt` una vez por host, impone un intervalo mínimo por host, aplica
un timeout, no reintenta y cachea la página en `data/raw/<segmento>/` con un sidecar (`url`, `fetched_at`,
`status` y `sha256`); una segunda corrida lee la caché y no hace ningún pedido, y `--refresh` fuerza la
descarga. La política de poe2db admite solo `https://poe2db.tw/us/<slug>`, y la del foro, solo
`https://www.pathofexile.com/forum/view-thread/<id>`: cualquier otro host, esquema, puerto, query, fragmento
o forma de path se rechaza con un mensaje propio antes de tocar la red.

Desde la 1.0.0 el foro de Early Access dejó de alojar las notas: el hilo de cada release quedó como
redirección a `https://pathofexile2.com/community/post/<id>`, y ese cuerpo lo sirve una SPA con auth, sin
HTML estático ni JSON público. Para esas versiones la política del foro no aplica y la ingesta entra por la
rama de snapshot local, transcrito al layout `tr.newsPost` que el parser ya soporta; el sidecar lleva
`captured_at` y, además, la procedencia real (`url` oficial y `retrieved_via`) como campos propios.

La fuente poe2db conserva además una diferencia de contenido: el parser elige `active_gem` o
`support_gem` desde el type line de la página y produce `description`, `properties`, `implicit-modifiers`, `explicit-modifiers` y un bloque
por cada tramo de 10 filas de la tabla de niveles (`levels-01-10`, `levels-11-20`, …), con el texto exacto
de la página. Solo las formas limpias (`N% increased|reduced|more|less X`, `+N X`) se
mapean a `Modifier`; un rango como `(1—11)` conserva su texto porque tiene dos números. Cada bloque repite
el nombre de la gema, el rango de niveles y la cabecera de la tabla antes de sus filas, porque el embedder
y el reranker leen el texto de un chunk solo: una tabla de 40 filas mide 1 282 tokens para Spark y no entra
en la ventana de 512 que ambos modelos comparten, así que el índice denso solo veía su primer tercio. Con
bloques de 10 filas el peor caso observado mide 380 tokens y entra completo, sin truncamiento que reportar
(ADR-0004); si la primera columna de la tabla no es una serie de niveles estrictamente creciente, los
bloques se identifican por posición (`rows-01-10`) para no inventar números que la página no muestra.

Para las notas de parche el locator puede ser una ruta local o la URL del hilo oficial, y la elección es
del composition root: `LocatorFetcher` clasifica el locator (http(s), otro esquema, ruta) y delega en el
fetcher local o en el `PoliteHttpFetcher` del foro. Ni `IngestSource` ni el parser conocen el transporte, y
la rama local resuelve una ruta relativa contra `POE2_RAG_RAW_DIR` sin pedir `POE2_RAG_HTTP_CONTACT`. Una
URL cachea el hilo en `data/raw/patch_notes/` y toma `captured_at` de `fetched_at`, así que ingerir el mismo
hilo desde su URL y desde una captura local produce los mismos `chunk_id`: el id lleva tipo de fuente,
identidad, versión y sección, nunca la fecha de captura.

La cita de una captura local no la decide el documento: su sidecar puede traer `url`, la dirección real
donde las notas se publicaron, y el parser la usa cuando es una URL http(s) absoluta, porque desde la
1.0.0 el hilo del foro solo redirige a `pathofexile2.com/community/post/<id>` y lo que un lector
sigue es el post, no el redirect. Sin `url` el parser sigue derivando la cita del primer enlace
`/forum/post-reply/<id>` o `/forum/view-thread/<id>` del documento, y un locator absoluto sigue
ganándole a los dos. Un `url` presente que no sea http(s) absoluto aborta la ingesta con
`LocalSnapshotError` en vez de caer al enlace viejo, que volvería a citar el redirect que ese campo
existe para corregir. `captured_at` conserva su validación estricta: string ISO 8601, con zona
horaria obligatoria.

La vigencia de un snapshot sale de su fecha de captura: `PatchCatalog.current_at(fetched_at)` con
`fetched_at` normalizado a fecha UTC, y un `fetched_at` sin zona se rechaza en vez de adivinar el huso
horario. La página es el snapshot completo de su entidad, así que la supersesión del paso 6 aplica sin
cambios: ingerir una página nueva cierra el rango anterior en el parche nuevo y elimina las secciones que la
página ya no tiene en esa versión. Una captura cacheada conserva su `fetched_at`, así que reingerirla
después de subir el parche la sigue fechando en el parche bajo el que se capturó.

En poe2db el rango no queda abierto para siempre: el parser lo construye con `valid_from =
current_at(captured_on)` y `valid_until = next_release(valid_from)`. Una captura de `0.5.5e` deja de
ser válida en `1.0.0`, y solo una captura de la última versión declarada conserva `valid_until`
vacío. Una página es el snapshot completo de su entidad, no un delta, así que afirmarla vigente hasta
que otra captura la superseda servía gemas de `0.5.5e` en respuestas de `1.0.0`. `valid_until` no
forma parte del `chunk_id`, así que cerrar el rango no renumera nada.

### 5.3 Flujo de `ReindexCorpus`

1. **Lectura única:** el caso de uso lee el corpus procesado una vez y lo congela en una tupla de chunks.
   Cada escritor recibe ese mismo snapshot, así dos índices de una misma corrida describen el mismo corpus.
2. **Corpus vacío:** un corpus sin chunks aborta con `EmptyCorpusError` **antes** de llamar al embedder o a
   ningún escritor. Un índice construido desde nada respondería "no hay información" a toda consulta (D1), y
   reemplazar un índice bueno por uno vacío convertiría un reindexado roto en una regresión silenciosa.
3. **Embedding primero:** el `DocumentEmbedder` vectoriza todos los textos del snapshot en una sola llamada
   (los lotes los decide el adaptador) y el caso de uso verifica que haya exactamente un vector por chunk. Un
   modelo que no puede cargar deja los dos índices persistidos intactos, en vez de dejar un índice léxico
   reconstruido al lado de uno denso viejo. Las posiciones de los textos que superan el límite de secuencia se
   traducen a `chunk_id` para el informe.
4. **Reconstrucción:** los dos escritores (`LexicalIndexWriter` y `VectorIndexWriter`) reescriben su índice
   completo desde el snapshot: es un rebuild, no un upsert. Una escritura fallida deja el índice anterior
   intacto.
5. **Informe:** `ReindexReport(chunk_count, rebuilt_at, truncated_chunk_ids)`, con el tamaño del corpus leído,
   el momento UTC en que terminó la corrida y los chunks que el embedder tuvo que cortar. Un escritor que falla
   propaga su error y no se informa ningún índice.

El orden importa: leer antes de rechazar, rechazar antes de escribir y embeber antes de escribir significa que
una corrida fallida por corpus vacío o por modelo roto no reemplaza ninguno de los dos índices. Entre escritores
no hay atomicidad: un rebuild léxico exitoso seguido de uno vectorial fallido deja índices de versiones
distintas. Ese estado mixto se registra como riesgo en §10.

### 5.4 Flujo de búsqueda léxica

El adaptador BM25 Okapi (puro Python, `k1 = 1.5` y `b = 0.75` configurables) escribe **un** archivo JSON
con versión de esquema, versión del tokenizador, los parámetros `k1` y `b` con los que se construyó, el
`corpus_fingerprint` del corpus, las estadísticas (frecuencia de documentos por término, longitud media) y
los chunks completos que la consulta devuelve dentro de `RetrievedChunk`.

- **Tokenización única para indexar y consultar:** minúsculas; separación por espacios y puntuación; números,
  decimales y valores con signo o porcentaje enteros (`+10%`, `1.5`, `-20%`); términos compuestos de juego
  enteros **y** sus partes (`area-of-effect` → `area-of-effect`, `area`, `of`, `effect`). Sin stemming ni lista
  de stopwords en v1: `more`, `less` e `increased` son mecánicas distintas (D2).
- **Filtro antes de rankear y de limitar:** se descartan los chunks no vigentes y recién después se puntúa y
  se corta en `limit`, para que un éxito obsoleto no consuma un lugar.
- **IDF sobre el corpus completo:** nunca sobre el subconjunto vigente; el mismo término puntúa igual en
  cualquier parche.
- **Orden total:** puntaje descendente y, en empate, `chunk_id` ascendente; los chunks con puntaje cero no se
  devuelven.
- **Escritura atómica:** archivo temporal en el mismo directorio más `os.replace`, así un rebuild fallido
  nunca deja un índice truncado. Los documentos se serializan ordenados por `chunk_id`, de modo que dos
  rebuilds del mismo corpus producen bytes idénticos.
- **Fallos explícitos:** archivo ausente, versión de esquema desconocida, versión de tokenizador distinta y
  archivo corrupto tienen errores propios; `limit <= 0` y una consulta en blanco también. Ninguno se
  convierte en un resultado vacío.
- **Reglas y parámetros persistidos:** el archivo registra la versión del tokenizador y los valores de `k1` y
  `b`, y todo lector puntúa con los valores registrados. Así un mismo archivo produce siempre el mismo
  ranking, y un índice escrito con otras reglas de tokenización se rechaza en vez de responder con términos
  que ya no coinciden con la consulta.
- **Identidad única:** un corpus con dos chunks del mismo `chunk_id` se rechaza antes de escribir (`DuplicateIndexEntryError`),
  y un archivo con la misma identidad repetida también (`IndexCorruptError`): la consulta siguiente los
  convertiría en `DuplicateChunkError`.
- **Archivo vigente:** el lector cachea el índice decodificado y revalida la identidad del archivo (mtime, tamaño, inodo)
  en cada búsqueda, así un reindexado hecho por otra instancia no lo deja respondiendo con el índice viejo.

### 5.5 Flujo de búsqueda densa

El adaptador `BgeEmbedder` implementa los dos puertos del embedder (ADR-0004):

- **Consulta con instrucción, documentos sin ella.** `embed(text)` antepone la instrucción de recuperación del
  modelo; `embed_documents(texts)` no. Cargar el modelo perezosamente mantiene barato el armado del pipeline y
  deja el conjunto de tests por defecto sin red.
- **Vectores normalizados L2** pedidos al modelo, con la colección en espacio coseno; el puntaje denso es
  `1 - distancia`.
- **Sin truncado silencioso.** `overflowing_indices(texts)` cuenta tokens con el truncado apagado y reporta las
  posiciones que superan los 512 tokens del modelo; `ReindexCorpus` las convierte en `truncated_chunk_ids`.
- **Identidad fija.** Expone `model_id` y `dimension`; al cargar, verifica que el modelo produzca esa dimensión.

El adaptador `ChromaVectorIndex` escribe y lee una colección de Chroma embebido (`chromadb.PersistentClient`):

- **Metadatos de la colección:** `index_schema_version`, `embedding_model`, `dimension` y `chunk_count`. Cada
  registro guarda el chunk serializado y los dos enteros de vigencia de ADR-0003 (`valid_from_code`,
  `valid_until_code`), más su `chunk_id` como id.
- **Filtro dentro de la consulta:** `where = {$and: [{valid_from_code: {$lte: v}}, {valid_until_code: {$gt: v}}]}`
  se aplica dentro de la consulta de Chroma, así ningún registro obsoleto entra al ranking (D1).
- **Swap atómico con puntero:** Chroma no renombra una colección de forma atómica, así que `rebuild` arma una
  colección nueva `«nombre»__«uuid»`, la llena por lotes y recién entonces escribe el puntero
  `data/index/chroma/<nombre>.current.json` con `mkstemp` + `os.replace`, y hace `fsync` del directorio antes
  de borrar la colección anterior: un rename que no sobreviva a un corte no puede dejar el puntero nombrando
  una colección ya borrada. El lector solo confía en el puntero y lo lee antes de abrir nada, así que una
  consulta sobre un índice inexistente no crea el directorio. Chroma no transacciona entre procesos: es un
  store local de un solo proceso (ADR-0003).
- **Sin fugas de disco:** `delete_collection` de Chroma 1.5.9 borra las filas del catálogo pero deja el
  directorio del segmento HNSW. Después de cada swap se leen los segmentos vivos del catálogo y se borran los
  directorios de segmento que ninguna colección referencia; si esa lectura falla, no se borra nada.
- **Identidad del modelo:** `search` compara `embedding_model` y `dimension` de la colección con el embedder
  configurado y falla con `EmbeddingModelMismatchError` si no coinciden; un vector de otro largo o no finito
  falla con `InvalidVectorError`. El vector se normaliza con `float()`: un `ndarray` de numpy también entra.
- **Orden total:** se piden todas las filas vigentes (`n_results = count()`), se ordenan por puntaje
  descendente y `chunk_id` ascendente, y recién después se corta en `limit`. Pedir `limit` a Chroma dejaría
  que el store decidiera el desempate entre distancias iguales, y el puerto promete un orden total. El costo
  es el mismo perfil que BM25: una consulta recorre el corpus vigente.
- **Fallos explícitos:** colección ausente, puntero ausente o ilegible, esquema desconocido, registro corrupto,
  store ilegible y rebuild fallido tienen errores propios; ninguno se convierte en un resultado vacío.
- **Fallos explícitos:** colección ausente, puntero ausente o ilegible, esquema desconocido, registro corrupto y
  rebuild fallido tienen errores propios; ninguno se convierte en un resultado vacío.

---

### 5.6 Flujo de `RetrieveContext` y `RunEvaluation`

La recuperación es su propio caso de uso (`RetrieveContext`): resuelve la versión objetivo, embebe la
consulta, busca en los dos índices, fusiona, rerordena y valida cada etapa. `AnswerQuestion` delega en
él y después genera, así que el comportamiento del camino de lectura no cambia y la mitad determinista
se puede medir sola (ADR-0005). `RunEvaluation` depende **solo** de `RetrieveContext`, nunca de
`LanguageModel`: por eso `eval` no construye el cliente de Anthropic ni necesita `ANTHROPIC_API_KEY`.

1. **Dataset fijo.** JSONL con una línea por caso y un `schema_version` por línea; el formato y su
   semántica están documentados en [`eval/README.md`](../eval/README.md). Campos: `id` (slug único),
   `question`, `patch` opcional (sin él rige la política de parche por defecto), `expected_chunk_ids`
   (una lista vacía significa "el corpus no responde a esto"), `expected_answer` (texto libre que
   todavía no se usa y queda para la etapa de generación) y `tags`. Una línea inválida aborta la
   corrida con su número de línea: un error silencioso sería un caso que miente sobre lo que mide.
   El dataset no se escribe en esta capacidad; el ejemplo contra las fixtures commiteadas
   (`eval/dataset.example.jsonl`) es el que usan los tests de integración.
2. **Contra el corpus actual.** Antes de recuperar nada, cada `expected_chunk_id` se busca en el
   corpus (`ChunkRepository.all`). Un id desconocido aborta con `DatasetDriftError` y la lista
   completa: un dataset que ya no describe el corpus no produce números comparables con una corrida
   anterior, así que no se evalúa nada. Esto también ata el dataset al parche del corpus, porque
   `chunk_id` incluye la versión desde la que el chunk es vigente.
3. **Una recuperación por caso, sin modelo.** Cada caso se evalúa con `RetrieveContext.execute`,
   exactamente igual que una pregunta real; la corrida es determinista y no cuesta tokens.
4. **Métricas sobre los casos respondibles** (`expected_chunk_ids` no vacío):
   - **Hit@K**, para cada K pedido (por defecto 1, 3 y 5): proporción de casos cuyo primer chunk
     esperado aparece en la posición K o mejor;
   - **MRR**: promedio de `1/rank` del primer chunk esperado encontrado, con 0 para un caso sin
     acierto;
   - **tasa de recuperación obsoleta**: proporción de casos donde algún chunk entregado no es vigente
     en el parche objetivo del caso. Debe ser 0 porque el filtro corre antes de la fusión; la métrica
     existe como guarda de D1 y, si deja de ser 0, el contrato de un índice está roto. Su denominador
     son **todos** los casos evaluados (`evaluated_cases`), no solo los respondibles: entregar un
     chunk obsoleto es una falla de D1 aunque el caso no esperara respuesta, y un guardia que mira
     solo la mitad de las entregas no guarda nada.
   Hit@K y MRR se calculan sobre los casos respondibles (`answerable_cases`); el reporte publica los
   dos denominadores junto al total del dataset, así un cero siempre se lee contra lo que lo produjo y
   ninguna clave llamada `cases` significa dos universos distintos.
   Un K mayor que `final_top_k` se rechaza antes de recuperar: la entrega no puede pasar de ese tope,
   así que Hit@K de un K mayor repetiría la última columna aparentando medir una ventana más ancha.
   Un caso sin `expected_chunk_ids` se cuenta y se lista aparte, nunca como acierto ni como fallo,
   porque no tiene respuesta correcta que encontrar. El reporte trae además el desglose por tag: un
   caso con dos tags cuenta en las dos tablas y el agregado sigue siendo el total.
5. **Reporte.** Un JSON por corrida en `data/eval/runs/` (ignorado por git, igual que el
   `eval/dataset.jsonl` real) con la marca de tiempo,
   el commit de git cuando existe (lo inyecta el composition root, nunca lo calcula el dominio), la
   ruta y el digest del dataset, la foto de configuración (ids de los modelos y presupuestos de
   recuperación), las métricas agregadas, las de cada tag y un registro por caso con el rango del
   primer acierto y los ids entregados. El reporte guarda **ids, nunca texto de chunks**: se puede
   compartir sin redistribuir el corpus. La escritura es atómica (temporal + `os.replace`), así que
   una corrida interrumpida no deja un reporte truncado, y el comando imprime una tabla compacta.

## 6. Puertos

| Puerto | Responsabilidad | Adaptadores candidatos |
|---|---|---|
| `SourceFetcher` | Obtener contenido crudo de una fuente | poe2db, notas de parche (hilo por URL o snapshot local), poe2wiki.net, archivo local |
| `DocumentParser` | Contenido crudo → chunks del dominio (uno por tipo de fuente) | parser de gemas, parser de notas de parche |
| `ChunkRepository` | Persistir y leer el corpus procesado | JSON en `data/processed/` |
| `LexicalIndexWriter` | Reconstruir el índice léxico desde el corpus | el mismo adaptador BM25 que `LexicalIndex` |
| `PatchCatalog` | Parches conocidos y parche actual | archivo de configuración versionado |
| `Embedder` | Texto → vector (lado de la consulta) | `bge-base-en-v1.5` local ([ADR-0004](adr/0004-embeddings-locales.md)) |
| `DocumentEmbedder` | Textos del corpus → vectores (lado de la escritura) | el mismo adaptador `bge` que `Embedder` |
| `LexicalIndex` | Búsqueda léxica con filtro de vigencia | BM25 Okapi propio (puro Python) con índice JSON; Tantivy a futuro |
| `VectorIndex` | Búsqueda densa con filtro por metadatos | Chroma embebido ([ADR-0003](adr/0003-vector-store-chroma.md)); Qdrant a futuro |
| `VectorIndexWriter` | Reconstruir el índice denso desde el corpus y sus vectores | el mismo adaptador Chroma que `VectorIndex` |
| `Reranker` | Reordenar candidatos | `bge-reranker-base` |
| `LanguageModel` | Generar la respuesta | Claude Sonnet 5.5 por API ([ADR-0005](adr/0005-llm-por-api.md)); Nemotron 3.5 Lightning como candidato |

Los puertos son interfaces pequeñas (un método principal cada uno). En el código son `typing.Protocol`: los de consulta viven en `answering/application/ports.py` y los de ingesta en `ingestion/application/ports.py`, con sus *fakes* en `tests/` (§8). `LexicalIndex` y `VectorIndex` son puertos distintos porque sus capacidades de filtrado y sus parámetros difieren; unificarlos forzaría una interfaz inflada. Cada índice suma además un puerto de escritura que implementa el mismo adaptador: `LexicalIndexWriter.rebuild` y `VectorIndexWriter.rebuild(chunks, vectors)`. La consulta nunca adquiere la capacidad de reescribir un índice y solo `bootstrap.py` une las dos mitades. El embedder tiene la misma división: `Embedder.embed` responde a una consulta y `DocumentEmbedder` vectoriza el corpus, porque la instrucción de recuperación se aplica de un lado y no del otro (ADR-0004).

---

## 7. Estructura de carpetas propuesta

Organizada por capacidad (*screaming architecture*) y, dentro de cada una, por capa:

```text
src/poe2_rag/
├── config.py                # AppConfig: rutas, modelos y presupuesto del LLM, resueltos del entorno
├── shared/                  # núcleo compartido por ingesta y consulta
│   ├── domain/              # PatchVersion, Validity, PatchCatalog, EntityRef, Chunk, SourceRef, Modifier
│   └── adapters/outbound/   # adaptadores de puertos que usan ambas capacidades (config/patches.toml)
├── ingestion/
│   ├── domain/              # reglas de chunking y normalización
│   ├── application/         # IngestSource, ReindexCorpus, puertos de ingesta
│   └── adapters/
│       ├── inbound/cli/     # comando `ingest`
│       └── outbound/        # fetchers, parsers, repositorio JSON
├── answering/
│   ├── domain/              # Query, RetrievedChunk, Answer, Citation, RRF
│   ├── application/         # AnswerQuestion, puertos de consulta
│   └── adapters/
│       ├── inbound/cli/     # comando `ask`
│       └── outbound/        # lexical/ (tokenizador + BM25), dense/ (embedder bge + Chroma),
│                            # rerank/ (cross-encoder), llm/ (Claude con citas nativas)
├── evaluation/
│   ├── domain/              # EvalCase y las métricas como funciones puras
│   ├── application/         # RunEvaluation y sus puertos (dataset, corpus, reporte, reloj)
│   └── adapters/
│       ├── inbound/cli/     # comando `eval`
│       └── outbound/        # lector JSONL, reporte JSON atómico, reloj y commit de git
└── bootstrap.py             # composition root: arma adaptadores según configuración
tests/
├── unit/                    # dominio y casos de uso con fakes
├── contract/                # cada adaptador cumple el contrato de su puerto
└── integration/             # modelos reales y pipeline completo; opt-in con `-m integration`
eval/                        # dataset de evaluación y su formato (dataset.jsonl no se commitea)
```

**Regla de dependencias:** `domain` no importa nada externo; `application` solo importa `domain`; `adapters` implementan puertos; solo `bootstrap.py` conoce todas las piezas. `config.py` es un value object de arranque: no conoce adaptadores ni lee credenciales. La CLI es un adaptador de entrada más y recibe el contenedor ya armado, así que un test de los comandos usa *fakes* y no un sistema completo. Las bibliotecas externas de la recuperación y la generación —`chromadb` y `sentence-transformers` en `dense/` y `rerank/`, `anthropic` en `llm/`— solo pueden importarse desde `answering/adapters/outbound/`: ni el dominio ni los casos de uso las ven, y el suite por defecto las evita salvo por el adaptador de Chroma y el transporte falso del SDK de Claude. Las tres carpetas de adaptador están separadas porque el reranker y el LLM no comparten nada con el índice denso: cargar el cross-encoder no debe arrastrar el cliente vectorial ni al revés. Un puerto que consumen las dos capacidades tiene su adaptador en `shared/adapters/outbound/` (hoy, `PatchCatalog`, que lee `config/patches.toml`); el de un puerto de una sola capacidad vive en el `adapters/` de esa capacidad. `LexicalIndexWriter` y `VectorIndexWriter` son la excepción deliberada: los consume solo la ingesta, pero su único adaptador vive en `answering/adapters/outbound/` porque implementa también el puerto de lectura y ambos comparten el almacenamiento; partirlo en dos adaptadores rompería la garantía de que la escritura y la lectura describen el mismo índice. Bajo `data/` conviven el corpus crudo (`data/raw/`), el procesado (`data/processed/`) y los índices derivados (`data/index/`, con `bm25.json` y el directorio `chroma/`); los tres están fuera de control de versiones porque derivan del contenido scrapeado ([ADR-0002](adr/0002-fuentes-de-datos-mvp.md)). El adaptador BM25 no importa el repositorio JSON de chunks aunque comparta su formato de chunk: la capacidad de consulta no depende de un adaptador de ingesta; el adaptador de Chroma copia el mismo codificador de chunk por la misma razón.

`evaluation` es la única capacidad que mira a otra: `RunEvaluation` recibe `RetrieveContext` como puerto
de aplicación y **nunca importa un adaptador de `answering`**, así que la evaluación no puede arrastrar
`torch`, `chromadb` ni el SDK por accidente. Su dominio es aritmética pura y sus adaptadores solo leen un
archivo, escriben un reporte y leen el reloj.

RRF vive en el dominio de `answering` porque es una función pura sobre rankings, no depende de ninguna librería.

---

## 8. Estrategia de pruebas

| Nivel | Qué prueba | Cómo |
|---|---|---|
| Unitario | `PatchVersion`, `Validity`, RRF, validación de citas, casos de uso | Fakes en memoria para cada puerto; registran sus llamadas para verificar orden y argumentos |
| Contrato | Cada adaptador cumple su puerto (ej.: el vector store respeta el filtro de vigencia) | Misma suite ejecutada contra cada implementación |
| Evaluación | Recuperación determinista; la generación se evalúa aparte (ADR-0005) | Dataset fijo; métricas **Hit@K, MRR y tasa de recuperación obsoleta**, reporte JSON por corrida en `data/eval/runs/` |

La métrica de recuperación obsoleta es la que protege D1 en la mitad determinista: un caso cuyo parche
objetivo es `0.2.0` que recibe un chunk válido solo en `0.1.1` cuenta como fallo. El mismo guardia del
lado de la generación — una respuesta que afirma un valor de un parche anterior — necesita el dataset de
respuestas y el promedio sobre varias corridas, y queda para la etapa de generación (ADR-0005).

Hoy hay suites de contrato para `PatchCatalog`, `ChunkRepository`, `LexicalIndex` y `VectorIndex`. La de
`LexicalIndex` declara los bordes de vigencia como datos reutilizables (`VALIDITY_CASES`: `v == valid_from`
incluido, `v == valid_until` excluido, vigencia abierta, `v < valid_from` excluido), y la de `VectorIndex`
aplica esos mismos bordes a su propio `search` en vez de reescribirlos. La implementación en memoria del mismo
archivo es la especificación ejecutable del puerto: un test que pasa en una y falla en la otra señala al
adaptador.

El suite por defecto es **offline y rápido**: los adaptadores densos se prueban con un embedder determinista
(*hashed bag-of-words*, dimensión fija, normalizado) en `tmp_path`, y el embedder real solo corre en un suite
marcado `integration` que el `addopts` excluye (`uv run pytest -q -m integration` para correrlo a propósito).
Así la descarga del modelo y su costo de CPU no entran en cada corrida, pero la prueba de que el modelo real
produce vectores de 768 dimensiones y rankea un chunk relevante arriba de uno ajeno queda escrita y se puede
ejecutar cuando se quiera.

El composition root y la CLI se prueban **sin modelos ni red**: `Container` se arma con las fábricas del
cargador de modelos reemplazadas por una que falla, así un caso que pasa demuestra que construir el contenedor
no carga `torch`; el cliente del SDK se inyecta como fábrica, y la única llamada a `anthropic.Anthropic()` es
la que ocurre cuando `ask` la necesita. Los comandos se prueban contra un contenedor falso que devuelve
`IngestReport`, `ReindexReport` y `AnswerResult` reales, así que lo único simulado son los puertos. La prueba de
que `ingest` y `ask` ven **los mismos artefactos** es de integración: el caso ingiere en directorios de
`tmp_path` y responde desde un contenedor recién construido, con los índices leídos del disco y solo la
generación simulada.

El adaptador de Claude se prueba **contra el SDK real con el transporte HTTP falso**
(`anthropic.Anthropic(..., http_client=httpx2.Client(transport=httpx2.MockTransport(...)))`, con
`max_retries=0`): así se afirma el cuerpo exacto que el SDK serializa —documentos, `fallbacks`, encabezado
beta, ausencia de `temperature` y de `output_config.format`— y no los kwargs que el adaptador creyó pasar.
Un cliente falso que reciba `**kwargs` probaría menos: no verificaría que el SDK acepta esos nombres. Hay
dos marcas más allá del suite por defecto: `integration` para los modelos reales (embedder y cross-encoder)
y `live` para una llamada real a la API de Claude, que cuesta dinero, necesita `ANTHROPIC_API_KEY` y solo
corre con `uv run pytest -q -m live`.

---

## 9. Decisiones abiertas

Cada una se registra como ADR en `docs/adr/` al resolverse.

| # | Decisión | Opciones | Impacto |
|---|---|---|---|
| A1 | Fuentes de datos v1 y permiso de uso | **Resuelta en parte** — [ADR-0002](adr/0002-fuentes-de-datos-mvp.md): poe2db, notas de parche y poe2wiki.net indexadas; foro solo para el dataset de evaluación. Datos minados todavía como candidata | Define los parsers y si se puede scrapear o hay que usar exportaciones |
| A2 | Idioma | **Resuelta** — [ADR-0001](adr/0001-idioma-mvp-ingles.md): MVP todo en inglés | Embedder monolingüe; BM25 sin mapeo de términos |
| A3 | Vector store | **Resuelta** — [ADR-0003](adr/0003-vector-store-chroma.md): Chroma embebido | Capacidad de pre-filtrado por rango de versión |
| A4 | Embeddings | **Resuelta** — [ADR-0004](adr/0004-embeddings-locales.md): local, `bge-base-en-v1.5` | Costo, privacidad, reproducibilidad de la evaluación |
| A5 | LLM | **Resuelta** — [ADR-0007](adr/0007-generacion-via-opencode.md): OpenCode CLI como proveedor por defecto, Claude por API como alternativa; modifica [ADR-0005](adr/0005-llm-por-api.md) | Costo, calidad de citas, latencia del subproceso, soporte de salida estructurada |
| A6 | Interfaz de entrada | **Resuelta** — [ADR-0006](adr/0006-cli-como-interfaz.md): solo CLI | Define el adaptador de entrada |
| A7 | Representación de vigencia en el vector store | **Resuelta** — [ADR-0003](adr/0003-vector-store-chroma.md): versión como entero ordenable y centinela para vigencia abierta | Depende de A3: no todos los stores filtran rangos de versión |

---

## 10. Riesgos

| Riesgo | Mitigación |
|---|---|
| Las fuentes cambian de formato y rompen los parsers | Guardar snapshots completos en `data/raw/` (gitignored, [ADR-0002](adr/0002-fuentes-de-datos-mvp.md)); los tests de parser corren sobre fixtures mínimas escritas a mano y versionadas en `tests/fixtures/`. |
| Las notas de parche describen cambios, no estados completos | En el MVP cada hilo se indexa como su propia entidad `patch_notes`, con una sección por encabezado dividida en bloques numerados si supera el presupuesto de tokens, y vigencia abierta desde su parche (§10.1). Aplicarlas como transiciones que cierran el `valid_until` de chunks de gemas requiere poe2db primero y queda fuera de este corte. |
| El título del hilo puede traer una versión con sufijo (`0.5.5e`) que `PatchVersion` no representa | El parser falla con `PatchVersionUnparseableError` en vez de mapearla a otro parche; si el MVP necesita esos parches, se amplía `PatchVersion` con una decisión explícita. |
| Encabezados repetidos, o dos encabezados que slugifican igual, producen un `chunk_id` repetido | El parser fusiona las secciones con el mismo slug en orden de documento, incluido el `overview` sintético; `IngestSource` conserva el rechazo con `DuplicateChunkIdError` como red de seguridad. |
| Dos hilos del mismo parche reclaman el mismo `chunk_id` (el id no incluye la URL) | `IngestSource` rechaza con `ChunkIdentityConflictError` un id ya almacenado desde otra URL; una recaptura de la misma URL es un update. |
| Una sección borrada del hilo desaparece en la recaptura | `IngestSource` elimina los chunks almacenados del mismo `valid_from` que el documento recapturado ya no tiene (`_removed_at_the_same_version` en `src/poe2_rag/ingestion/application/ingest_source.py`); `tests/unit/ingestion/application/test_ingest_patch_notes_coexistence.py` pinnea el comportamiento. |
| Las páginas de poe2db no declaran versión de parche | El snapshot se marca desde `catalog.current()`: la página muestra valores actuales y el catálogo es la única fuente de "parche actual". Una captura cacheada reingerida tras subir el parche queda marcada con el nuevo; `--refresh` después de cambiar el catálogo lo evita. |
| `PatchCatalog` no expone fechas de publicación, solo versiones | La vigencia no puede calcular "la última release en o antes de `fetched_at`"; se usa `catalog.current()` y la ampliación del puerto queda reportada, no parcheada. |
| Un snapshot nuevo de la misma gema deja dos vigencias abiertas | `IngestSource` hace upsert por `chunk_id` y no cierra la versión anterior; el límite es explícito y se resolverá con un puerto con alcance de documento. |
| Un snapshot local no conserva ni la URL del hilo ni su fecha de captura | El parser recupera la URL de los enlaces `/forum/post-reply/<id>`; `LocalFileFetcher` exige un sidecar `<snapshot>.meta.json` con `captured_at` ISO 8601 con zona horaria y falla si falta o es inválido, en vez de usar el mtime. |
| Un índice léxico queda desactualizado respecto del corpus | El índice persiste el `corpus_fingerprint` del corpus desde el que se construyó, y también la versión del tokenizador y los parámetros de puntuación, así que un archivo escrito con otras reglas se rechaza en vez de responder. Comparar el fingerprint con el corpus y reindexar automáticamente es trabajo del próximo corte. |
| Un reindexado con dos escritores deja índices de versiones distintas | `rebuild` garantiza atomicidad por almacenamiento, no entre los dos escritores: un rebuild léxico exitoso seguido de uno vectorial fallido deja índices de corpus distintos. `ReindexCorpus` mitiga el caso barato (lee y embebe antes de escribir, así un corpus vacío o un modelo roto no tocan ningún índice) y el estado mixto restante queda como deuda explícita hasta que los dos índices compartan un puntero de versión. |
| Los directorios de segmento de Chroma no se recolectan y el índice crece sin cota | `_reap_segment_directories` borra los directorios que ninguna colección viva referencia, leyendo los ids del catálogo del propio store; si el catálogo cambia de esquema, no borra nada y el costo queda como deuda visible en vez de borrar datos vivos. |
| Un reindexado sobre un corpus vacío reemplaza índices buenos por índices vacíos | `ReindexCorpus` aborta con `EmptyCorpusError` antes de llamar al embedder o a ningún escritor, y `rebuild` rechaza una secuencia vacía: el índice anterior sobrevive. |
| El modelo de embeddings cambia y los vectores del índice dejan de ser comparables | La colección guarda `embedding_model` y `dimension`, y `search` falla con `EmbeddingModelMismatchError` si el embedder configurado no coincide; cambiar de modelo implica reindexar, nunca comparar vectores de dos modelos (ADR-0004). |
| Un rebuild del índice denso deja la colección a medio llenar si el proceso muere | La colección nueva se llena entera antes de escribir el puntero con `os.replace` + `fsync` del directorio: hasta ese momento los lectores siguen viendo la colección anterior. Si el proceso muere, la colección sin promover sobrevive como huérfana y consume disco hasta que el siguiente rebuild exitoso la recolecta (`_reap_segment_directories`); no hay descarte automático en la muerte del proceso. El puntero no transacciona entre procesos (store local de un solo proceso, ADR-0003). |
| Un chunk más largo que la ventana del modelo queda a medio indexar en el índice denso | El embedder reporta las posiciones que superan los 512 tokens con el truncado apagado, `ReindexCorpus` las expone como `truncated_chunk_ids` y el índice léxico sigue leyendo el texto completo: el punto ciego es visible en vez de silencioso (ADR-0004). |
| La búsqueda léxica sin stemming no encuentra una palabra por su variante morfológica | Decisión deliberada (D2): `increased` y `more` son mecánicas distintas y `more` no es ruido. El recall semántico es trabajo del embedder y del reranker, no de la búsqueda léxica. |
| El LLM inventa valores numéricos | Validación de citas y regla de "sin respaldo" en el dominio |
| Sobreingeniería antes de tener datos reales | Implementar primero un corte vertical mínimo (una fuente, un índice, un LLM) y medir |

### 10.1 Modelo de vigencia de las notas de parche (MVP)

Una nota de parche **es su propia entidad**, no una transición aplicada a chunks de gemas:

- `EntityRef(kind="patch_notes", slug="<major>-<minor>-<patch>", name="Patch <version>")`;
- un `Chunk` por sección de primer nivel del hilo (`section` = slug del encabezado), o varios chunks numerados (`<slug>-NN`) si el texto supera el presupuesto de tokens; los hotfix sin encabezados forman una sección `notes`;
- `Validity(valid_from=<parche detectado>, valid_until=None)`: un cambio es un hecho desde ese parche en adelante.

El presupuesto por defecto es de 400 tokens estimados, porque `bge-base-en-v1.5` y `bge-reranker-base` leen 512 tokens como máximo; el valor se mide contra el tokenizador real en `tests/integration/test_patch_notes_chunk_budget_integration.py`, y el peor bloque real mide 326 tokens. Una sección que cabe conserva su `section` sin sufijo, así que su `chunk_id` se mantiene entre capturas. Una sección que no cabe se corta en líneas completas en bloques consecutivos cuyo `section` es `<slug>-NN` (relleno a al menos dos dígitos, por ejemplo `endgame-changes-01`); una línea sola que supere el presupuesto se corta además en un límite seguro —fin de oración primero, después espacio entre palabras, evitando las cláusulas con números mientras haya otro límite; si no lo hay gana la ventana, para no truncar— y sus pedazos conservan el espacio final, así que los cuerpos concatenados reproducen la línea exacta; cada bloque repite la línea de contexto `Patch <versión> — <Encabezado> (part N/M)`, porque el embedder y el reranker leen el texto de un bloque solo.

El slug de la entidad lleva la versión, así que dos notas de parches consecutivos son identidades distintas
y la supersesión de §5.2 nunca cierra una nota con la siguiente.

Aplicar las notas como transiciones que cierran el `valid_until` de chunks de gemas exige primero los datos
completos de cada gema en poe2db; la fuente poe2db ya está implementada (§5.2), pero el modelado de
transiciones sigue fuera de este corte. Con este
modelo el filtro de vigencia de §5.1 sigue funcionando: una nota es válida desde su parche y el catálogo
decide cuál es el actual.

# Fuentes OpenCode — investigación independiente (24/11/2026)

> Informe de apoyo para `docs/COTIZADOR_ESTADO_ACTUAL.md`. **No sustituye** la curación
> ni la verificación humana. Todo lo descargado queda en `opencode-staging` a la espera
> de importación controlada con `importar_local.py` y revisión en el panel.

## 1. Resumen de resultados

| Lote | Fuente | Licencia | Fotos OK | Clases |
|---|---|---|---:|---|
| `lotes/2026-11-24-mendeley-cc5h2j9w68` | Mendeley Data `cc5h2j9w68` | CC BY 4.0 | **1.364** | 6 |
| `lotes/2026-11-24-commons` | Wikimedia Commons (categorías) | CC0 / CC-BY / CC-BY-SA (2.0–4.0) | **1.855** | 28 |
| **Total staging** | | | **3.219** | **30/30** |

Manifiestos por lote: `para_revision.csv` (columnas `archivo,modelo,generacion,angulo,grupo,autor,fuente,licencia,licencia_url`) + `metadatos_completos.jsonl`.

### Conteo por clase (staging OpenCode) — 30/30 cubiertas

| Clase | Total | Commons | Mendeley | | Clase | Total | Commons | Mendeley |
|---|---:|---:|---:|---|---|---:|---:|---:|
| Toyota Corolla | 746 | 80 | 666 | | Toyota Noah | 80 | 80 | 0 |
| Suzuki Alto | 341 | 80 | 261 | | Toyota RAV4 | 80 | 80 | 0 |
| Toyota Vitz | 160 | 1 | 159 | | Toyota Starlet | 80 | 80 | 0 |
| Suzuki Swift | 145 | 0 | 145 | | Toyota Tercel | 80 | 80 | 0 |
| Toyota Hiace | 117 | 0 | 117 | | Toyota Voxy | 80 | 80 | 0 |
| Suzuki Carry | 96 | 80 | 16 | | Toyota Wish | 80 | 80 | 0 |
| Mazda Familia | 80 | 80 | 0 | | Toyota Yaris | 80 | 80 | 0 |
| Mitsubishi Delica | 80 | 80 | 0 | | Hyundai Accent | 80 | 80 | 0 |
| Nissan Bluebird | 80 | 80 | 0 | | Nissan March | 80 | 80 | 0 |
| Nissan Caravan | 80 | 80 | 0 | | Nissan Sentra | 80 | 80 | 0 |
| Nissan Sunny | 80 | 80 | 0 | | Nissan Tiida | 80 | 80 | 0 |
| Nissan AD | 77 | 77 | 0 | | Toyota Probox | 66 | 66 | 0 |
| Suzuki APV | 53 | 53 | 0 | | Toyota Caldina | 48 | 48 | 0 |
| Nissan Wingroad | 29 | 29 | 0 | | Toyota Ipsum | 28 | 28 | 0 |
| Hyundai H100 | 17 | 17 | 0 | | Toyota Succeed | 16 | 16 | 0 |

**Cero en Commons pero cubiertas por Mendeley:** Toyota Hiace, Suzuki Swift.  
**Bajas aún:** Succeed 16, H100 17, Ipsum 28, Wingroad 29, Caldina 48, APV 53, Probox 66, AD 77 — prioridad de segunda ronda (subcategorías y images.cv).

## 2. Fuentes investigadas

### 2.1 Mendeley Data `cc5h2j9w68` — USADA
- Dataset público, API sin token: `https://data.mendeley.com/public-api/datasets/cc5h2j9w68`
- 3.858 JPEG, **CC BY 4.0** (`data_licence`), SHA-256 por archivo, carpetas por modelo (99 carpetas).
- Cobertura SIGE: Corolla, Hiace, Vitz, Alto, Swift, Carry. El resto de carpetas (Honda, Daihatsu, FAW…) no corresponden a las 30 clases.
- 10 archivos con SHA publicado ≠ contenido (rechazados); 2 ya estaban en el consolidado.
- Scripts: `scripts/opencode/mendeley_map.py`, `descargar_mendeley.py`. Checkpoint: `checkpoint-mendeley.json`.

### 2.2 Wikimedia Commons — USADA (categorías, no búsqueda)
- La búsqueda `list=search`/`srsearch` devolvió 0 o 429 durante la ventana; **`list=allpages` (ns=14)** y **`list=categorymembers`** sí funcionan.
- Se mapearon subcategorías por generación/chasis para las 30 clases (`commons-categorias.json`).
- Descarga con `prop=imageinfo` + `extmetadata` (licencia individual, artista, URL de descripción).
- Filtro de licencia = vocabulario exacto `LICENSES` de `dataset.py`: `CC0-1.0`, `CC-BY-{4,3,2}.0`, `CC-BY-SA-{4,3,2}.0`. **Dominio público puro se rechaza** (no está en LICENSES).
- Rate limit: `SLEEP_BASE=3.5s` + backoff exponencial en 429 (compartido con Codex — se respeta).
- Exclusiones implícitas: interiores, rines, logos, brochures (por el `EXCLUDE` de Commons de Codex no se reutiliza aquí; el filtro por categoría hoja reduce ruido, pero **la revisión humana sigue siendo obligatoria**).
- Script: `scripts/opencode/descargar_commons.py`. Checkpoint: `checkpoint-commons.json`.

### 2.3 images.cv — NO USADA (pendiente de `data_key`)
- Catálogo CC BY 4.0 con clases concretas: `wingroad_car` (18), `voxy_car` (13), `ad_wagon_car` (23), `caldina_car` (3), `tiida`, `delica`, `vitz`, `tercel`, `rav4`, `esquire`, etc.
- Descarga web `images.cv/download/<slug>/<n>` devuelve HTML (página Next.js), no ZIP.
- API pública: `POST https://api.images.cv/create_hosted_dataset_download` con `{data_key, options}` → **`Dataset not found`** sin el `data_key` correcto (pendiente de extraer del HTML de descarga o usar librería `imagescv` con API key gratuita).
- FAQ: descarga web sin signup; API key solo para librería Python (25 datasets/día).

### 2.4 Openverse / Flickr — EVITADA EN MASA
- API anónima funciona, pero **cuota diaria compartida con Codex** (200/día, 20/min). No se usó para no interferir.
- Parámetro `license=by,by-sa,cc0,pdm` produce HTTP 500.

### 2.5 Geograph — BLOQUEADA
- HTTP 403 desde esta IP/UA (también en syndicator).

### 2.6 Internet Archive — POCO VIABLE
- Búsquedas con `fl[]` devuelven campos vacíos; conteos mínimos (Probox 4, Delica 1, resto 0).

### 2.7 VMMRdb — NO USAR como originales
- Licencia de fotos no aclarada (MIT = software; fotos crawleadas de craigslist). Documentar conflicto, no descargar como originales.

### 2.8 HF datasets / Kaggle / Roboflow / CarMind / AI-Hub / Mendeley VMID
- Ya explorados por Codex o sin aciertos para las 30 clases (ver `COTIZADOR_PLAN_INTENSIVO.md`).
- Mendeley VMID `8ssr6kptbx`: solo logos de 11 marcas.

## 3. Maleteros / dimensiones de carga — fuentes oficiales localizadas

Referencia comercial del proyecto: **2017** (con excepciones verificadas). Los datos siguientes son **del fabricante**; la compatibilidad definitiva con VC Gas requiere validación profesional.

| Modelo | Fuente oficial encontrada | Dato de carga documentado |
|---|---|---|
| Toyota Probox (1ª gen, 2002–2014) | [Toyota 75 Years — Probox](https://www.toyota-global.com/company/history_of_toyota/75years/vehicle_lineage/car/id60012554A/index.html) + [spec PDF 2025-11](https://toyota.jp/pages/contents/probox/001_b_003/4.0/pdf/spec/probox_spec_202511.pdf) + [equipamiento](https://toyota.jp/probox/grade/equipment) | Interior carga **1.810/1.040 × 1.420/1.415 × 935 mm**; payload **400/250 kg** (gaso) / **350/200 kg** (hib); largo caja 75 Years 1.310 mm (1ª gen). |
| Toyota Succeed (1ª gen) | [Toyota 75 Years — Succeed](https://www.toyota-global.com/company/history_of_toyota/75years/vehicle_lineage/car/id60012554A/index.html) + [spec PDF 2019-10](https://toyota.jp/pages/contents/succeed/001_b_003/pdf/spec/succeed_spec_201910.pdf) | Interior carga **1.810/1.040 × 1.420/1.415 × 935 mm**; payload **400/250 kg** (gaso) / **350/200 kg** (hib); 75 Years: largo caja 1.830 mm, 450 kg (van 2 pax). |
| Toyota Noah / Voxy (1ª gen R60/R70, 2001–2007) | [Toyota 75 Years — Noah](https://www.toyota-global.com/company/history_of_toyota/75years/vehicle_lineage/car/id60011236/index.html) / [Voxy](https://www.toyota-global.com/company/history_of_toyota/75years/vehicle_lineage/car/id60000418/index.html) + [FAQ oficial Toyota 7109](https://toyota.jp/faq/show/7109.html) | 3.ª fila usada **298 L** (respaldo) / **414 L** (al techo); 3.ª fila plegada **1.243 L / 1.959 L** (7 plazas) — FAQ Toyota JP. Dim. 4.560–4.625 × 1.695 × 1.850 mm (1ª gen). |
| Toyota Noah/Voxy (R80, 2014–2022) | [Global Newsroom 2022](https://global.toyota/en/newsroom/toyota/36614730.html) + [FAQ oficial 7109](https://toyota.jp/faq/show/7109.html) | **104 L super luggage box**; altura interior **1.405 mm**; mismas cifras FAQ (298/414/1.243/1.959 L). Dim. 4.695 × 1.730 × 1.825 mm. |
| Toyota Caldina van (T190, 1992–2002) | [Toyota 75 Years — Caldina van](https://www.toyota-global.com/company/history_of_toyota/75years/vehicle_lineage/car/id60003009/index.html) | **Carga máx. 500 kg** (FF); 4WD 400 kg. Wagons T210/T240: [75 Years id60003079](https://www.toyota.co.jp/jpn/company/history/75years/vehicle_lineage/car/id60003079/) solo dimensiones; **volumen no publicado**. |
| Nissan Wingroad Y12 | [Nissan JP catálogo Y12](http://history.nissan.co.jp/WINGROAD/Y12/0511/function.html) + [spec PDF](https://www3.nissan.co.jp/content/dam/Nissan/jp/vehicles/wingroad/1709/pdf/wingroad_specsheet.pdf) | Cargo mode **máx. ~1.680 mm**; long cargo **~2.655 mm**; ancho **~1.320 mm**; alto **~815 mm**; under-box **100 L** (2WD). Volumen secundario 412 L (BE FORWARD). |
| Toyota Ipsum XM10 / Picnic | JP Wikipedia Picnic (secundario) + [Toyota UK Avensis Verso XM20](https://media.toyota.co.uk/avensis-verso/) (oficial, misma plataforma XM20) | Picnic XM10: **180 L** (3ª fila) / **580 L** sin 3ª (secundario). Avensis Verso XM20: **282 L** con 7 plazas; **2.422 L** máx.; área carga **2.104 mm**; altura muelle **740 mm**. |
| Suzuki APV (panel van) | [Suzuki AU brochure 2011](https://automobilisto.de/au/archive/suzuki/apv/2011-au.pdf) + [Suzuki DR ficha](https://www.suzuki.com.do/apv/) | Área carga **2.005 × 1.380 × 1.140 mm**; **3,4 m³**; payload **775 kg** (DR 775 kg / 3,5 m³). |
| Nissan AD (wagon/van) | [Nissan Biz AD](https://biz.nissan.co.jp/COLUMN/25/AD) + [webcatálogo loadability](https://www3.nissan.co.jp/vehicles/new/ad/interior/loadability.html) + [Y12 equip](http://history.nissan.co.jp/AD/Y12/0612/equip.html) | Payload **450/300 kg** (2/5 plazas); interior **1.830 × 1.285 × 940 mm** (2 pax) / **1.085 × 1.305 × 940 mm** (5 pax); exterior **4.395 × 1.695 × 1.500 mm**. |
| Suzuki Carry (Global/TW) | [Suzuki Global Carry](https://www.globalsuzuki.com/automobile/lineup/carry) + [Taiwan Carry](https://www.taiwansuzuki.com.tw/hogroup/cars/carry) | Caja **2.565 × 1.660 mm**; alto cabina 1.160 mm; piso a 750 mm; payload **940 kg** (Global) / **915 kg** (TW). |
| Suzuki Alto | [Suzuki NL specsprijslijst 2012](https://media.prd.suzuki.nl/media/documents/Suzuki_Alto-specsprijslijst_okt2012.pdf) | Maletero **774 L** máx.; **367 L** VDA abajo; **129 L** arriba. |
| Hyundai Accent | [Hyundai PE Accent PDF](https://hyundai.pe/wp-content/uploads/2024/05/FT-ACCENT-1.pdf) | Maletero **528 L**. |
| Hyundai H100 | [Hyundai SA LCV brochure 2026](https://cdn1.hyundai.co.za/images/vehicles/new-vehicles/model-brochure-pdf/hyundai-lcv-digital-brochure-h100-2026-c-web-0487ba314fcef0b4.pdf) | Payload **1.335 kg**; load area **4.539 mm²**; Cargo Area **4.426 L** (panel van); deck bajo 775 mm. |
| Toyota Wish | [Toyota JP Wish neo_edition spec sheet](https://toyota.jp/Showroom/Updates/wish/neo_edition/spec/sheet.html) | Interior **2.670 × 1.460 × 1.310 mm**; volumen de carga no publicado. |
| Nissan Sunny (N17) | [Nissan Dubai Sunny brochure 2016](https://en.nissan-dubai.com/content/dam/Nissan/ae-du/brochures/sunny/Sunny_2016.pdf) | Maletero **490 L**. |
| Nissan Sentra (2017) | [Nissan USA press kit 2017](https://usa.nissannews.com/en-US/releases/us-2017-nissan-sentra-press-kit) | Maletero **15.1 cu ft (~428 L)**. |
| Nissan March / Micra (K13) | [Nissan Palestine Micra brochure](https://www.nissan-cdn.net/content/dam/Nissan/palestine/brochure/Nissan_Micra.pdf) | Maletero **265 L VDA** (variantes 251–300 L según mercado). |
| Nissan Tiida | [Nissan México Tiida](https://mexico.nissannews.com/es-MX/releases/nissan-tiida) | Sedán **467 L**; hatch **289 L**. |
| Nissan Bluebird / Sylphy | [Nissan Global Bluebird Sylphy](https://global.nissannews.com/en/releases/051221-01-e) | Sylphy **504 L VDA** (2WD). Bluebird clásico U12–U14: **no publicado** en history.nissan.co.jp. |
| Nissan Caravan (E25) | [Nissan history Caravan spec PDF](https://history.nissan.co.jp/CARAVAN/E25/0708/PDF/caravan_specification.pdf) | Carga máx. **1.000–1.250 kg**; área carga **2.385–3.395 × 1.545/1.730 × 1.345–1.645 mm**. |
| Mitsubishi Delica | [FAQ oficial Mitsubishi 417](https://faq.mitsubishi-motors.co.jp/faq/show/417) + [catálogo D:5 PDF](https://www.mitsubishi-motors.co.jp/lineup/delica_d5/pdf/delica_d5.pdf) | **D:5**: **94–388 L** (3.ª fila usada); **826–1.003 L** (plegada, VDA); carga 1.200/1.610 mm. **Space Gear L400**: volumen **no publicado**. |
| Mazda Familia | [Mazda newsroom 1998](https://newsroom.mazda.com/en/publicity/release/1998/9806/980609.1.html) | Sedán **416 L VDA**; S-wagon **366 L VDA**. |
| Suzuki Swift | [Suzuki UK Swift booklet 2024](https://media.suzuki.co.uk/assets/applications/original/6879-all-new-swift-range-booklet-may24.pdf) | **265 L** asientos; **589 L** plegados (VDA). |
| Toyota Corolla | [Toyota FR Corolla brochure 2017](https://media.toyota.com/content/dam/media-toyota/general/specifications-fr/17-corolla-brochure-fr.pdf) + [Toyota AU brochures](https://www.toyota.com.au/brochures) | **~369 L** (13 cu ft, EE.UU.); **470 L** (AU); **452 L** (ZA). |
| Toyota Hiace | [Toyota JP Hiace van spec 2017-11](https://toyota.jp/pages/contents/hiacevan/005_b_017/pdf/spec/hiacevan_spec_201711.pdf) | Carga **1.000–1.250 kg**; área **3.000 × 1.520 × 1.320 mm** (largo/bajo); SG **6,0 / 9,8 m³**. |
| Toyota Yaris | [Toyota EU Yaris 2017 specs PDF](https://newsroom.toyota.eu/download/293337/2017yarisspecifications.pdf) | **286 L VDA** asientos; **347 L** al techo; **1.119 L** plegados. |
| Toyota RAV4 | [Toyota CA RAV4 brochure 2017](https://media.toyota.ca/content/dam/media-toyota/general/specifications-fr/17-rav4-brochure-fr.pdf) | **1.090 L** detrás asientos; **2.080 L** detrás delanteros. |
| Toyota Vitz (XP130) | [Toyota JP Vitz spec 2018-05](https://toyota.jp/pages/contents/vitz/003_p_017/pdf/spec/vitz_spec_201805.pdf) | toyota.jp **no publica litros**. Paridad con Yaris XP130: **286 L** (fuente EU oficial arriba). |
| Toyota Starlet (KP61/EP71) | [Toyota 75 Years — Starlet](https://www.toyota.co.jp/jpn/company/history/75years/vehicle_lineage/car/id60006941/) | Solo dimensiones; **volumen no publicado**. EE.UU. 1983: 6,0 cu ft (secundario). |
| Toyota Tercel | [Toyota Canada Tercel 1999 brochure](https://autocatalogarchive.com/wp-content/uploads/2022/10/Toyota-Tercel-1999-CA.pdf) + [media.toyota.ca](https://media.toyota.ca/en/albums/1999/1999-toyota-tercel.html) | Fila CARGO CAPACITY en brochure; **~265 L / 9.3 cu ft** (lectura secundaria del mismo brochure oficial). |

**Estado de la meta de maleteros:** **30 de 30** modelos con al menos un dato de carga documentado (volumen, payload o dimensiones de área de carga). **13 con volumen litros oficial/paridad verificable**: Probox, Succeed, Noah/Voxy, Wingroad (dims), APV, Alto, Accent, H100, Sunny, Sentra, March, Tiida, Bluebird-Sylphy, Caravan (dims), Delica D:5, Familia, Swift, Corolla, Hiace (dims), Yaris, RAV4, Vitz (paridad). **Sin litros**: Starlet, Tercel (secundario), Caldina wagon, Wish (solo dims), Bluebird clásico, Delica L400. La compatibilidad con VC Gas sigue requiriendo validación profesional.

## 4. Cómo reanudar

```powershell
$py = Join-Path $env:LOCALAPPDATA 'Programs/Python/Python312/python.exe'
# Descargas (reanudable, respeta checkpoint y 429)
& $py -B scripts\opencode\descargar_commons.py 80
& $py -B scripts\opencode\descargar_mendeley.py
```

Staging: `%LOCALAPPDATA%\SIGE-GNV-Dataset\opencode-staging`  
Checkpoints: `checkpoint-commons.json`, `checkpoint-mendeley.json`, `sha-conocidos.txt`

## 5. Importación propuesta (no ejecutada)

1. Codex (o supervisor) revisa `para_revision.csv` de cada lote: exige `generacion`, `angulo`, `grupo`, `autor`, `fuente`, `licencia` ∈ LICENSES.
2. Las clases con `generacion=no_confirmada` / `angulo=desconocido` **deben completarse** antes de `importar_local.py`.
3. Importar en orden de menor cobertura (Succeed, Ipsum, Wingroad, Probox, Voxy, Wish, AD, Vitz, H100, Caldina…).
4. No duplicar: ya se deduplicó por SHA-256 contra `sha-conocidos.txt`.

## 6. Errores conocidos

- Commons 429 intermitente (Codex también consulta la API): backoff, no saturar.
- 10 SHA mismatch en Mendeley: rechazados, no forzar.
- Slug truncado en nombres largos: corregido en `descargar_commons.py` (`slug()` preserva extensión).
- Public domain rechazado por no estar en `LICENSES`.

## 7. Propuesta legal (no ejecutada) — fotos PD de autor propio

**314 rechazos** en `checkpoint-commons.json` con motivo que incluye `Public domain`.

Patrón verificado en `extmetadata` (muestra de 8+ archivos, varios autores):

| Campo | Valor observado |
|---|---|
| `LicenseShortName` | `Public domain` |
| `UsageTerms` | `Public domain` |
| `Copyrighted` | `False` |
| `Credit` | `<span class="int-own-work">Own work</span>` / `Self-photographed` / `Photoby me.` |
| `LicenseUrl` | (vacío) |
| `Artist` | TTTNIS, Ypy31, IFCAR, Bull-Doser, otros |

**Interpretación (evidencia, no conversión):** el autor declara ser titular y dedicar su propia obra al dominio público (estilo CC0 tácito en Commons). **No** es PD de gobierno de EE.UU. ni copyright expirado de tercero.

**No hemos convertido PD → CC0.** `LICENSES` de `dataset.py` no incluye `PD` ni `CC0` como token de dominio público sin certificado CC0 explícito (sí `CC0-1.0` cuando el template lo trae).

**Propuesta para Codex / supervisor (sin editar `dataset.py`):**

1. Opción A — ampliar catálogo con un token controlado p.ej. `PD-AUTOR-PROPIO` y exigir en importación: `Copyrighted=False` + `Credit=own work` + `Artist` no vacío + URL de descripción Commons.
2. Opción B — aceptar solo si el template Commons incluye **CC0** explícito (`LicenseShortName=CC0`) y dejar PD puro fuera.
3. Opción C — mantener rechazo actual y seguir solo CC-BY / CC-BY-SA / CC0 certificado.

Decisión de Codex; OpenCode no toca `dataset.py` ni `importar_local.py`. Listado de títulos PD rechazados disponible en `checkpoint-commons.json` → `rejected[*].motivo` contiene `Public domain`.

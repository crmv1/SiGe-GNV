# Avance de la meta de 30.000 fotos

[Reporte de las 30 clases (CSV)](progreso.csv) · [Datos del corte (JSON)](progreso.json)

Los archivos CSV y JSON se regeneran al completar un ciclo y son la fuente de los totales vigentes. El porcentaje usa solo originales verificados / 1.000; no cuenta escenas negativas, aumentos ni candidatos. Las cifras corresponden al último corte auditado, no a una lectura en tiempo real del proceso de descarga.

## Recolección y revisión

En Windows, la tarea programada `SIGE-GNV-Dataset` ejecuta `scripts/cotizador/ciclo.py` al iniciar sesión y cada 30 minutos, con la cuenta habitual y sin elevación. Usa `%LOCALAPPDATA%\SIGE-GNV-Dataset` para los archivos, checkpoints, instantáneas y logs. El proceso no depende del IDE. Si se reinicia el equipo, retoma después de iniciar sesión. No se prometen descargas durante una suspensión o una sesión cerrada. `ciclo.log` rota; `*.ultima.log` conserva la salida del último paso. Un bloqueo impide que dos ciclos escriban sobre el mismo directorio. Se pausa la descarga si quedan menos de 15 GiB libres y los pasos tienen límites de tiempo.

El ciclo recoge de Flickr vía Openverse e incorpora lotes autorizados de otras fuentes cuando existe un `entrada/<lote>/para_revision.csv` con sus fotos. Después deduplica, reconstruye el reporte y aplica revisión preliminar con CLIP local (LAION ViT-B/32 en `safetensors`, revisión fijada). CLIP guarda candidatos top-3 en `clip.sqlite`; solo señala desacuerdos, no acredita licencia ni verdadera identidad. Fallos del clasificador no invalidan el reporte consolidado. El piloto sigue siendo el modelo publicado; ninguna decisión preliminar cambia las alternativas comerciales.

Se inspeccionaron visualmente 50 candidatos de Ipsum, Probox, Succeed y Voxy. Las 16 exclusiones confirmadas corresponden a dos vehículos mal etiquetados, dos miniaturas y doce detalles mecánicos. Los demás registros de la muestra aún requieren confirmar licencia, etiqueta y grupo de vehículo antes del entrenamiento.

El barrido utiliza Flickr vía Openverse y combina nombres en tres idiomas, términos geográficos, chasis y años. Recorre las páginas disponibles de cada consulta sin fijar una cuota de fotos por clase. Conserva los bytes recibidos del enlace autorizado sin recomprimirlos, junto con la URL de procedencia, el autor y la licencia declarada. La resolución del archivo disponible depende de la fuente; no debe confundirse con el original de cámara.

```powershell
$p = "$env:LOCALAPPDATA\Temp\opencode"
python scripts/cotizador/openverse_flickr.py "$p\barrido-30-v1" --por-consulta 20 --todos --barrido --reanudar --continuo
```

No ejecutar dos procesos contra el mismo destino. `estado.json` conserva las consultas y páginas procesadas; `--continuo` espera el `Retry-After` indicado en un HTTP 429. Los archivos y manifiestos de procedencia de esta corrida se guardan en `barrido-30-v1`; el corte consolidado usado aquí está en `barrido-audit-v1.csv`, en ese mismo directorio temporal padre.

`revision_local.py` valida la lectura de las imágenes y señala indicios de baja calidad, etiquetas en conflicto y procedencia incompleta. Genera CSV por clase ordenados para revisar primero las alertas. En el corte total señaló 1.430 registros. Las alertas son indicios, no decisiones automáticas. Antes de aprobar una foto, contrastar la página original, corregir la etiqueta y anotar generación, ángulo y grupo de vehículo físico. Para una inspección visual por lotes se pueden generar hojas numeradas con `hojas_revision.py`.

Para regenerar el reporte permanente, ejecutar `progreso.py` con destino `docs/cotizador-dataset`, el manifiesto consolidado, `--particiones` con las particiones revisadas, `--fichas` con la exportación local de fichas y `--decisiones docs/cotizador-dataset/decisiones-visuales.csv`. Las decisiones se vinculan por modelo y URL, para no depender del orden de las hojas de contacto. Ver las fuentes y sus límites en [la recolección prioritaria](../COTIZADOR_RECOLECCION_PRIORITARIA.md) y [el corpus piloto](../COTIZADOR_CORPUS_PILOTO.md).

## Catálogo técnico

`024_cotizador_sunny_b110.sql` añade el [Sunny B110 de cuatro puertas de 1970](https://www.nissan-global.com/EN/HERITAGE_COLLECTION/datsun_sunny_1200_4_deluxe.html), con motor A12, dimensiones exteriores y batalla. Maletera y verificación comercial pendientes.

## Supervisión

La hoja de contacto muestra 50 o 100 candidatas. Filtra por modelo, generación, fuente, licencia, concordancia y categoría preliminar. El ciclo publica `cola-revision.json` después de la auditoría y el panel ordena primero las candidatas prioritarias. Abre cada miniatura y revisa el enlace de origen, autor y licencia. Comprueba etiqueta, generación, ángulo y grupo del vehículo. Para aprobar un lote, selecciona únicamente vistas ya revisadas que compartan esos datos, incluido el ángulo y la evidencia de licencia. Si varía algún dato, confirma cada foto por separado. Para descartar un lote, registra el motivo común. Cada envío se guarda en SQLite y el panel excluye las fotos decididas de la cola. El historial muestra las 100 últimas decisiones por clase.

Los hashes y los embeddings se usan para localizar imágenes cercanas. En una vista de vecinas, revisa si muestran realmente la misma unidad antes de asignar un grupo. Si están instalados TorchVision y los pesos oficiales SSDLite en `fuentes`, el ciclo procesa hasta 48 hashes nuevos por vuelta en `deteccion.sqlite`. Una foto con cero o varios vehículos detectados se deriva a revisión manual. Las señales de los tres modelos conservan la obligación de revisión humana.

El filtro **Ambos sugieren el mismo modelo alternativo** reúne posibles errores de etiqueta detectados por CLIP y SigLIP. Para recuperar una foto, comprueba vehículo y licencia en la fuente, elige **Modelo confirmado** en la ficha individual y registra generación, ángulo, grupo y evidencia. La decisión queda en el historial de la clase original y la foto aprobada se contabiliza en la clase confirmada. Las aprobaciones por lote se aplican a la clase actual.

**Recuperar por modelo sugerido** agrupa las candidatas de cualquier clase de origen por el modelo que sugieren ambos motores. Ordena primero los destinos con menos originales verificados y enlaza cada foto con su ficha individual. Las decisiones existentes se excluyen de esta vista.

El ciclo puede ampliar el lote de Hugging Face cuando existe `fuentes/hf-car-metadata.csv` en la raíz persistente. Usa el índice fijado, procedencia y licencia por imagen, hasta 12 archivos adicionales por clase y vuelta, y el bloqueo del ciclo. Los errores remotos aplazan esta fuente y el agotamiento del índice queda registrado por clase. El reporte por clase distingue descargadas, candidatas, verificadas, descartes, pendientes, grupos, generaciones y entrenamiento. [CSV de avance](progreso.csv)

### Fuentes en evaluación

- Para búsquedas dirigidas, Commons tiene categorías separadas de Succeed 2014, Voxy R80 y Wingroad Y12. Comprueba la ficha de cada archivo y contrasta las variantes cercanas antes de registrar decisiones. [Succeed](https://commons.wikimedia.org/wiki/Category:Toyota_Succeed_(2014)) · [Voxy](https://commons.wikimedia.org/wiki/Category:Toyota_Voxy_(R80)) · [Wingroad](https://commons.wikimedia.org/wiki/Category:Nissan_Wingroad_(Y12))
- En Cochabamba, cruza la categoría de transporte de Commons con la ubicación documentada de cada foto. Algunos ejemplos de tipos de vehículo que enlaza el inventario de rutas representan el tipo de transporte y requieren corroboración geográfica individual. Usa los catálogos de subasta como referencia de presencia local y comprueba permisos individuales antes de incorporar imágenes. [Commons](https://commons.wikimedia.org/wiki/Category:Transport_in_Cochabamba) · [Rutas de Cochabamba](https://wiki.openstreetmap.org/wiki/ES:Cochabamba/Transporte_público/Análisis/Rutas_en_Cochabamba) · [DIRCABI](https://dircabi.mingobierno.gob.bo/sites/default/files/2025-10/monetizacion/CATALOGO_COCHABAMBA_T3_2025_0.pdf)
- Open Images V7 ofrece anotaciones de detección y metadatos de imagen. Es candidato para escenas y desconocidos con licencia individual comprobada. Falta medir su cobertura aprovechable de las 30 clases. [Descargas oficiales](https://storage.googleapis.com/openimages/web/download_v7.html)
- CompCars y el conjunto brasileño UFPR-VCR se mantienen fuera del corpus comercial por sus restricciones académicas o no comerciales. [CompCars](https://mmlab.ie.cuhk.edu.hk/datasets/comp_cars/) · [UFPR-VCR](https://github.com/Lima001/UFPR-VCR-Dataset/blob/main/README.md)
- El índice carimages-rights de Hugging Face ofrece procedencia, autor y licencia. Sirve para cotejar candidatos existentes de Commons. [Ficha del índice](https://huggingface.co/datasets/carimages/carimages-rights)
- Los lotes bolivianos se incorporan por la bandeja de entrada con permiso documentado y referencia por fotografía. Kaggle, Roboflow y otros repositorios se evalúan por licencia y trazabilidad de cada imagen antes de integrar un conector.

**Panel local:** <http://127.0.0.1:8768/>. La tarea `SIGE-GNV-Dataset-Panel` lo levanta al iniciar sesión. Muestra la etapa actual cada cinco segundos y abre las clases con menor número de candidatos primero. Cada aprobación exige generación, ángulo, grupo físico y evidencia de revisión de licencia; las decisiones se registran en `decisiones.sqlite`. Los vecinos visuales se calculan a partir de embeddings CLIP disponibles y no asignan grupos automáticamente.

Abre **Progreso de los 30 modelos** para consultar el último corte auditado y saltar a la cola de cada clase. La tabla muestra fotos verificadas, pendientes, descartadas y descargadas, avance, grupos registrados, entrenamiento y restantes. Los grupos históricos del piloto pueden usar el autor como aproximación.

El ciclo alterna Flickr y Wikimedia como proveedores del índice Openverse, con checkpoints separados. Si el servicio compartido limita ambas búsquedas, los lotes locales autorizados, la deduplicación y la curación siguen disponibles. Para la comprobación preliminar se compara el identificador de licencia con la URL canónica; la página del autor sigue siendo la fuente para decidir casos dudosos.

`experimento_local.py` solo inicia una corrida si hay una clase nueva con al menos 100 fotos revisadas y 12 grupos registrados, además de negativos y otras clases. `dataset.py` vuelve a exigir cantidad y separación tras deduplicar. Cada corpus tiene un identificador para evitar repetir corridas exitosas. Un candidato evaluado queda fuera de la ruta de pesos publicada hasta que se valide su comparación con el modelo activo.

`SIGE-GNV-Dataset-Supervisor` comprueba la tarea cada cinco minutos. `estado-ciclo.json` guarda la etapa, PID, tareas completadas y última señal de actividad. Si se pierde la señal, el supervisor solo detiene un hijo cuya identidad y relación con el ciclo puede comprobar. Los límites temporales del ciclo permiten que los procesos recuperables vuelvan a arrancar desde sus checkpoints. La auditoría reutiliza huellas guardadas en SQLite y usa un índice por bandas para buscar coincidencias perceptuales.

CLIP y SigLIP tienen bases SQLite separadas bajo el directorio persistente. La cola de revisión conserva ambos top-3. Estos resultados no forman parte de los totales verificados. Para SigLIP en el entorno local se comprobó `transformers==4.57.6` con `sentencepiece==0.2.0`.

La migración `023_cotizador_sunny_b10.sql` añade la referencia del [Datsun Sunny B10 de 1966](https://www.nissan-global.com/EN/HERITAGE_COLLECTION/datsun_sunny_deluxe.html). Nissan documenta dimensiones exteriores, batalla y motor A10; la fuente no publica capacidad de maletera. El registro queda pendiente de verificación del taller y no crea alternativas comerciales.

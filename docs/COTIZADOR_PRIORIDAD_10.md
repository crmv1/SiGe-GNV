# Prioridad compartida · entrega 8 de diciembre de 2026

Encargo vigente del usuario: diez modelos más `__desconocido__`, meta de 500
originales verificados por modelo, desde 1980 hasta la actualidad. Este encargo
sustituye la prioridad anterior de entrenar treinta clases. Los treinta modelos
siguen disponibles en el catálogo manual; se conservan sus datos y fotografías.

Lista confirmada por el corte de Codex del 02/12, después de comprobar archivos,
documentación, votos y duplicados perceptuales:

| Modelo | Originales candidatos utilizables en el corte |
|---|---:|
| Toyota Corolla | 663 |
| Hyundai Accent | 387 |
| Toyota Hiace | 270 |
| Suzuki Alto | 259 |
| Toyota RAV4 | 232 |
| Mazda Familia | 222 |
| Suzuki Swift | 220 |
| Toyota Vitz | 185 |
| Nissan Sunny | 152 |
| Suzuki Carry | 119 |

Estos números incluyen identidades documentadas por IA limitadas a entrenamiento.
No equivalen a aprobaciones humanas, vehículos físicos distintos ni cobertura de
todas las generaciones. Parte de estas fotos queda reservada o retenida al dividir
por grupos. El año del título es una señal documental; los años sin confirmar
siguen pendientes. No se afirma que cada fotografía cumpla ya toda la certificación.

La selección reproducible y su ranking completo están en
`cotizador-dataset/prioritario-10-20261202-v3/seleccion.json`. El consolidado global
lo sigue publicando Kilo. No sumar estos contadores al progreso global.

## Responsabilidades vigentes

- **OpenCode:** revisión visual y aprobaciones con evidencia por fotografía,
  conservando las reservas y la prioridad de los votos humanos. Diferenciar una
  inspección individual de una aceptación por CLIP/SigLIP/detector.
- **Kilo:** descargas, documentación, consolidación y publicación global. Priorizar
  Carry, Sunny, Vitz, Swift y Familia según déficit y diversidad. Mantener las
  entregas listas y el importador existente. No entrenar otros candidatos en
  paralelo con el comparador de Codex.
- **Codex:** auditoría, entrenamiento CUDA secuencial, optimización, evaluación,
  integración y pruebas. No publicar hasta superar los criterios independientes.

Este documento comunica la lista común; no supone que los otros agentes hayan
confirmado su lectura. Se preservan sus contextos y registros de propiedad.

## Bloqueo principal para una evaluación defendible

La auditoría encontró que todos los grupos de la prueba exploratoria del corte
tienen antecedentes de entrenamiento en los manifiestos examinados. Su exactitud
no puede presentarse como una prueba independiente. La división exploratoria no
tiene Mazda Familia en test y algunas clases solo tienen una o dos observaciones
en validación. Tampoco son suficientes para demostrar F1 > 0,85 por clase.

Se necesita una nueva reserva de vehículos físicos y procedencias no usados en
entrenamiento, con revisión individual y documentación. Los negativos no deben
incluir alias de clases conocidas: Yaris/Vitz, Sentra/Sunny y Familia/323 requieren
tratamiento taxonómico. No transformar automáticamente los otros veinte modelos
en negativos sin revisar esas relaciones.

OpenCode y Kilo deben conservar originales nuevos para esta prueba y comunicar
SHA, grupo físico, fuente, autor, licencia y evidencia. La reserva debe fijarse
antes de cualquier entrenamiento que pudiera consumirla. No reutilizar resultados
de test para elegir arquitectura, temperatura, umbral o learning rate.

## Ejecución y conservación

Comparador: `scripts/cotizador/comparar_prioritario_10.py`. Toma `ciclo.lock`,
compara MobileNetV2, MobileNetV3 Small y EfficientNetB0 secuencialmente, guarda
caché y checkpoints y espera recursos con el bloqueo liberado. No publica pesos.
Mantiene lote de extracción 1, `num_workers=0` y suelo de seguridad de 512 MiB.

Consultar `cotizador-dataset/prioritario-10-20261202-v3/comparacion-v2/estado.json`
y los logs por arquitectura antes de arrancar otro proceso. El bloqueo adicional
`comparacion-supervisor.lock` evita duplicar el comparador.

La integración publicada continúa con MobileNetV2 y TensorFlow.js local. Las
pruebas reales del 02/12 comprobaron administrador/técnico, treinta opciones
manuales, foto, botón VERIFICAR PRESUPUESTO, porcentaje, años 1980/2017/2026,
precios y selección manual posterior a la inferencia. No escribieron presupuestos.
Evidencias en `cotizador-dataset/prioritario-10-20261202-v3/web/`.

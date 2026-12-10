import os
import json
from datetime import datetime

# Generate report
report_path = os.path.join(os.path.dirname(__file__), '..', 'docs', 'cotizador-dataset', 'INFORME-KILO-2026-12-03-0830.md')

# Read current state
with open('C:/Users/camii/Music/Proyecto/docs/cotizador-dataset/progreso.json', 'r') as f:
    progress = json.load(f)

# Calculate totals
total_encontradas = sum(item['encontradas'] for item in progress)
total_descargadas = sum(item['descargadas'] for item in progress)
total_verificadas = sum(item['verificadas'] for item in progress)
total_pendientes = sum(item['pendientes'] for item in progress)

# Create report
report_content = f"""# INFORME KILO - 2026-12-03 08:30

**Corte actual**: 2026-12-03 08:30 (hora Bolivia, UTC-4)

**Meta**: 30,000 originales verificadas (1,000 por clase)

**Estado**:
- Total encontradas: {total_encontradas:,}
- Total descargadas: {total_descargadas:,}
- Total verificadas: {total_verificadas:,}
- Total pendientes: {total_pendientes:,}

**Desglose por vehículo**:

"""

for item in progress:
    report_content += f"- **{item['modelo']}**: {item['verificadas']:,} verificadas, {item['pendientes']:,} pendientes\\n"

report_content += f"""

**Fuentes utilizadas**: 
- Hugging Face
- Commons
- OpenCode
- Mendeley
- Otras fuentes autorizadas

**Acciones pendientes**:
- Continuar validación de fotografías
- Recuperar documentación de 2307 fotografías bloqueadas
- Corregir anomalías detectadas
- Alcanzar 500 verificadas por vehículo

**Generado automáticamente**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

"""

with open(report_path, 'w', encoding='utf-8') as f:
    f.write(report_content)

print(f"Informe generado en: {report_path}")
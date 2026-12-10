"""Navegador real y votos exclusivamente en SQLite aislada; producción solo lectura."""
import csv
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen
from playwright.sync_api import sync_playwright,expect

REPO=Path(__file__).resolve().parents[2]
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
ART=REPO/'docs/cotizador-dataset/panel-reparacion-20261202'


def votes(root):
    with sqlite3.connect(root/'decisiones.sqlite') as db:
        return db.execute('SELECT COUNT(*) FROM identidad_revision').fetchone()[0]


def main():
    ART.mkdir(parents=True,exist_ok=True)
    fixture=Path(os.environ['TEMP'])/('sige-panel-controlado-'+str(time.time_ns()))
    fixture.mkdir();(fixture/'fotos').mkdir()
    # SQLite online backups preserve a consistent snapshot even during user review.
    for name in ('decisiones.sqlite','reservas-revision.sqlite','documentacion.sqlite'):
        with sqlite3.connect((ROOT/name).as_uri()+'?mode=ro',uri=True) as src,sqlite3.connect(fixture/name) as dest:src.backup(dest)
    with sqlite3.connect(fixture/'reservas-revision.sqlite') as db:
        db.execute('DELETE FROM reservas') # Test copy only, production reservations intact.
    from decisiones_ia import identity_votes
    human={sha for _,sha in identity_votes(ROOT)}
    rows=[]
    with (ROOT/'consolidado.csv').open(encoding='utf-8-sig',newline='') as stream:
        for row in csv.DictReader(stream):
            if row['modelo']!='Hyundai Accent' or row['sha256'] in human:continue
            source=Path(row['archivo'])
            if not source.is_file():continue
            target=fixture/'fotos'/f"{row['sha256']}.jpg"
            if not target.exists():os.link(source,target)
            rows.append(dict(row,archivo=str(target)))
            if len(rows)>=400:break
    with (fixture/'consolidado.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    # AI decisions are not deleted in production. The fixture retains only doubts
    # so every selected image exercises the pending-review path.
    with sqlite3.connect(fixture/'reservas-revision.sqlite') as db:
        db.execute("UPDATE identidad_ia SET decision='dudoso'")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='validacion_automatica'").fetchone():
            db.execute('DELETE FROM validacion_automatica')
    shutil.copy2(ROOT/'particiones.json',fixture/'particiones.json')
    shutil.copy2(ROOT/'elegibles-ia-opencode.json',fixture/'elegibles-ia-opencode.json')
    shutil.copy2(REPO/'docs/cotizador-dataset/progreso.json',fixture/'progreso.json')
    (fixture/'NO_USAR_PARA_ENTRENAR.marker').write_text('Prueba aislada de interfaz. Votos sintéticos solo en esta copia.',encoding='utf8')
    process=subprocess.Popen([sys.executable,str(REPO/'scripts/cotizador/panel_local.py'),str(fixture),'--puerto','8878','--progreso',str(fixture/'progreso.json')],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    before=votes(fixture)
    result=dict(fixture=str(fixture),produccion_sin_votos_de_prueba=True)
    try:
        for _ in range(80):
            try:
                with urlopen('http://127.0.0.1:8878/api/revision-sesion',timeout=1):break
            except OSError:time.sleep(.25)
        with sync_playwright() as p:
            browser=p.chromium.launch(channel='chrome',headless=True)
            page=browser.new_page(viewport={'width':1400,'height':1000})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto('http://127.0.0.1:8878/revision-masiva')
            page.locator('#model').select_option('Hyundai Accent')
            page.locator('#size').select_option('100')
            expect(page.locator('#grid article')).to_have_count(100,timeout=45000)
            page.locator('#grid img').evaluate_all("images=>images.forEach(i=>i.loading='eager')")
            page.wait_for_function("document.querySelectorAll('#grid img').length===100 && [...document.querySelectorAll('#grid img')].every(i=>i.complete&&i.naturalWidth>0)",timeout=60000)
            assert page.locator('#priorityOnly').is_checked()
            assert not page.locator('#showCompleted').is_checked()
            assert page.locator('#model option[value="Toyota Corolla"]').count()==0
            page.locator('#grid input[type=checkbox]').nth(0).check();page.locator('#grid input[type=checkbox]').nth(1).check()
            page.get_by_role('button',name='Aceptar seleccionadas revisadas',exact=True).click()
            expect(page.locator('#status')).to_contain_text('2 guardadas',timeout=60000)
            expect(page.locator('#grid article')).to_have_count(100,timeout=45000)
            assert votes(fixture)==before+2
            page.locator('#selectAll').click()
            expect(page.locator('#selectedCount')).to_contain_text('100 seleccionadas')
            page.get_by_role('button',name='Aceptar seleccionadas revisadas',exact=True).click()
            expect(page.locator('#status')).to_contain_text('100 guardadas',timeout=60000)
            expect(page.locator('#grid article')).to_have_count(100,timeout=45000)
            assert votes(fixture)==before+102
            page.screenshot(path=str(ART/'guardado-masivo-aislado.png'),full_page=False)
            result.update(fotos_cargadas=100,guardadas_solo_fixture=102,siguiente_lote_automatico=True,errores_js=errors)
            assert not errors
            page.close()
            # Production: images and controls only. No approval/rejection POST.
            real=browser.new_page(viewport={'width':1400,'height':1000})
            real.goto('http://127.0.0.1:8768/revision-masiva')
            real.locator('#model').select_option('Hyundai Accent')
            real.locator('#size').select_option('100')
            expect(real.locator('#grid article')).to_have_count(100,timeout=45000)
            real.locator('#grid img').evaluate_all("images=>images.forEach(i=>i.loading='eager')")
            real.wait_for_function("[...document.querySelectorAll('#grid img')].every(i=>i.complete&&i.naturalWidth>0)",timeout=60000)
            real.screenshot(path=str(ART/'produccion-100-fotos.png'),full_page=False)
            result['produccion_fotos_reales']=100
            browser.close()
    finally:
        process.terminate()
        try:process.wait(timeout=10)
        except subprocess.TimeoutExpired:process.kill()
        (ART/'resultado.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()

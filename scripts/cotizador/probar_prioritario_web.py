"""Prueba real de lectura para administrador/técnico; sin crear presupuestos."""
import argparse
import json
import os
import re
from pathlib import Path
from urllib.request import urlopen
from playwright.sync_api import sync_playwright, expect

REPO=Path(__file__).resolve().parents[2]


def run(dataset, evidence_dir=None, base_url='http://localhost:5173'):
    evidence=evidence_dir or dataset/'web'
    evidence.mkdir(parents=True,exist_ok=True)
    with urlopen('http://127.0.0.1:3100/api/health',timeout=5) as response:
        health=json.load(response)
        db_port=response.headers.get('X-DB-Puerto')
    if db_port!='3307' or health.get('database')!='connected':
        raise ValueError('La prueba exige la instancia aislada identificada 3307; no usar la base real 3306.')
    test_accounts = {
        'administrador': (os.environ.get('SIGE_E2E_ADMIN_USER'), os.environ.get('SIGE_E2E_ADMIN_PASSWORD')),
        'tecnico': (os.environ.get('SIGE_E2E_TECH_USER'), os.environ.get('SIGE_E2E_TECH_PASSWORD')),
    }
    test_tokens = {
        'administrador': os.environ.get('SIGE_E2E_ADMIN_TOKEN'),
        'tecnico': os.environ.get('SIGE_E2E_TECH_TOKEN'),
    }
    if not all(user and password for user, password in test_accounts.values()):
        documented = dict(re.findall(r'\| `(administrador|tecnico)` \| `([^`]+)` \|',
            (REPO/'USUARIOS_Y_ARRANQUE.md').read_text(encoding='utf8')))
        test_accounts = {role: (role, documented[role]) for role in ('administrador', 'tecnico')}
    splits=json.loads((dataset/'splits.json').read_bytes())
    sample=next(r for r in splits['val'] if r['modelo']=='Toyota Corolla')
    results=[]
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(channel='chrome',headless=True)
        try:
            for role in ('administrador','tecnico'):
                username, password = test_accounts[role]
                page=browser.new_page(viewport={'width':1440,'height':1100})
                errors=[]
                page.on('pageerror',lambda error:errors.append(str(error)))
                if test_tokens[role]:
                    token_json=json.dumps(test_tokens[role])
                    page.add_init_script(f"localStorage.setItem('gnv_token', {token_json});")
                    # The test DB has no fixture users. Mock only the UI session
                    # lookup; the following catalog and recognition requests use
                    # the real backend with a project-signed role JWT.
                    test_user={'id':900001 if role=='administrador' else 900002,
                               'username':f'codex-e2e-{role}','rol':role}
                    page.route('**/api/auth/me', lambda route, _request, user=test_user: route.fulfill(
                        status=200, content_type='application/json',
                        body=json.dumps({'success':True,'user':user})))
                page.goto(base_url)
                if not test_tokens[role]:
                    page.locator('#username').fill(username)
                    page.locator('#password').fill(password)
                    page.locator('button[type=submit]').click()
                page.get_by_role('button',name='Cotizador IA').click(timeout=20000)
                expect(page.get_by_role('heading',name='Cotizador Inteligente GNV')).to_be_visible()
                model=page.get_by_label('Confirmar o corregir marca y modelo')
                expect(model.locator('option')).to_have_count(31)
                for label in ('Toyota Corolla','Suzuki Carry','Toyota Succeed'):
                    model.select_option(label=label)
                    expect(model.locator('option:checked')).to_have_text(label)
                    year=page.get_by_label('Año confirmado del vehículo')
                    for value in ('1980','2017','2026'):
                        year.fill(value)
                        expect(year).to_have_value(value)
                simulation=page.get_by_role('heading',name='Simulación económica preliminar').locator('..')
                page.get_by_label('Cilindro para la simulación').select_option('40')
                expect(simulation.get_by_text('Total referencial 8.500,00 Bs')).to_be_visible()
                expect(simulation.get_by_text('Total referencial 10.300,00 Bs')).to_be_visible()
                page.locator('input[type=file]:not([capture])').set_input_files(sample['path'])
                expect(page.get_by_alt_text('Vista previa del vehículo')).to_be_visible()
                page.get_by_role('button',name='VERIFICAR PRESUPUESTO').click()
                expect(page.get_by_text(re.compile('Sugerencias a confirmar|Vehículo no reconocido con suficiente certeza'))).to_be_visible(timeout=90000)
                expect(page.get_by_role('button',name=re.compile(r'Toyota Corolla.*\d+\.\d+ %'))).to_be_visible()
                model.select_option(label='Toyota Succeed')
                expect(model.locator('option:checked')).to_have_text('Toyota Succeed')
                page.screenshot(path=str(evidence/f'{role}.png'),full_page=True)
                if errors:
                    raise AssertionError(errors)
                results.append(dict(rol=role,autenticacion=('jwt_backend_real_me_mocked' if test_tokens[role] else 'login_password'),catalogo=30,seleccion_manual=True,anios=[1980,2017,2026],
                    precios=True,inferencia_api_real=True,errores_js=errors,presupuestos_escritos=0))
                page.close()
        finally:
            browser.close()
    (evidence/'resultado.json').write_text(json.dumps(dict(instancia=db_port,resultados=results),indent=2),encoding='utf8')
    print(json.dumps(results),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--evidence-dir',type=Path)
    parser.add_argument('--base-url',default='http://localhost:5173')
    args=parser.parse_args()
    run(args.dataset,args.evidence_dir,args.base_url)

"""Flujo Chrome de presupuesto sobre MariaDB aislada 3307, con fixture local."""
import json
import os
import re
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


def run(sample: Path, evidence: Path, origin: str):
    api = os.environ.get("SIGE_E2E_API", "http://127.0.0.1:3100")
    with urlopen(f"{api}/api/health", timeout=5) as response:
        health, db_port = json.load(response), response.headers.get("X-DB-Puerto")
    if db_port != "3307" or health.get("database") != "connected":
        raise RuntimeError("Cancelado: la API no apunta a MariaDB aislada 3307.")
    token = os.environ.get("SIGE_E2E_ADMIN_TOKEN")
    if not token:
        raise RuntimeError("Falta JWT temporal de administrador para la prueba.")
    evidence.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1100})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.add_init_script(f"localStorage.setItem('gnv_token', {json.dumps(token)});")
        user = {"id": 900001, "username": "codex-e2e-administrador", "rol": "administrador"}
        page.route("**/api/auth/me", lambda route: route.fulfill(status=200,
            content_type="application/json", body=json.dumps({"success": True, "user": user})))
        page.goto(origin)
        page.get_by_role("button", name="Cotizador IA").click(timeout=20000)
        expect(page.get_by_role("heading", name="Cotizador Inteligente GNV")).to_be_visible()
        model = page.get_by_label("Confirmar o corregir marca y modelo")
        expect(model.locator("option")).to_have_count(31, timeout=30000)
        page.locator("input[type=file]:not([capture])").set_input_files(str(sample))
        expect(page.get_by_alt_text(re.compile("Vista previa del vehículo", re.I))).to_be_visible()
        page.get_by_role("button", name="VERIFICAR PRESUPUESTO").click()
        expect(page.get_by_text(re.compile("Sugerencias a confirmar|Vehículo no reconocido", re.I))).to_be_visible(timeout=90000)
        model.select_option(label="Toyota Corolla")
        expect(model.locator("option:checked")).to_have_text("Toyota Corolla")
        page.get_by_label("Año confirmado del vehículo").fill("2012")
        expect(page.get_by_text("Fixture E2E aislado", exact=False)).to_be_visible(timeout=15000)
        pair = page.get_by_label("Seleccionar equipo y cilindro (pareja verificada)")
        expect(pair).to_be_visible()
        second = pair.locator("option").filter(has_text=re.compile(r"60 L.*11\.300,00")).first
        expect(second).to_have_count(1)
        pair.select_option(value=second.get_attribute("value"))
        expect(page.get_by_text("Total estimado:", exact=False)).to_contain_text("11.300,00")
        page.get_by_label("Confirmo vehículo, año, equipo y cilindro").check()
        page.get_by_role("button", name="Guardar presupuesto").click()
        saved = page.get_by_role("status").filter(has_text=re.compile(r"Presupuesto #\d+ guardado"))
        expect(saved).to_be_visible(timeout=15000)
        quote_id = re.search(r"#(\d+)", saved.inner_text()).group(1)
        page.screenshot(path=str(evidence / "presupuesto-guardado.png"), full_page=True)
        page.reload()
        page.get_by_role("button", name="Cotizador IA").click()
        page.get_by_role("button", name="Historial", exact=True).click()
        entry = page.get_by_text(re.compile(fr"^#{quote_id}\s"))
        expect(entry).to_be_visible(timeout=15000)
        expect(entry).to_contain_text("11.300,00")
        page.screenshot(path=str(evidence / "historial-tras-recarga.png"), full_page=True)
        if errors:
            raise AssertionError(f"Errores JavaScript: {errors}")
        result = {"result": "ok", "role": "administrador", "db_port": db_port,
                  "auth_mode": "JWT de prueba + /auth/me simulado; rutas y escritura reales en 3307",
                  "fixture": "Corolla E2E aislado preexistente", "quote_id": int(quote_id),
                  "year": 2012, "kit": 6100, "cylinder_l": 60,
                  "total_bob": 11300, "history_verified_after_reload": True,
                  "production_db_touched": False, "js_errors": errors}
        (evidence / "resultado.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        browser.close()
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--origin", default="http://localhost:5173")
    args = parser.parse_args()
    run(args.sample, args.evidence, args.origin)

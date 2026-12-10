"""Smoke funcional de Chrome para 10 modelos y desconocido; no mide exactitud."""
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


def run(dataset: Path, evidence: Path, origin: str):
    api = os.environ.get("SIGE_E2E_API", "http://127.0.0.1:3100")
    with urlopen(f"{api}/api/health", timeout=5) as response:
        health = json.load(response)
        db_port = response.headers.get("X-DB-Puerto")
    if db_port != "3307" or health.get("database") != "connected":
        raise RuntimeError("Se cancela: la API no identifica MariaDB aislada 3307.")
    tokens = {"administrador": os.environ.get("SIGE_E2E_ADMIN_TOKEN"),
              "tecnico": os.environ.get("SIGE_E2E_TECH_TOKEN")}
    if not all(tokens.values()):
        raise RuntimeError("Faltan JWT temporales de pruebas locales.")
    data = json.loads((dataset / "splits.json").read_bytes())
    labels = data["labels"]
    expected = labels[:-1]
    samples = []
    for label in expected + ["__desconocido__"]:
        row = next((r for r in data["val"] if r["modelo"] == label), None)
        if not row:
            raise RuntimeError(f"Falta muestra reservada de validación: {label}")
        path = Path(row.get("path") or row.get("archivo"))
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
            raise RuntimeError(f"Archivo o SHA no verificable para {label}")
        samples.append((label, path, row["sha256"]))

    evidence.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        try:
            for role, token in tokens.items():
                context = browser.new_context(viewport={"width": 1440, "height": 1100})
                page = context.new_page()
                js_errors = []
                api_results = []
                page.on("pageerror", lambda err: js_errors.append(str(err)))
                http_errors = []
                page.on("response", lambda response: http_errors.append({"status": response.status,
                    "url": response.url}) if "/api/" in response.url and response.status >= 400 else None)

                def capture(response):
                    if response.url.endswith("/api/ai/vehicle-recognition"):
                        try:
                            api_results.append({"status": response.status, "body": response.json()})
                        except Exception:
                            api_results.append({"status": response.status})
                page.on("response", capture)
                page.add_init_script(f"localStorage.setItem('gnv_token', {json.dumps(token)});")
                user = {"id": 900001 if role == "administrador" else 900002,
                        "username": f"codex-e2e-{role}", "rol": role}
                page.route("**/api/auth/me", lambda route, _req, user=user: route.fulfill(
                    status=200, content_type="application/json",
                    body=json.dumps({"success": True, "user": user})))
                page.goto(origin)
                page.get_by_role("button", name="Cotizador IA").click(timeout=20000)
                expect(page.get_by_role("heading", name="Cotizador Inteligente GNV")).to_be_visible()
                model = page.get_by_label("Confirmar o corregir marca y modelo")
                try:
                    expect(model.locator("option")).to_have_count(31, timeout=30000)
                except Exception:
                    page.screenshot(path=str(evidence / f"{role}-failure.png"), full_page=True)
                    (evidence / f"{role}-failure.json").write_text(json.dumps({"url": page.url,
                        "http_errors": http_errors, "js_errors": js_errors,
                        "body_text": page.locator("body").inner_text()}, ensure_ascii=False, indent=2), encoding="utf-8")
                    raise
                prices = page.get_by_role("region", name=re.compile("Precios de catálogo", re.I))
                for price in ("4.300,00", "6.100,00", "4.200,00", "5.200,00", "6.200,00", "7.200,00"):
                    expect(prices).to_contain_text(price)
                simulation = page.get_by_role("heading", name=re.compile("Simulación económica preliminar", re.I)).locator("..")
                cylinder = page.get_by_label("Cilindro para la simulación")
                cylinder.select_option("40")
                expect(simulation.get_by_text("Total referencial 8.500,00 Bs")).to_be_visible()
                expect(simulation.get_by_text("Total referencial 10.300,00 Bs")).to_be_visible()
                manual = []
                for label, path, sha in samples:
                    page.locator("input[type=file]:not([capture])").set_input_files(str(path))
                    expect(page.get_by_alt_text(re.compile("Vista previa del vehículo", re.I))).to_be_visible()
                    page.get_by_role("button", name="VERIFICAR PRESUPUESTO").click()
                    expect(page.get_by_text(re.compile("Sugerencias a confirmar|Vehículo no reconocido", re.I))).to_be_visible(timeout=90000)
                    expect(page.get_by_role("button", name=re.compile(r".*\d+\.\d+ %"))).to_have_count(3)
                    if not api_results or api_results[-1]["status"] != 200:
                        raise AssertionError(f"Reconocimiento HTTP fallido: {label}")
                    body = api_results[-1].get("body", {})
                    pred = body.get("data") or body.get("prediction") or body.get("resultado") or body
                    score = pred.get("confidence") if isinstance(pred, dict) else None
                    if score is not None and not (0 <= float(score) <= 1):
                        raise AssertionError(f"Confianza fuera de [0,1] para {label}")
                    manual_label = "Toyota Corolla" if label == "__desconocido__" else label
                    model.select_option(label=manual_label)
                    expect(model.locator("option:checked")).to_have_text(manual_label)
                    manual.append({"expected_for_smoke": label, "sha256": sha,
                                   "suggested_model": ((pred.get("top") or [{}])[0].get("label")
                                                       if isinstance(pred, dict) else None),
                                   "individual_confidence": score,
                                   "manual_selection": manual_label,
                                   "unrecognized_example": label == "__desconocido__"})
                page.screenshot(path=str(evidence / f"{role}-diez-modelos.png"), full_page=True)
                if js_errors:
                    raise AssertionError(f"Errores JavaScript ({role}): {js_errors}")
                results.append({"role": role, "auth_mode": "test-JWT + /auth/me mock; backend routes real",
                                "db_port": db_port, "recognition_calls": len(manual),
                                "manual_choices": manual, "catalog_prices": True,
                                "referential_calculation": True, "quotes_written": 0,
                                "js_errors": js_errors})
                context.close()
        finally:
            browser.close()
    report = {"created": __import__("datetime").datetime.now().astimezone().isoformat(),
              "purpose": "functional smoke only; validation-set images are not an accuracy evaluation",
              "dataset_split": str(dataset.resolve()), "test_read": False,
              "result": results}
    (evidence / "resultado.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": "complete", "roles": len(results),
                      "recognition_calls": sum(r["recognition_calls"] for r in results),
                      "quotes_written": 0, "evidence": str(evidence)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--origin", default="http://localhost:5173")
    args = parser.parse_args()
    run(args.dataset, args.evidence, args.origin)

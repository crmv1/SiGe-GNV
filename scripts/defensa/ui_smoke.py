import json
import os
import pathlib
import re
from playwright.sync_api import sync_playwright


ROOT = pathlib.Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "docs" / "defensa-final-20261208" / "capturas"
EVIDENCE.mkdir(parents=True, exist_ok=True)


def main():
    username = os.environ.get("SIGE_WEB_USER", "")
    password = os.environ.get("SIGE_WEB_PASSWORD", "")
    if not username or not password:
        raise SystemExit("Faltan credenciales en variables temporales de entorno.")
    issues = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        )
        context = browser.new_context(viewport={"width": 1365, "height": 900})
        page = context.new_page()
        page.on("pageerror", lambda exc: issues.append({"kind": "pageerror", "text": str(exc)[:180]}))
        page.on("console", lambda msg: issues.append({"kind": "console_error", "text": msg.text[:180]}) if msg.type == "error" else None)
        page.on("response", lambda response: issues.append({"kind": "http_error", "status": response.status, "url": response.url.split("?")[0]}) if response.status >= 500 else None)
        page.goto("http://127.0.0.1:5174", wait_until="networkidle", timeout=30000)
        page.locator("#username").fill(username)
        page.locator("#password").fill(password)
        page.get_by_role("button", name="Ingresar").click()
        page.wait_for_timeout(900)
        page.wait_for_load_state("networkidle", timeout=20000)
        login_ok = page.get_by_role("button", name="Cerrar sesión").count() > 0
        page.screenshot(path=str(EVIDENCE / f"inicio-{username}.png"), full_page=True)
        headings = page.locator("h1,h2,h3").all_text_contents()
        buttons = page.locator("button").all_text_contents()
        links = page.locator("a").all_text_contents()
        cotizador = {"opened": False, "headings": [], "buttons": [], "visibleText": ""}
        if not login_ok:
            print(json.dumps({"login": "failed_or_rate_limited", "headings": headings,
                "buttons": buttons, "links": links, "issues": issues,
                "screenshot": str(EVIDENCE / f"inicio-{username}.png")}, ensure_ascii=True))
            browser.close()
            return
        try:
            page.get_by_role("button", name=re.compile("Cotizador IA", re.I)).click(timeout=5000)
            page.wait_for_timeout(400)
            cotizador["opened"] = True
            cotizador["headings"] = [x.strip() for x in page.locator("h1,h2,h3").all_text_contents() if x.strip()][:20]
            cotizador["buttons"] = [x.strip() for x in page.locator("button").all_text_contents() if x.strip()][:80]
            cotizador["visibleText"] = page.locator("body").inner_text()[:1200]
            page.screenshot(path=str(EVIDENCE / f"cotizador-{username}.png"), full_page=True)
        except Exception as exc:
            cotizador["error"] = str(exc)[:180]
        image_path = os.environ.get("SIGE_TEST_IMAGE", "")
        if cotizador["opened"] and image_path:
            case = re.sub(r"[^a-z0-9_-]", "-", os.environ.get("SIGE_TEST_CASE", "image" ).lower())[:40]
            page.locator('input[type="file"]').first.set_input_files(image_path)
            page.get_by_role("button", name=re.compile("VERIFICAR PRESUPUESTO", re.I)).click()
            page.wait_for_timeout(7000)
            text = page.locator("body").inner_text()
            rejected = "No hemos podido identificar este vehículo" in text
            accepted = "Sugerencias a confirmar" in text
            result = {
                "case": case,
                "upload": "ok",
                "classification": "rejected_manual_fallback" if rejected else ("suggested" if accepted else "no_result"),
                "confidenceVisible": "Confianza individual" in text,
                "manualSelectionVisible": "REALIZAR PRESUPUESTO MANUAL" in text,
                "retryVisible": "INTENTAR CON OTRA FOTOGRAFÍA" in text,
                "previewVisible": "Vista previa del vehículo" in text,
                "errors": issues,
            }
            cotizador["imageTest"] = result
            page.screenshot(path=str(EVIDENCE / f"reconocimiento-{username}-{case}.png"), full_page=True)
        print(json.dumps({
            "login": "authenticated dashboard" if login_ok else "failed_or_rate_limited",
            "headings": [x.strip() for x in headings if x.strip()][:20],
            "buttons": [x.strip() for x in buttons if x.strip()][:60],
            "links": [x.strip() for x in links if x.strip()][:60],
            "cotizador": cotizador,
            "issues": issues,
            "screenshot": str(EVIDENCE / f"inicio-{username}.png"),
        }, ensure_ascii=True))
        browser.close()


if __name__ == "__main__":
    main()

"""Registra un corte local verificable de la misión de defensa, sin secretos."""
import hashlib
import json
import os
import subprocess
import urllib.request
from datetime import datetime
from pathlib import Path


def read_json(path):
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


def http_json(url):
    try:
        with urllib.request.urlopen(url, timeout=4) as response:
            return {"status": response.status, "db_port": response.headers.get("X-DB-Puerto"),
                    "body": json.load(response)}
    except Exception as exc:
        return {"error": type(exc).__name__}


def task_state(name):
    try:
        result = subprocess.run(["schtasks.exe", "/Query", "/TN", name, "/FO", "LIST", "/V"],
                                capture_output=True, text=True, timeout=8)
        if result.returncode:
            return {"available": False, "code": result.returncode}
        lines = [line.strip() for line in result.stdout.splitlines()]
        status = next((line.split(":", 1)[1].strip() for line in lines
                       if line.lower().startswith(("status:", "estado:"))), None)
        last = next((line.split(":", 1)[1].strip() for line in lines
                     if "last result" in line.lower() or "resultado de la última ejecución" in line.lower()
                     or "resultado de última ejecución" in line.lower()), None)
        return {"available": True, "status": status, "last_result": last}
    except Exception as exc:
        return {"available": False, "error": type(exc).__name__}


def listener_pid(port):
    try:
        raw = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command",
            f"(Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty OwningProcess)"],
            text=True, timeout=8).strip()
        return int(raw) if raw.isdigit() else None
    except Exception:
        return None


def main():
    root = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
    state = root / "dataset-mision-10-20261207"
    repo = Path(__file__).resolve().parents[2]
    v10 = state / "siglip-classifiers-v10-fixed-c3"
    # Report the artifact actually selected by the running inference task.
    # The class-gate bundle keeps the frozen v10 SVC weights and adds only
    # validation-selected acceptance gates.
    deployed = v10 / "siglip-v10-class-gate-p980-far020.joblib"
    artifact = deployed if deployed.is_file() else v10 / "best-validation-candidate.joblib"
    v10_summary = read_json(v10 / "summary.json") or {}
    specialist = read_json(state / "siglip-specialist-v10-cluster-1509" / "summary.json") or {}
    e2e = read_json(state / "chrome-ten-models-v10-1525" / "resultado.json") or {}
    budget = read_json(state / "chrome-budget-history-1528" / "resultado.json") or {}
    try:
        import psutil
        mem = psutil.virtual_memory()
        memory = {"total_gib": round(mem.total / 1024**3, 2), "available_gib": round(mem.available / 1024**3, 2),
                  "used_percent": mem.percent}
    except Exception:
        memory = None
    gpu = None
    try:
        raw = subprocess.check_output(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total",
                                       "--format=csv,noheader,nounits"], text=True, timeout=5).strip().splitlines()[0]
        values = [int(v.strip()) for v in raw.split(",")]
        gpu = {"utilization_percent": values[0], "memory_used_mib": values[1], "memory_total_mib": values[2]}
    except Exception:
        pass
    inference = http_json("http://127.0.0.1:3188/health")
    backend = http_json("http://127.0.0.1:3100/api/health")
    worker_state = read_json(state / "siglip-inference-supervisor.json") or {}
    worker_pid = listener_pid(3188)
    staging = root / "opencode-staging" / "lotes"
    pending_lots = []
    if staging.is_dir():
        for lot in staging.iterdir():
            if not lot.is_dir():
                continue
            if (lot / "LISTOS_PARA_IMPORTAR").is_file():
                if not (root / "entrada" / f"opencode-{lot.name}").is_dir():
                    pending_lots.append(lot.name)
            elif (lot / "LISTOS_PARA_IMPORTAR.marker").is_file():
                try:
                    manifest = json.loads((lot / "ENTREGA.json").read_bytes())
                    missing = [name for name in manifest.get("entregas", [])
                               if not (root / "entregas-validadas" / name / "LISTOS_PARA_IMPORTAR").is_file()]
                    if missing:
                        pending_lots.append(lot.name)
                except (OSError, ValueError):
                    pending_lots.append(lot.name)
    kilo_path = state / "kilo-entrega-v2-audit-latest.json"
    sha = hashlib.sha256(artifact.read_bytes()).hexdigest() if artifact.is_file() else None
    inference_body = inference.get("body") or {}
    snapshot = {
        "at": datetime.now().astimezone().isoformat(), "objective": "integración funcional y reconocimiento; no cuota fija por clase",
        "inference_task": task_state("SIGE-GNV-Codex-Inferencia-Local"),
        "kilo_task": task_state("SIGE-GNV-Kilo-Worker"),
        "opencode_task": task_state("SIGE-GNV-OpenCode-Descargas"),
        "opencode_pending_lots": pending_lots,
        "opencode_last_publish": next(iter((root / "descargas-opencode.log").read_text(encoding="utf-8").splitlines()[::-1]), None)
            if (root / "descargas-opencode.log").is_file() else None,
        "kilo_audit_mtime": datetime.fromtimestamp(kilo_path.stat().st_mtime).astimezone().isoformat()
            if kilo_path.is_file() else None,
        "inference": {"http": inference, "worker_pid": worker_pid, "supervisor_pid": worker_state.get("supervisor_pid"),
                      "worker_state": worker_state.get("event"), "deadline": worker_state.get("deadline"),
                      "artifact_sha256": sha,
                      "health_hash_matches": inference_body.get("model_sha256") == sha if sha else False},
        "backend": backend, "memory": memory, "gpu": gpu,
        "v10_validation": {"accuracy": (v10_summary.get("selected") or {}).get("metrics", {}).get("accuracy"),
                           "macro_f1": (v10_summary.get("selected") or {}).get("metrics", {}).get("macro_f1"),
                           "coverage": (v10_summary.get("selected") or {}).get("metrics", {}).get("coverage"),
                           "accepted_precision": (v10_summary.get("selected") or {}).get("metrics", {}).get("accepted_precision"),
                           "test_read": v10_summary.get("test_read")},
        "specialist": {"summary_path": str(state / "siglip-specialist-v10-cluster-1509" / "summary.json"),
                       "best": (specialist.get("best_validation_variant") or {}).get("best", {}).get("metrics"),
                       "test_read": specialist.get("test_read")},
        "chrome_smoke": {"roles": len(e2e.get("result", [])),
                         "calls": sum(x.get("recognition_calls", 0) for x in e2e.get("result", [])),
                         "writes": sum(x.get("quotes_written", 0) for x in e2e.get("result", []))},
        "budget_e2e": budget,
    }
    log = root / "validacion-codex.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(snapshot, ensure_ascii=False) + "\n")
    snapshots = state / "checkpoints-defensa"
    snapshots.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    out = snapshots / f"checkpoint-{stamp}.json"
    temp = out.with_suffix(".json.tmp")
    temp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, out)
    print(json.dumps({"status": "recorded", "at": snapshot["at"], "snapshot": str(out),
                      "inference_ok": inference.get("status") == 200 and snapshot["inference"]["health_hash_matches"],
                      "api_db_port": backend.get("db_port")}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()

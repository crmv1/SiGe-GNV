"""Supervises sequential v11 training, validation-only calibration, freeze, holdout and crop research.

It starts no duplicate worker, resumes only from compatible epoch checkpoints,
and launches the independent evaluator only after a validation-only freeze exists.
"""
from __future__ import annotations

import json
import hashlib
import msvcrt
import os
import subprocess
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
LR_OUT = ROOT / "dataset-mision-10-20261207/siglip-partial-v11-lr3e6-20261207"
LR_SCRIPT = REPO / "scripts/cotizador/finetune_siglip_parcial_v11_lr3e6.py"
SAMPLER_OUT = ROOT / "dataset-mision-10-20261207/siglip-partial-v11-sampler-20261207"
SAMPLER_SCRIPT = REPO / "scripts/cotizador/finetune_siglip_parcial_v11_sampler.py"
CURATED_OUT = ROOT / "dataset-mision-10-20261207/siglip-partial-v11-opencode-v2-20261207"
CURATED_SCRIPT = REPO / "scripts/cotizador/finetune_siglip_v11_opencode_v2.py"
LAST2_OUT = ROOT / "dataset-mision-10-20261207/siglip-partial-v11-opencode-v2-last2-20261207"
LAST2_SCRIPT = REPO / "scripts/cotizador/finetune_siglip_v11_opencode_v2_last2.py"
CROP_OUT = ROOT / "dataset-mision-10-20261207/siglip-crop-v11-opencode-v2"
CROP_SCRIPT = REPO / "scripts/cotizador/experimentar_siglip_crops_v11.py"
CALIBRATE_SCRIPT = REPO / "scripts/cotizador/calibrar_aceptacion_v11_validation_only.py"
FREEZE_SCRIPT = REPO / "scripts/cotizador/congelar_v11_opencode_v2_validation_only.py"
EVALUATE_SCRIPT = REPO / "scripts/cotizador/evaluar_modelo_congelado_holdout_opencode.py"
FROZEN_OUT = ROOT / "dataset-mision-10-20261207/siglip-seleccion-validacion-congelado-20261207"
PYTHON = ROOT / "entornos/cu126/Scripts/python.exe"
LOG = ROOT / "dataset-mision-10-20261207/siglip-v11-supervisor.log"
MISSION_LOG = ROOT / "validacion-codex.log"
HEARTBEAT = ROOT / "dataset-mision-10-20261207/siglip-v11-heartbeat.json"
END = datetime.fromisoformat("2026-12-07T22:00:00-04:00").timestamp()


def emit(event: str, **fields) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    record = {"at": datetime.now().astimezone().isoformat(), "event": event, **fields}
    with LOG.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def worker_pids() -> list[int]:
    found = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            if proc.name().casefold() not in ("python.exe", "pythonw.exe"):
                continue
            command = " ".join(proc.info.get("cmdline") or []).casefold().replace("\\", "/")
            # The rate-controlled run has a suffixed filename.  Match the
            # complete family so the one-minute task cannot launch duplicate
            # wrappers while that worker is active.
            is_v11_worker = ("scripts/cotizador/finetune_siglip_parcial_v11" in command
                             or "scripts/cotizador/finetune_siglip_v11_opencode_v2.py" in command
                             or "scripts/cotizador/finetune_siglip_v11_opencode_v2_last2.py" in command
                             or "scripts/cotizador/experimentar_siglip_crops_v11.py" in command
                             or "scripts/cotizador/calibrar_aceptacion_v11_validation_only.py" in command
                             or "scripts/cotizador/congelar_v11_opencode_v2_validation_only.py" in command
                             or "scripts/cotizador/evaluar_modelo_congelado_holdout_opencode.py" in command)
            if is_v11_worker and ".py" in command:
                found.append(int(proc.info["pid"]))
        except (psutil.Error, OSError, TypeError, ValueError):
            continue
    return found


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def record_validated_epoch() -> None:
    out = target()[0]
    metrics_path = out / "metrics.json"
    checkpoint = out / "resume-checkpoint.pt"
    best = out / "best-validation-candidate.pt"
    if not (metrics_path.is_file() and checkpoint.is_file()):
        return
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    history = metrics.get("history") or []
    if not history:
        return
    epoch = int(history[-1]["epoch"])
    sidecar = out / "validation-artifact-sha.json"
    record = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else {"epochs": []}
    if any(int(item["epoch"]) == epoch for item in record["epochs"]):
        return
    row = {"epoch": epoch, "split_sha256": metrics.get("split_sha256"),
           "validation": history[-1]["val"], "resume_checkpoint_sha256": sha256(checkpoint),
           "best_candidate_sha256": sha256(best) if best.is_file() else None,
           "test_read": False, "recorded_at": datetime.now().astimezone().isoformat()}
    record["epochs"].append(row)
    temp = sidecar.with_suffix(".tmp")
    temp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, sidecar)
    emit("validation_sha_recorded", epoch=epoch, split_sha256=row["split_sha256"],
         resume_checkpoint_sha256=row["resume_checkpoint_sha256"],
         best_candidate_sha256=row["best_candidate_sha256"], test_read=False)


def target() -> tuple[Path, Path]:
    """Run one training/evaluation stage at a time; test is only read after freeze."""
    state_path = LR_OUT / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    if state.get("state") != "complete":
        return LR_OUT, LR_SCRIPT
    sampler_state_path = SAMPLER_OUT / "state.json"
    sampler_state = json.loads(sampler_state_path.read_text(encoding="utf-8")) if sampler_state_path.is_file() else {}
    if sampler_state.get("state") != "complete":
        return SAMPLER_OUT, SAMPLER_SCRIPT
    curated_state_path = CURATED_OUT / "state.json"
    curated_state = json.loads(curated_state_path.read_text(encoding="utf-8")) if curated_state_path.is_file() else {}
    if curated_state.get("state") != "complete":
        return CURATED_OUT, CURATED_SCRIPT
    if not (CURATED_OUT / "calibration-validation-only.json").is_file():
        return CURATED_OUT, CALIBRATE_SCRIPT
    last2_state_path = LAST2_OUT / "state.json"
    last2_state = json.loads(last2_state_path.read_text(encoding="utf-8")) if last2_state_path.is_file() else {}
    if last2_state.get("state") != "complete":
        return LAST2_OUT, LAST2_SCRIPT
    if not (LAST2_OUT / "calibration-validation-only.json").is_file():
        return LAST2_OUT, CALIBRATE_SCRIPT
    if not (FROZEN_OUT / "selection.json").is_file():
        return LAST2_OUT, FREEZE_SCRIPT
    if not (FROZEN_OUT / "independent-holdout-metrics.json").is_file():
        return FROZEN_OUT, EVALUATE_SCRIPT
    crop_state_path = CROP_OUT / "state.json"
    crop_state = json.loads(crop_state_path.read_text(encoding="utf-8")) if crop_state_path.is_file() else {}
    if crop_state.get("state") not in ("complete", "failed"):
        return CROP_OUT, CROP_SCRIPT
    return LAST2_OUT, LAST2_SCRIPT


def mission_heartbeat(out: Path, event: str, pids: list[int]) -> None:
    """Append a real status to the shared execution log at least every 5 min."""
    now = datetime.now().astimezone()
    prior = {}
    if HEARTBEAT.is_file():
        try:
            prior = json.loads(HEARTBEAT.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            prior = {}
    metrics_path = out / "metrics.json"
    metrics = {}
    if metrics_path.is_file():
        try:
            metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            metrics = {}
    history = metrics.get("history") or []
    latest = history[-1] if history else {}
    epoch = latest.get("epoch")
    val = latest.get("val") or {}
    val_summary = {key: val.get(key) for key in ("samples", "accuracy", "macro_f1", "coverage",
        "accepted_precision", "unknown_false_accept_rate") if key in val}
    try:
        age = now.timestamp() - float(prior.get("last_timestamp", 0))
    except (TypeError, ValueError):
        age = 999999
    if age < 300 and prior.get("output") == str(out) and prior.get("epoch") == epoch:
        return
    record = {"at": now.isoformat(), "event": event, "output": str(out), "active_pids": pids,
        "epoch": epoch, "validation": val_summary, "test_read": False,
        "ram_available_gib": round(psutil.virtual_memory().available / 1024**3, 2),
        "served_model_sha256": "bba0fa2bf5308d540e9d5ab1a18196ff6fff5f73717dc77fa73c4c16c38da7db",
        "human_decisions_modified": False}
    MISSION_LOG.parent.mkdir(parents=True, exist_ok=True)
    with MISSION_LOG.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    HEARTBEAT.write_text(json.dumps({"last_timestamp": now.timestamp(), "output": str(out), "epoch": epoch},
        ensure_ascii=False, indent=2), encoding="utf-8")


def run() -> int:
    lock_path = ROOT / "dataset-mision-10-20261207/siglip-v11-supervisor.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as guard:
        if guard.seek(0, os.SEEK_END) == 0:
            guard.write(b"0"); guard.flush()
        guard.seek(0)
        try:
            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return 0
        try:
            out, script = target()
            state_path = out / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
            pids = worker_pids()
            if pids:
                record_validated_epoch()
                mission_heartbeat(out, "v11_worker_active", pids)
                emit("worker_active", pids=pids, state=state.get("state"),
                     ram_available_gib=round(psutil.virtual_memory().available / 1024**3, 2))
                return 0
            if datetime.now().astimezone().timestamp() >= END:
                emit("deadline_reached_no_launch", prior_state=state.get("state"))
                return 0
            postprocess = script in (CALIBRATE_SCRIPT, FREEZE_SCRIPT, EVALUATE_SCRIPT)
            if state.get("state") == "complete" and not postprocess:
                mission_heartbeat(out, "candidate_complete_no_relaunch", pids)
                emit("candidate_complete_no_relaunch", prior_state=state.get("state"))
                return 0
            checkpoint = out / "resume-checkpoint.pt"
            if out == LR_OUT and not checkpoint.is_file():
                emit("wait_no_compatible_checkpoint", prior_state=state.get("state"),
                     checkpoint=str(checkpoint))
                return 0
            if out in (SAMPLER_OUT, CURATED_OUT, LAST2_OUT) and out.exists() and not checkpoint.is_file():
                allowed_fresh_shell = {"run.log", "run.err.log"}
                present = {p.name for p in out.iterdir()}
                if state_path.exists() or present - allowed_fresh_shell:
                    emit("wait_no_sampler_checkpoint_after_failed_fresh_start", prior_state=state.get("state"),
                         output=str(out), files=sorted(present))
                    return 0
            if psutil.virtual_memory().available < int(1.5 * 1024**3):
                emit("wait_low_ram", ram_available_gib=round(psutil.virtual_memory().available / 1024**3, 2))
                return 0
            if not PYTHON.is_file() or not script.is_file():
                emit("blocked_missing_runtime_or_script", python_exists=PYTHON.is_file(), script_exists=script.is_file())
                return 2
            out.mkdir(parents=True, exist_ok=True)
            out_log = out / "run.log"
            err_log = out / "run.err.log"
            command = [str(PYTHON), "-u", str(script)]
            if script == CALIBRATE_SCRIPT:
                command.extend(["--run-dir", str(out)])
            resume_requested = checkpoint.is_file() and script in (LR_SCRIPT, SAMPLER_SCRIPT, CURATED_SCRIPT, LAST2_SCRIPT)
            if resume_requested:
                command.append("--resume")
            with out_log.open("ab") as stdout, err_log.open("ab") as stderr:
                proc = subprocess.Popen(command, cwd=REPO,
                    stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                    creationflags=subprocess.CREATE_NO_WINDOW)
            emit("worker_started_or_resumed", pid=proc.pid, script=str(script), output=str(out),
                 resume=resume_requested, checkpoint=str(checkpoint))
            mission_heartbeat(out, "v11_worker_started_or_resumed", [proc.pid])
            return 0
        finally:
            guard.seek(0)
            try:
                msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(run())

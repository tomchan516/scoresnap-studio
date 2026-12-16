"""FastAPI server for Sheet-to-Music Studio."""

from __future__ import annotations

import json
import shutil
import socket
import threading
import time
import uuid
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.music_processor import (
    NoteEvent,
    ScoreSummary,
    dicts_to_notes,
    export_midi_from_notes,
    notes_to_dicts,
    parse_musicxml,
    rebuild_musicxml_from_notes,
)
from app.omr_engine import run_omr
from app.preprocessor import PreprocessMode, preprocess_sheet_image
from app.score_cleaner import AccidentalMode, KEY_FIFTHS_LABELS, clean_musicxml
from app.synthesizer import INSTRUMENT_CATALOG, render_audio_files


BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"


def _resolve_jobs_dir() -> Path:
    candidates = [BASE_DIR / "data" / "jobs", Path("/tmp/scoresnap_jobs")]
    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return cand
        except OSError:
            continue
    return Path("/tmp/scoresnap_jobs")


JOBS_DIR = _resolve_jobs_dir()

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".pdf"}

app = FastAPI(title="Sheet-to-Music Studio", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class RenderRequest(BaseModel):
    tempo_bpm: float = Field(default=100.0, ge=25.0, le=280.0)
    transpose: int = Field(default=0, ge=-24, le=24)
    instrument: str = Field(default="piano")
    reverb: bool = Field(default=True)
    accidental_mode: str = Field(default="smart")
    key_fifths_override: int | None = Field(default=None, ge=-7, le=7)
    notes: list[dict[str, Any]] | None = None
    notes_edited: bool = False


# In-memory job registry (also persisted to job.json on disk)
_jobs_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}


def _save_job(job_id: str, data: dict[str, Any]) -> None:
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    with _jobs_lock:
        _jobs[job_id] = data
    (job_dir / "job.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


def _load_job(job_id: str) -> dict[str, Any] | None:
    with _jobs_lock:
        if job_id in _jobs:
            return _jobs[job_id]
    job_file = JOBS_DIR / job_id / "job.json"
    if job_file.exists():
        try:
            data = json.loads(job_file.read_text(encoding="utf-8"))
            with _jobs_lock:
                _jobs[job_id] = data
            return data
        except Exception:
            return None
    return None


def _update_job(job_id: str, **updates: Any) -> dict[str, Any]:
    job = _load_job(job_id) or {"id": job_id}
    job.update(updates)
    job["updated_at"] = time.time()
    _save_job(job_id, job)
    return job


def _build_asset_urls(job_id: str, rev: int, has_teaser: bool, has_mp3: bool, has_preview_img: bool) -> dict[str, str | None]:
    base = f"/api/jobs/{job_id}/files"
    return {
        "original_image": f"{base}/original.png?v={rev}" if has_preview_img else None,
        "preprocessed_image": f"{base}/preprocessed.png?v={rev}" if has_preview_img else None,
        "teaser_image": f"{base}/teaser.png?v={rev}" if has_teaser else None,
        "musicxml": f"{base}/score.musicxml?v={rev}",
        "midi": f"{base}/output.mid?v={rev}",
        "wav": f"{base}/output.wav?v={rev}",
        "mp3": f"{base}/output.mp3?v={rev}" if has_mp3 else None,
    }


def _process_scan_job(
    job_id: str,
    raw_paths: list[Path],
    preprocess_mode: PreprocessMode,
    accidental_mode: AccidentalMode,
    tempo_bpm: float,
    instrument_name: str,
    reverb: bool,
) -> None:
    job_dir = JOBS_DIR / job_id
    try:
        _update_job(job_id, status="processing", progress=8, stage="Preparing & enhancing sheet music photo...")

        omr_inputs: list[Path] = []
        preprocess_reports: list[dict[str, Any]] = []
        first_preview_saved = False

        for idx, raw_path in enumerate(raw_paths):
            ext = raw_path.suffix.lower()
            if ext == ".pdf":
                omr_inputs.append(raw_path)
                # Also render page 1 preview via pypdfium2 if available
                if not first_preview_saved:
                    try:
                        import pypdfium2 as pdfium

                        pdf = pdfium.PdfDocument(str(raw_path))
                        if len(pdf) > 0:
                            bitmap = pdf[0].render(scale=2.0)
                            pil_img = bitmap.to_pil()
                            pil_img.save(str(job_dir / "original.png"))
                            pil_img.save(str(job_dir / "preprocessed.png"))
                            first_preview_saved = True
                        pdf.close()
                    except Exception:
                        pass
            else:
                out_pre = job_dir / f"page_{idx + 1}_pre.png"
                report = preprocess_sheet_image(raw_path, out_pre, mode=preprocess_mode)
                preprocess_reports.append(asdict(report))
                omr_inputs.append(out_pre)

                if not first_preview_saved:
                    # Save EXIF-corrected original for clean side-by-side comparison
                    orig_preview = job_dir / "original.png"
                    preprocess_sheet_image(raw_path, orig_preview, mode="none")
                    shutil.copyfile(out_pre, job_dir / "preprocessed.png")
                    first_preview_saved = True

        def on_progress(pct: int, msg: str) -> None:
            _update_job(job_id, progress=pct, stage=msg)

        omr_res = run_omr(
            input_paths=omr_inputs,
            output_dir=job_dir,
            tempo_bpm=int(round(tempo_bpm)),
            detect_title=False,
            progress_cb=on_progress,
        )

        has_teaser = False
        if omr_res.teaser_paths:
            shutil.copyfile(omr_res.teaser_paths[0], job_dir / "teaser.png")
            has_teaser = True

        # Keep a backup of the raw recognized MusicXML so live filter/key toggles are instant
        raw_xml_path = job_dir / "original.musicxml"
        shutil.copyfile(omr_res.musicxml_path, raw_xml_path)

        _update_job(job_id, progress=86, stage="Cleaning clef octaves & accidental artifacts...")
        clean_rep = clean_musicxml(
            input_xml_path=raw_xml_path,
            output_xml_path=job_dir / "score.musicxml",
            accidental_mode=accidental_mode,
            key_fifths_override=None,
            fix_clef_flips=True,
        )

        _update_job(job_id, progress=88, stage="Parsing MusicXML & generating MIDI...")
        summary, notes = parse_musicxml(job_dir / "score.musicxml", default_bpm=tempo_bpm)

        midi_path = job_dir / "output.mid"
        export_midi_from_notes(
            notes=notes,
            output_midi_path=midi_path,
            tempo_bpm=summary.tempo_bpm,
            transpose=0,
            instrument_name=instrument_name,
            time_signature=summary.time_signature,
        )

        _update_job(job_id, progress=93, stage=f"Synthesizing studio audio ({instrument_name.replace('_', ' ')})...")
        wav_path, mp3_path, duration_sec = render_audio_files(
            notes=notes,
            output_wav_path=job_dir / "output.wav",
            output_mp3_path=job_dir / "output.mp3",
            tempo_bpm=summary.tempo_bpm,
            transpose=0,
            instrument_name=instrument_name,
            reverb=reverb,
        )
        summary.duration_sec = duration_sec

        rev = 1
        _update_job(
            job_id,
            status="completed",
            progress=100,
            stage="Complete! Ready to play & export.",
            revision=rev,
            summary=asdict(summary),
            notes=notes_to_dicts(notes),
            preprocess_reports=preprocess_reports,
            clean_report=asdict(clean_rep),
            staves_detected=omr_res.staves_detected,
            settings={
                "tempo_bpm": summary.tempo_bpm,
                "transpose": 0,
                "instrument": instrument_name,
                "reverb": reverb,
                "preprocess_mode": preprocess_mode,
                "accidental_mode": accidental_mode,
                "key_fifths_override": None,
            },
            has_teaser=has_teaser,
            has_mp3=mp3_path is not None,
            has_preview_img=first_preview_saved,
            assets=_build_asset_urls(job_id, rev, has_teaser, mp3_path is not None, first_preview_saved),
        )
    except Exception as exc:
        _update_job(
            job_id,
            status="failed",
            progress=100,
            stage="Recognition failed",
            error=str(exc),
        )


def _get_lan_ip() -> str:
    """Best-effort local Wi-Fi/LAN IPv4 address so phones on the same network can connect."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    return "127.0.0.1"


def _make_qr_svg(url: str) -> str | None:
    try:
        import segno

        qr = segno.make(url, error="m")
        buf = BytesIO()
        qr.save(buf, kind="svg", scale=6, border=2, dark="#111111", light="#ffffff", xmldecl=False)
        return buf.getvalue().decode("utf-8")
    except Exception:
        return None


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": "1.1.0",
        "engine": "homr (local deep-learning OMR)",
        "ffmpeg_available": shutil.which("ffmpeg") is not None,
        "instruments": len(INSTRUMENT_CATALOG),
    }


@app.get("/api/connect-info")
def connect_info(request: Request) -> dict[str, Any]:
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").strip()
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    hostname = host.split(":")[0].lower() if host else ""

    # If hosted publicly (e.g. Hugging Face Spaces, Render, Railway), encode the public URL directly
    if hostname and hostname not in ("localhost", "127.0.0.1", "0.0.0.0"):
        public_url = f"{proto}://{host}"
        return {
            "lan_ip": hostname,
            "port": request.url.port or (443 if proto == "https" else 80),
            "lan_url": public_url,
            "is_public": True,
            "qr_svg": _make_qr_svg(public_url),
        }

    lan_ip = _get_lan_ip()
    port = request.url.port or (443 if proto == "https" else 8000)
    default_port = (proto == "http" and port == 80) or (proto == "https" and port == 443)
    lan_url = f"{proto}://{lan_ip}" if default_port else f"{proto}://{lan_ip}:{port}"
    return {
        "lan_ip": lan_ip,
        "port": port,
        "lan_url": lan_url,
        "is_public": False,
        "qr_svg": _make_qr_svg(lan_url),
    }


@app.get("/api/jobs")
def list_jobs(limit: int = Query(default=30, ge=1, le=100)) -> dict[str, Any]:
    """List recent saved scan jobs (newest first) for the Studio Library / History tab."""
    items: list[dict[str, Any]] = []
    if JOBS_DIR.exists():
        for job_dir in JOBS_DIR.iterdir():
            if not job_dir.is_dir():
                continue
            job_file = job_dir / "job.json"
            if not job_file.exists():
                continue
            try:
                data = json.loads(job_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            summary = data.get("summary") or {}
            assets = data.get("assets") or {}
            items.append(
                {
                    "id": data.get("id", job_dir.name),
                    "status": data.get("status", "unknown"),
                    "created_at": data.get("created_at", 0),
                    "updated_at": data.get("updated_at", 0),
                    "title": summary.get("title", "Scanned Sheet Music"),
                    "key_signature": summary.get("key_signature"),
                    "time_signature": summary.get("time_signature"),
                    "tempo_bpm": summary.get("tempo_bpm"),
                    "notes_count": summary.get("notes_count", 0),
                    "measures_count": summary.get("measures_count", 0),
                    "duration_sec": summary.get("duration_sec", 0),
                    "instrument": (data.get("settings") or {}).get("instrument", "piano"),
                    "thumbnail": assets.get("original_image"),
                }
            )
    items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
    return {"jobs": items[:limit]}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str) -> dict[str, Any]:
    job_dir = JOBS_DIR / job_id
    with _jobs_lock:
        _jobs.pop(job_id, None)
    if job_dir.exists() and job_dir.is_dir():
        shutil.rmtree(job_dir, ignore_errors=True)
        return {"deleted": True, "id": job_id}
    raise HTTPException(status_code=404, detail="Job not found.")


@app.get("/api/instruments")
def list_instruments() -> dict[str, Any]:
    return {"instruments": INSTRUMENT_CATALOG}


@app.post("/api/scan")
async def create_scan(
    files: list[UploadFile] = File(...),
    preprocess_mode: str = Form("auto_photo"),
    accidental_mode: str = Form("smart"),
    tempo_bpm: float = Form(100.0),
    instrument: str = Form("piano"),
    reverb: bool = Form(True),
) -> JSONResponse:
    if not files:
        raise HTTPException(status_code=400, detail="Please upload at least one sheet music photo or PDF.")

    mode: PreprocessMode = preprocess_mode if preprocess_mode in ("auto_photo", "clean_scan", "none") else "auto_photo"
    acc_mode: AccidentalMode = accidental_mode if accidental_mode in ("smart", "strict_key", "raw") else "smart"
    tempo_val = max(25.0, min(280.0, float(tempo_bpm)))

    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    raw_paths: list[Path] = []
    for idx, up in enumerate(files):
        orig_name = up.filename or f"sheet_{idx + 1}.png"
        ext = Path(orig_name).suffix.lower() or ".png"
        if ext not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type '{ext}'. Please upload JPG, PNG, WEBP, or PDF.",
            )
        dest = job_dir / f"upload_{idx + 1}{ext}"
        content = await up.read()
        if not content:
            raise HTTPException(status_code=400, detail=f"Uploaded file '{orig_name}' is empty.")
        dest.write_bytes(content)
        raw_paths.append(dest)

    initial_job = {
        "id": job_id,
        "status": "queued",
        "progress": 2,
        "stage": "Queued for recognition...",
        "created_at": time.time(),
        "updated_at": time.time(),
        "page_count": len(raw_paths),
        "error": None,
    }
    _save_job(job_id, initial_job)

    worker = threading.Thread(
        target=_process_scan_job,
        args=(job_id, raw_paths, mode, acc_mode, tempo_val, instrument, reverb),
        daemon=True,
    )
    worker.start()

    return JSONResponse({"job_id": job_id, "status": "queued"})


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    job = _load_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


@app.post("/api/jobs/{job_id}/render")
def rerender_job(job_id: str, req: RenderRequest) -> dict[str, Any]:
    """Instantly re-render MIDI, WAV, MP3, and MusicXML with updated Studio settings/edits."""
    job = _load_job(job_id)
    if not job or job.get("status") != "completed":
        raise HTTPException(status_code=400, detail="Job is not completed yet.")

    job_dir = JOBS_DIR / job_id
    prev_settings = job.get("settings", {})
    acc_mode: AccidentalMode = (
        req.accidental_mode if req.accidental_mode in ("smart", "strict_key", "raw") else "smart"
    )
    key_override = req.key_fifths_override

    filter_changed = (
        acc_mode != prev_settings.get("accidental_mode", "smart")
        or key_override != prev_settings.get("key_fifths_override", None)
    )

    clean_report_dict = job.get("clean_report")
    summary_dict = dict(job.get("summary", {}))
    raw_xml_path = job_dir / "original.musicxml"
    score_xml_path = job_dir / "score.musicxml"

    # If accidental filter or key override changed (and user didn't supply manual piano-roll edits),
    # re-clean directly from original.musicxml and re-parse notes cleanly!
    if filter_changed and not req.notes_edited and raw_xml_path.exists():
        clean_rep = clean_musicxml(
            input_xml_path=raw_xml_path,
            output_xml_path=score_xml_path,
            accidental_mode=acc_mode,
            key_fifths_override=key_override,
            fix_clef_flips=True,
        )
        clean_report_dict = asdict(clean_rep)
        parsed_summary, notes = parse_musicxml(score_xml_path, default_bpm=req.tempo_bpm)
        summary_dict = asdict(parsed_summary)
    else:
        raw_notes = req.notes if req.notes is not None else job.get("notes", [])
        notes = dicts_to_notes(raw_notes)

    time_sig = summary_dict.get("time_signature", "4/4")
    title = summary_dict.get("title", "Scanned Sheet Music")

    # If user edited notes or transposed, rebuild score.musicxml so sheet view & XML download match
    if req.notes_edited or req.transpose != 0:
        rebuild_musicxml_from_notes(
            notes=notes,
            output_xml_path=score_xml_path,
            title=title,
            tempo_bpm=req.tempo_bpm,
            transpose=req.transpose,
            time_signature=time_sig,
        )

    export_midi_from_notes(
        notes=notes,
        output_midi_path=job_dir / "output.mid",
        tempo_bpm=req.tempo_bpm,
        transpose=req.transpose,
        instrument_name=req.instrument,
        time_signature=time_sig,
    )

    _, mp3_path, duration_sec = render_audio_files(
        notes=notes,
        output_wav_path=job_dir / "output.wav",
        output_mp3_path=job_dir / "output.mp3",
        tempo_bpm=req.tempo_bpm,
        transpose=req.transpose,
        instrument_name=req.instrument,
        reverb=req.reverb,
    )

    total_beats = max((n.onset_beats + n.duration_beats for n in notes), default=4.0)
    summary_dict["tempo_bpm"] = round(req.tempo_bpm, 1)
    summary_dict["notes_count"] = len(notes)
    summary_dict["total_beats"] = round(total_beats, 3)
    summary_dict["duration_sec"] = duration_sec

    rev = int(job.get("revision", 1)) + 1
    has_teaser = bool(job.get("has_teaser", False))
    has_preview_img = bool(job.get("has_preview_img", False))
    has_mp3 = mp3_path is not None

    updated = _update_job(
        job_id,
        revision=rev,
        summary=summary_dict,
        clean_report=clean_report_dict,
        notes=notes_to_dicts(notes),
        settings={
            "tempo_bpm": req.tempo_bpm,
            "transpose": req.transpose,
            "instrument": req.instrument,
            "reverb": req.reverb,
            "preprocess_mode": prev_settings.get("preprocess_mode", "auto_photo"),
            "accidental_mode": acc_mode,
            "key_fifths_override": key_override,
        },
        has_mp3=has_mp3,
        assets=_build_asset_urls(job_id, rev, has_teaser, has_mp3, has_preview_img),
    )
    return updated


@app.get("/api/jobs/{job_id}/files/{filename}")
def get_job_file(
    job_id: str,
    filename: str,
    download: int = Query(default=0),
) -> FileResponse:
    allowed_files = {
        "original.png": ("image/png", "sheet-original.png"),
        "preprocessed.png": ("image/png", "sheet-enhanced.png"),
        "teaser.png": ("image/png", "sheet-detected-staves.png"),
        "score.musicxml": ("application/vnd.recordare.musicxml+xml", "sheet-music.musicxml"),
        "output.mid": ("audio/midi", "sheet-music.mid"),
        "output.wav": ("audio/wav", "sheet-music.wav"),
        "output.mp3": ("audio/mpeg", "sheet-music.mp3"),
    }
    if filename not in allowed_files:
        raise HTTPException(status_code=404, detail="Unknown file requested.")

    file_path = JOBS_DIR / job_id / filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Requested file does not exist.")

    media_type, dl_name = allowed_files[filename]
    headers = {"Cache-Control": "no-store"}
    if download:
        return FileResponse(str(file_path), media_type=media_type, filename=dl_name, headers=headers)
    return FileResponse(str(file_path), media_type=media_type, headers=headers)


# Dedicated PWA routes with proper headers
@app.get("/sw.js")
def service_worker() -> FileResponse:
    sw_path = STATIC_DIR / "sw.js"
    if not sw_path.exists():
        raise HTTPException(status_code=404, detail="Service worker not found.")
    return FileResponse(
        str(sw_path),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/manifest.json")
def web_manifest() -> FileResponse:
    m_path = STATIC_DIR / "manifest.json"
    if not m_path.exists():
        raise HTTPException(status_code=404, detail="Manifest not found.")
    return FileResponse(str(m_path), media_type="application/manifest+json")


# Mount static web studio frontend at root
if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")

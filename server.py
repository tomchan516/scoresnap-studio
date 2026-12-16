"""Entrypoint for Hugging Face Spaces (Free ZeroGPU Gradio SDK) and standalone hosting.

- Serves the full ScoreSnap Studio Web App & PWA at `/`
- Serves a companion Gradio quick-converter powered by `@spaces.GPU` at `/gradio`
  (satisfying Hugging Face ZeroGPU's startup requirement cleanly with real OMR)
- Downloads local homr ONNX checkpoints on first boot if missing
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

# Disable Gradio's Node.js SSR sidecar so it does not claim port 7860 before Uvicorn binds
os.environ["GRADIO_SSR_MODE"] = "False"

import uvicorn
from fastapi.staticfiles import StaticFiles

try:
    import spaces  # Available on Hugging Face ZeroGPU Spaces
except ImportError:
    class _FallbackSpaces:
        @staticmethod
        def GPU(duration: int = 90):
            return lambda fn: fn

    spaces = _FallbackSpaces()

try:
    import gradio as gr
except ImportError:
    gr = None

from app.main import STATIC_DIR, app as fastapi_app
from app.music_processor import export_midi_from_notes, parse_musicxml
from app.omr_engine import run_omr
from app.preprocessor import preprocess_sheet_image
from app.score_cleaner import clean_musicxml
from app.synthesizer import render_audio_files


def ensure_omr_models() -> None:
    """Download local ONNX OMR checkpoints once if not already present."""
    try:
        from homr.main import download_weights

        download_weights(segnet_use_gpu=False, transformer_use_gpu=False, coreml_encoder=False)
    except Exception as exc:
        print(f"[ScoreSnap] Warning: could not pre-download homr weights at startup: {exc}", flush=True)


@spaces.GPU(duration=90)
def recognize_sheet_music_gpu(
    image_path: str,
    preprocess_mode: str = "auto_photo",
    accidental_mode: str = "smart",
    instrument_name: str = "piano",
    tempo_bpm: float = 100.0,
):
    """Run full sheet-music photo -> audio & MIDI pipeline (ZeroGPU-compatible)."""
    if not image_path:
        raise ValueError("Please upload a sheet music photo.")

    work_dir = Path(tempfile.mkdtemp(prefix="scoresnap_gr_"))
    pre_path = work_dir / "pre.png"
    preprocess_sheet_image(Path(image_path), pre_path, mode=preprocess_mode)

    omr_res = run_omr([pre_path], work_dir, tempo_bpm=int(round(tempo_bpm)))
    cleaned_xml = work_dir / "cleaned.musicxml"
    clean_rep = clean_musicxml(
        omr_res.musicxml_path,
        cleaned_xml,
        accidental_mode=accidental_mode,
        fix_clef_flips=True,
    )
    summary, notes = parse_musicxml(cleaned_xml, default_bpm=float(tempo_bpm))

    midi_path = work_dir / "sheet-music.mid"
    export_midi_from_notes(
        notes,
        midi_path,
        tempo_bpm=summary.tempo_bpm,
        instrument_name=instrument_name,
        time_signature=summary.time_signature,
    )
    wav_path, mp3_path, _ = render_audio_files(
        notes,
        work_dir / "sheet-music.wav",
        work_dir / "sheet-music.mp3",
        tempo_bpm=summary.tempo_bpm,
        instrument_name=instrument_name,
        reverb=True,
    )
    audio_out = str(mp3_path or wav_path)
    info = (
        f"Key: {summary.key_signature} | Time: {summary.time_signature} | "
        f"Measures: {summary.measures_count} | Notes: {summary.notes_count} | "
        f"Cleaned accidentals: {clean_rep.accidentals_cleaned}"
    )
    return audio_out, str(midi_path), str(cleaned_xml), info


def _mount_gradio_companion() -> None:
    """Mount the Gradio ZeroGPU companion at /gradio while keeping Studio PWA at /."""
    if gr is None:
        return

    with gr.Blocks(title="ScoreSnap Studio — Quick Converter") as demo:
        gr.Markdown(
            "# ScoreSnap Studio (Gradio Quick Converter)\n"
            "For the full interactive Studio (live camera, side-by-side sheet notation, "
            "Piano Roll note editor, and mobile PWA), open the **[Full Studio at `/`](/)**."
        )
        with gr.Row():
            img_in = gr.Image(type="filepath", label="Sheet Music Photo")
            with gr.Column():
                pre_mode = gr.Dropdown(
                    ["auto_photo", "clean_scan", "none"],
                    value="auto_photo",
                    label="Photo Enhancement",
                )
                acc_mode = gr.Dropdown(
                    ["smart", "strict_key", "raw"],
                    value="smart",
                    label="Accidental Cleanup",
                )
                inst = gr.Dropdown(
                    ["piano", "electric_piano", "strings", "guitar", "flute", "organ", "harpsichord"],
                    value="piano",
                    label="Instrument",
                )
                bpm = gr.Slider(40, 200, value=100, step=1, label="Tempo (BPM)")
                run_btn = gr.Button("Recognize & Synthesize", variant="primary")
        audio_out = gr.Audio(label="Generated Music", type="filepath")
        with gr.Row():
            midi_out = gr.File(label="MIDI (.mid)")
            xml_out = gr.File(label="MusicXML (.musicxml)")
        status_out = gr.Textbox(label="Recognition Summary")

        run_btn.click(
            fn=recognize_sheet_music_gpu,
            inputs=[img_in, pre_mode, acc_mode, inst, bpm],
            outputs=[audio_out, midi_out, xml_out, status_out],
        )

    # Temporarily remove the catch-all "/" StaticFiles route so "/gradio" matches before "/"
    fastapi_app.router.routes = [
        r for r in fastapi_app.router.routes if getattr(r, "name", None) != "static"
    ]
    gr.mount_gradio_app(fastapi_app, demo, path="/gradio", ssr_mode=False)
    if STATIC_DIR.exists():
        fastapi_app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")


def main() -> None:
    ensure_omr_models()
    _mount_gradio_companion()
    host = os.environ.get("GRADIO_SERVER_NAME") or "0.0.0.0"
    port = int(os.environ.get("GRADIO_SERVER_PORT") or os.environ.get("PORT") or "7860")
    print(f"[ScoreSnap] Starting server on {host}:{port} (GRADIO_SERVER_PORT={os.environ.get('GRADIO_SERVER_PORT')}, PORT={os.environ.get('PORT')})", flush=True)
    uvicorn.run(
        fastapi_app,
        host=host,
        port=port,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()

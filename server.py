"""Entrypoint for Hugging Face Spaces (Free Gradio SDK) and standalone Python hosting.

Downloads homr ONNX weights on first boot (if missing) and serves the full
ScoreSnap Studio FastAPI + PWA web application on port 7860.
"""

from __future__ import annotations

import os
import uvicorn


def ensure_omr_models() -> None:
    """Download local ONNX OMR checkpoints once if not already present."""
    try:
        from homr.main import download_weights

        download_weights(segnet_use_gpu=False, transformer_use_gpu=False, coreml_encoder=False)
    except Exception as exc:
        print(f"[ScoreSnap] Warning: could not pre-download homr weights at startup: {exc}", flush=True)


def main() -> None:
    ensure_omr_models()
    port = int(os.environ.get("PORT", "7860"))
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=port,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()

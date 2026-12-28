#!/usr/bin/env python3
"""主力机轻量 HTTP OCR 服务端（把 5500U 游戏机的 CPU OCR 卸载到主力机桌面 CPU）。

启动示例（主力机）:
    python scripts/ocr_server.py --host 0.0.0.0 --port 8771

游戏机启用（环境变量）:
    set CWAGENT_OCR_REMOTE_URL=http://192.168.124.38:8771
"""

from __future__ import annotations

import argparse
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
from PIL import Image


def _disable_ort_spinning() -> None:
    """关闭 onnxruntime 线程自旋等待，避免在大小核/高并发 CPU 上触发屏障空转。"""
    try:
        import onnxruntime as ort
    except Exception:
        return
    if getattr(ort.SessionOptions, "_cw_nospin_patched", False):
        return
    orig_so = ort.SessionOptions

    def _patched_so(*args, **kwargs):
        so = orig_so(*args, **kwargs)
        so.add_session_config_entry("session.intra_op.allow_spinning", "0")
        so.add_session_config_entry("session.inter_op.allow_spinning", "0")
        return so

    _patched_so._cw_nospin_patched = True  # type: ignore[attr-defined]
    ort.SessionOptions = _patched_so


def _build_engine():
    _disable_ort_spinning()
    try:
        from rapidocr import EngineType, LangDet, LangRec, ModelType, OCRVersion, RapidOCR

        return RapidOCR(
            params={
                "Det.engine_type": EngineType.ONNXRUNTIME,
                "Det.lang_type": LangDet.CH,
                "Det.model_type": ModelType.MOBILE,
                "Det.ocr_version": OCRVersion.PPOCRV5,
                "Rec.engine_type": EngineType.ONNXRUNTIME,
                "Rec.lang_type": LangRec.CH,
                "Rec.model_type": ModelType.MOBILE,
                "Rec.ocr_version": OCRVersion.PPOCRV5,
                "Global.use_cls": False,
            }
        ), "rapidocr-cpu-v5"
    except Exception:
        from rapidocr_onnxruntime import RapidOCR

        return RapidOCR(), "rapidocr-onnxruntime-cpu"


class _State:
    def __init__(self):
        self.engine, self.backend = _build_engine()
        self.lock = threading.Lock()
        self.calls = 0
        self.total_ms = 0.0


def _run_ocr(state: _State, img: Image.Image, *, min_score: float, use_det: bool, max_side: int = 1920) -> dict:
    rgb = img.convert("RGB")
    orig_w, orig_h = rgb.size
    if max_side > 0 and use_det and max(orig_w, orig_h) > max_side:
        scale = max_side / float(max(orig_w, orig_h))
        rgb = rgb.resize((max(1, int(orig_w * scale)), max(1, int(orig_h * scale))), Image.BILINEAR)
    W, H = rgb.size
    arr = np.array(rgb)
    t0 = time.perf_counter()
    with state.lock:
        if state.backend == "rapidocr-cpu-v5":
            res = state.engine(arr, use_det=use_det, use_cls=False, use_rec=True)
            boxes_raw = getattr(res, "boxes", None)
            txts = getattr(res, "txts", None) or []
            scores = getattr(res, "scores", None) or []
        else:
            raw, _ = state.engine(arr, use_det=use_det, use_cls=False, use_rec=True)
            if not use_det:
                boxes_raw = None
                txts = [r[0] for r in (raw or [])]
                scores = [r[1] for r in (raw or [])]
            else:
                boxes_raw = [r[0] for r in (raw or [])] if raw else None
                txts = [r[1] for r in (raw or [])]
                scores = [r[2] for r in (raw or [])]
    ms = (time.perf_counter() - t0) * 1000.0
    state.calls += 1
    state.total_ms += ms
    size_tag = f"{orig_w}x{orig_h}->{W}x{H}" if (W, H) != (orig_w, orig_h) else f"{W}x{H}"
    print(f"[ocr] {size_tag} det={int(use_det)} n={len(txts)} ms={ms:.1f}", flush=True)

    if not use_det:
        text = "".join(t for t, s in zip(txts, scores) if float(s) >= min_score).strip()
        return {"text": text, "ms": round(ms, 1)}

    out = []
    if boxes_raw is not None:
        for pts, txt, score in zip(boxes_raw, txts, scores):
            sc = float(score)
            t = str(txt).strip()
            if sc < min_score or not t:
                continue
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            out.append({
                "text": t,
                "x": (min(xs) + max(xs)) / 2.0 / W,
                "y": (min(ys) + max(ys)) / 2.0 / H,
                "w": (max(xs) - min(xs)) / W,
                "h": (max(ys) - min(ys)) / H,
                "score": sc,
            })
    out.sort(key=lambda b: (round(b["y"], 2), b["x"]))
    return {"boxes": out, "ms": round(ms, 1)}


def make_handler(state: _State, *, max_side: int = 1920):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path.startswith("/health"):
                avg = round(state.total_ms / state.calls, 1) if state.calls else 0.0
                self._send(200, {"ok": True, "backend": state.backend, "calls": state.calls, "avg_ms": avg})
                return
            self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if not self.path.startswith("/ocr"):
                self._send(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 20 * 1024 * 1024:
                self._send(400, {"error": "invalid_length"})
                return
            data = self.rfile.read(length)
            min_score = float(self.headers.get("X-Min-Score") or "0.55")
            use_det = (self.headers.get("X-Use-Det") or "1") != "0"
            try:
                img = Image.open(io.BytesIO(data))
                res = _run_ocr(state, img, min_score=min_score, use_det=use_det, max_side=max_side)
                self._send(200, res)
            except Exception as e:
                self._send(500, {"error": f"{type(e).__name__}: {e}"})

        def log_message(self, fmt: str, *args) -> None:
            return

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser(description="轻量 HTTP OCR 服务端")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8771)
    ap.add_argument("--max-side", type=int, default=1920, help="det 模式下超过该边长的图像自动等比缩放（0 关闭）")
    args = ap.parse_args()
    state = _State()
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(state, max_side=args.max_side))
    print(f"[ocr_server] ready on http://{args.host}:{args.port} backend={state.backend} max_side={args.max_side}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

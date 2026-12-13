#!/usr/bin/env python3
"""Orquestador OCR en OVMS (Arc iGPU): DB detect -> PARseq rec.

Sirve un endpoint OpenAI-independente: POST /ocr con una imagen -> texto reconocido.
Usa los modelos expuestos por OVMS en :8006:
  - ocr-db-detect   : (1,3,1024,1024) -> (1,1,1024,1024) mapa de probabilidad
  - ocr-parseq-rec  : (1,3,32,128)    -> (1,33,127) logits por pos.
"""
import io, json, time, base64
import numpy as np
import urllib.request
from PIL import Image
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OVMS = "http://127.0.0.1:8006"
DB_IN, REC_IN = 512, (128, 32)  # DB a 512; parseq H=32,W=128 -> resize(w=128,h=32)
# Normalizacion DB (detector): ImageNet x255
DB_MEAN = np.array([0.485*255, 0.456*255, 0.406*255], np.float32)
DB_STD  = np.array([0.229*255, 0.224*255, 0.225*255], np.float32)
# Normalizacion PARSeq (reconocedor): config.json x255 (imagen PIL 0-255)
REC_MEAN = np.array([0.694*255, 0.695*255, 0.693*255], np.float32)
REC_STD  = np.array([0.299*255, 0.296*255, 0.301*255], np.float32)
# Vocabulario real del modelo (config.json Felix92/onnxtr-parseq) + token EOS
VOCAB = list("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
             "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~°£€¥¢฿àâéèêëîïôùûüçÀÂÉÈÊËÎÏÔÙÛÜÇ")
_CHAR = {i: c for i, c in enumerate(VOCAB)}       # 0..len-1
_EOS = len(VOCAB)                                  # <eos> = ultima clase


def _post(model, tensor, name="input"):
    payload = {"inputs": [{"name": name, "shape": list(tensor.shape),
                           "datatype": "FP32", "data": tensor.reshape(-1).tolist()}]}
    req = urllib.request.Request(f"{OVMS}/v2/models/{model}/infer",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    out = json.loads(urllib.request.urlopen(req, timeout=120).read())
    o = out["outputs"][0]
    return np.array(o["data"], dtype=np.float32).reshape(o["shape"])


def _db_preprocess(img):
    """Imagen -> tensor DB [1,3,512,512] (mantener rel. aspecto con padding)."""
    w, h = img.size
    scale = DB_IN / max(w, h)
    nw, nh = int(round(w*scale)), int(round(h*scale))
    img = img.resize((max(nw,1), max(nh,1)), Image.Resampling.BILINEAR)
    canvas = Image.new("RGB", (DB_IN, DB_IN), (0, 0, 0))
    ox, oy = (DB_IN-nw)//2, (DB_IN-nh)//2
    canvas.paste(img, (ox, oy))
    x = np.asarray(canvas, np.float32)
    x = (x - DB_MEAN) / DB_STD
    return x.transpose(2, 0, 1)[None], (scale, w, h, ox, oy)


def _db_postprocess(probm, meta):
    """Mapa de prob -> lineas, cada una segmentada en PALABRAS por gaps de columna.

    Devuelve [(y_medio_linea, [box_palabra, ...]), ...] en coords de imagen original.
    """
    scale, ow, oh, ox, oy = meta
    score = probm[0, 0]
    mask = score > 0.3
    rows = np.where(mask.any(axis=1))[0]
    if rows.size == 0:
        return []
    to_orig = lambda x: max(0, (x - ox) / scale)
    lines = []
    for rs, re in _ranges(rows):
        band = mask[rs:re+1]
        cols = np.where(band.any(axis=0))[0]
        if cols.size == 0:
            continue
        # tamaño minimo de altura real de la linea
        y0, y1 = max(0, (rs-oy)/scale), min(oh, (re-oy)/scale)
        if (y1 - y0) < 8:
            continue
        # segmentar en palabras: gaps de columnas vacias dentro del rango [cols[0]..cols[-1]]
        full = np.zeros(cols[-1]+1, bool)
        full[cols] = True
        words = []
        start = None
        prev_nogap = 0
        for c in range(cols[0], cols[-1]+1):
            if full[c]:
                if start is None:
                    start = c
                prev_nogap = 0
            else:
                if start is not None:
                    prev_nogap += 1
                    # gap de >=2 celdas (en escala DB) separa palabras
                    if prev_nogap >= 2:
                        x0, x1 = to_orig(start), to_orig(c - prev_nogap)
                        if (x1 - x0) > 8:
                            words.append((int(x0), int(y0), int(x1), int(y1)))
                        start = None
                        prev_nogap = 0
        if start is not None:
            x0, x1 = to_orig(start), to_orig(cols[-1])
            if (x1 - x0) > 8:
                words.append((int(x0), int(y0), int(x1), int(y1)))
        if words:
            lines.append(((y0+y1)//2, words))
    return lines


def _ranges(idx):
    if idx.size == 0:
        return
    start = prev = idx[0]
    for v in idx[1:]:
        if v - prev > 1:
            yield start, prev
            start = v
        prev = v
    yield start, prev


def _rec_preprocess(crop):
    """crop PIL -> [1,3,32,128] (FP32) con normalizacion PARSeq."""
    crop = crop.resize(REC_IN, Image.Resampling.BILINEAR)
    x = np.asarray(crop, np.float32)
    x = (x - REC_MEAN) / REC_STD
    return x.transpose(2, 0, 1)[None].astype(np.float32)


def _rec_decode(logits):
    """logits (1,33,127): 33 posiciones x 127 clases. argmax sobre clases, cortar en <eos>."""
    # P (el decodificador autoregresivo ya ha barrido capturas; aqui argmax por posicion)
    idx = logits[0].argmax(axis=-1)          # (33,)
    out = []
    for t in idx:
        t = int(t)
        if t == _EOS:
            break
        if t in _CHAR:
            out.append(_CHAR[t])
    return "".join(out)


def ocr(img_pil):
    db_in, meta = _db_preprocess(img_pil)
    probm = _post("ocr-db-detect", db_in)
    lines = _db_postprocess(probm, meta)
    if not lines:
        return []
    # lineas de arriba a abajo
    lines.sort(key=lambda l: l[0])
    out = []
    for ymid, word_boxes in lines:
        # dentro de la linea, palabras izquierda a derecha
        word_boxes.sort(key=lambda b: b[0])
        parts = []
        for (x0, y0, x1, y1) in word_boxes:
            # margen para no cortar glifos
            pad = 3
            cx0 = max(0, x0-pad); cy0 = max(0, y0-pad)
            cx1 = min(x1+pad, img_pil.width); cy1 = min(y1+pad, img_pil.height)
            if (cx1-cx0) < 4 or (cy1-cy0) < 8:
                continue
            crop = img_pil.crop((cx0, cy0, cx1, cy1))
            rec_in = _rec_preprocess(crop)
            logits = _post("ocr-parseq-rec", rec_in)
            w = _rec_decode(logits).strip()
            if w:
                parts.append(w)
        if parts:
            out.append((word_boxes[0][0], word_boxes[0][1], word_boxes[-1][2], word_boxes[-1][3],
                        " ".join(parts)))
    return out


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Type","application/json");
        self.end_headers()
        self.wfile.write(json.dumps({"status":"ok","models":["ocr-db-detect","ocr-parseq-rec"]}).encode())

    def do_POST(self):
        t0 = time.time()
        try:
            ln = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(ln) or b"{}")
            imgb64 = body.get("image") or body.get("image_base64")
            if not imgb64:
                self._json({"error":"falta 'image' (base64)"}, 400); return
            img = Image.open(io.BytesIO(base64.b64decode(imgb64))).convert("RGB")
            lines = ocr(img)
            self._json({"text": "\n".join(l[-1] for l in lines),
                        "lines": [{"box": l[:4], "text": l[4]} for l in lines],
                        "latency_ms": round((time.time()-t0)*1000, 1)})
        except Exception as e:
            self._json({"error": f"{type(e).__name__}: {str(e)[:300]}"}, 500)

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type","application/json");
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def log_message(self, *a): pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", 8018), H)
    print("OCR orquestador en :8018 (OVMS Arc)")
    srv.serve_forever()

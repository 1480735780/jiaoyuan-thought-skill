#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build local float16/float32 numpy embedding index for corpus/corpus.db using any
OpenAI-compatible /v1/embeddings API (default: SiliconFlow BAAI/bge-m3).

Features:
  - Reads EMBED_API_KEY, EMBED_BASE_URL, EMBED_MODEL from env or corpus/.env
  - Resumable checkpointing (writes chunks_emb.bin + chunks_ids.txt progressively)
  - Batching + exponential backoff for rate limits (429 / 5xx / transient network errors)
  - Stores normalized float16 vectors (~53 MB for 26k x 1024) + meta JSON (model, dim)
  - Safe for open-source: zero hardcoded secrets
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
CORPUS_DIR = ROOT / "corpus"
DB_PATH = CORPUS_DIR / "corpus.db"
ENV_PATH = CORPUS_DIR / ".env"
EMB_NPY_PATH = CORPUS_DIR / "embeddings.npy"
EMB_IDS_PATH = CORPUS_DIR / "embedding_ids.json"
EMB_META_PATH = CORPUS_DIR / "embedding_meta.json"
CACHE_BIN_PATH = CORPUS_DIR / "emb_cache.f16"
CACHE_IDS_PATH = CORPUS_DIR / "emb_cache_ids.txt"


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url.endswith("/embeddings"):
        url = url + "/embeddings"
    return url


def fetch_embeddings(texts: list[str], base_url: str, api_key: str, model: str, timeout: int = 60, max_retries: int = 8) -> list[list[float]]:
    payload = json.dumps({"model": model, "input": texts, "encoding_format": "float"}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    backoff = 1.5
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(base_url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                items = sorted(data["data"], key=lambda x: x["index"])
                return [it["embedding"] for it in items]
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            if e.code in (429, 500, 502, 503, 504) and attempt < max_retries:
                wait = min(backoff, 30.0)
                print(f"  [RETRY {attempt}/{max_retries}] HTTP {e.code} wait {wait:.1f}s | {body}", flush=True)
                time.sleep(wait)
                backoff *= 1.8
                continue
            raise RuntimeError(f"HTTP {e.code}: {body}") from e
        except Exception as e:
            if attempt < max_retries:
                wait = min(backoff, 20.0)
                print(f"  [RETRY {attempt}/{max_retries}] {type(e).__name__}: {e} wait {wait:.1f}s", flush=True)
                time.sleep(wait)
                backoff *= 1.8
                continue
            raise


def l2_normalize(mat: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.where(norms == 0, 1.0, norms)
    return mat / norms


def make_embed_text(title: str, text: str, max_chars: int = 1000) -> str:
    prefix = f"【{title}】\n" if title else ""
    body = (text or "").replace("\x00", "").strip()[:max_chars]
    res = (prefix + body).strip()
    return res if res else "。"


def fetch_embeddings_safe(texts: list[str], base_url: str, api_key: str, model: str) -> list[list[float]]:
    try:
        return fetch_embeddings(texts, base_url, api_key, model)
    except RuntimeError as e:
        if "HTTP 400" in str(e) and len(texts) > 1:
            mid = len(texts) // 2
            print(f"  [SPLIT 400] batch len={len(texts)} -> {mid} + {len(texts)-mid}", flush=True)
            return (
                fetch_embeddings_safe(texts[:mid], base_url, api_key, model)
                + fetch_embeddings_safe(texts[mid:], base_url, api_key, model)
            )
        if "HTTP 400" in str(e) and len(texts) == 1:
            # Truncate hard and retry once; if still 400, return zero vector placeholder
            short = texts[0][:300].strip() or "。"
            try:
                return fetch_embeddings([short], base_url, api_key, model)
            except Exception:
                print(f"  [SKIP BAD CHUNK] len={len(texts[0])} head={texts[0][:40]!r}", flush=True)
                return [[0.0] * 1024]
        raise


def run_test(base_url: str, api_key: str, model: str) -> None:
    print(f"[TEST] url={base_url} | model={model}")
    t0 = time.time()
    vecs = fetch_embeddings(["没有调查就没有发言权", "团队内耗怎么解决"], base_url, api_key, model)
    arr = l2_normalize(np.array(vecs, dtype=np.float32))
    sim = float(np.dot(arr[0], arr[1]))
    print(f"[TEST OK] dim={arr.shape[1]}, elapsed={time.time()-t0:.2f}s, sample_sim={sim:.4f}")


def build_all(base_url: str, api_key: str, model: str, batch_size: int, sleep_sec: float, limit: int = 0) -> None:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"Missing {DB_PATH}")

    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    rows = conn.execute(
        "SELECT id, title, text FROM chunks ORDER BY rowid_id ASC"
    ).fetchall()
    conn.close()

    if limit > 0:
        rows = rows[:limit]

    # Load resumable cache
    done_ids: list[str] = []
    done_set: set[str] = set()
    dim = 0
    if CACHE_IDS_PATH.exists() and CACHE_BIN_PATH.exists():
        done_ids = [ln.strip() for ln in CACHE_IDS_PATH.read_text(encoding="utf-8").splitlines() if ln.strip()]
        done_set = set(done_ids)
        # Infer dim from existing meta or file size
        if EMB_META_PATH.exists():
            try:
                dim = int(json.loads(EMB_META_PATH.read_text(encoding="utf-8")).get("dim", 0))
            except Exception:
                dim = 0
        if dim == 0 and done_ids:
            nbytes = CACHE_BIN_PATH.stat().st_size
            if nbytes % (len(done_ids) * 2) == 0:
                dim = nbytes // (len(done_ids) * 2)
        if dim > 0:
            expected_bytes = len(done_ids) * dim * 2
            if CACHE_BIN_PATH.stat().st_size != expected_bytes:
                print("[WARN] Cache size mismatch; resetting cache.", flush=True)
                done_ids = []
                done_set = set()
                CACHE_IDS_PATH.unlink(missing_ok=True)
                CACHE_BIN_PATH.unlink(missing_ok=True)

    todo = [r for r in rows if r[0] not in done_set]
    print(f"[EMB START] total={len(rows):,}, cached={len(done_ids):,}, todo={len(todo):,}, batch={batch_size}, model={model}", flush=True)

    t0 = time.time()
    processed = 0
    with CACHE_BIN_PATH.open("ab") as bf, CACHE_IDS_PATH.open("a", encoding="utf-8") as idf:
        for i in range(0, len(todo), batch_size):
            batch = todo[i:i + batch_size]
            ids = [b[0] for b in batch]
            texts = [make_embed_text(b[1] or "", b[2] or "") for b in batch]
            vecs = fetch_embeddings_safe(texts, base_url, api_key, model)
            arr = l2_normalize(np.array(vecs, dtype=np.float32)).astype(np.float16)
            if dim == 0:
                dim = int(arr.shape[1])
                EMB_META_PATH.write_text(json.dumps({
                    "model": model,
                    "dim": dim,
                    "dtype": "float16",
                    "normalized": True,
                    "base_url": base_url,
                    "status": "building",
                }, ensure_ascii=False, indent=2), encoding="utf-8")
            bf.write(arr.tobytes())
            bf.flush()
            for cid in ids:
                idf.write(cid + "\n")
            idf.flush()
            done_ids.extend(ids)
            processed += len(ids)

            if processed % (batch_size * 10) == 0 or processed == len(todo):
                elapsed = time.time() - t0
                rate = processed / max(elapsed, 0.001)
                eta = (len(todo) - processed) / max(rate, 0.001)
                print(
                    f"  [EMB] {len(done_ids):,}/{len(rows):,} ({processed}/{len(todo)} new, {rate:.1f} chunks/s, elapsed={elapsed:.0f}s, eta={eta:.0f}s)",
                    flush=True,
                )
            if sleep_sec > 0 and i + batch_size < len(todo):
                time.sleep(sleep_sec)

    # Finalize compact numpy matrix
    print("[EMB FINALIZE] Packing embeddings.npy...", flush=True)
    raw = np.fromfile(str(CACHE_BIN_PATH), dtype=np.float16)
    mat = raw.reshape(len(done_ids), dim)
    np.save(str(EMB_NPY_PATH), mat)
    EMB_IDS_PATH.write_text(json.dumps(done_ids, ensure_ascii=False), encoding="utf-8")
    EMB_META_PATH.write_text(json.dumps({
        "model": model,
        "dim": dim,
        "count": len(done_ids),
        "dtype": "float16",
        "normalized": True,
        "base_url": base_url,
        "status": "ready",
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    sz_mb = EMB_NPY_PATH.stat().st_size / (1024 * 1024)
    print(f"[EMB DONE] {mat.shape} float16 -> {EMB_NPY_PATH} ({sz_mb:.1f} MB) in {time.time()-t0:.1f}s", flush=True)


def main() -> None:
    global CORPUS_DIR, DB_PATH, ENV_PATH, EMB_NPY_PATH, EMB_IDS_PATH, EMB_META_PATH, CACHE_BIN_PATH, CACHE_IDS_PATH
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus-dir", default=str(CORPUS_DIR))
    parser.add_argument("--test", action="store_true", help="Only test API connectivity and dimension")
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--sleep", type=float, default=0.5, help="Sleep seconds between batches")
    parser.add_argument("--limit", type=int, default=0, help="Only process first N chunks (for quick tests)")
    args = parser.parse_args()
    CORPUS_DIR = Path(args.corpus_dir).resolve()
    DB_PATH = CORPUS_DIR / "corpus.db"
    ENV_PATH = CORPUS_DIR / ".env"
    EMB_NPY_PATH = CORPUS_DIR / "embeddings.npy"
    EMB_IDS_PATH = CORPUS_DIR / "embedding_ids.json"
    EMB_META_PATH = CORPUS_DIR / "embedding_meta.json"
    CACHE_BIN_PATH = CORPUS_DIR / "emb_cache.f16"
    CACHE_IDS_PATH = CORPUS_DIR / "emb_cache_ids.txt"
    load_env(ENV_PATH)

    api_key = os.environ.get("EMBED_API_KEY", "").strip()
    base_url = normalize_url(os.environ.get("EMBED_BASE_URL", "https://api.siliconflow.cn/v1/embeddings"))
    model = os.environ.get("EMBED_MODEL", "BAAI/bge-m3").strip()

    if not api_key:
        print("ERROR: 未设置 EMBED_API_KEY（环境变量或 corpus/.env）", file=sys.stderr)
        sys.exit(1)

    if args.test:
        run_test(base_url, api_key, model)
    else:
        build_all(base_url, api_key, model, batch_size=args.batch_size, sleep_sec=args.sleep, limit=args.limit)


if __name__ == "__main__":
    main()

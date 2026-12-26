#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Local corpus hybrid search & citation verification CLI for jiaoyuan-thought skill.

Commands:
  search   Hybrid semantic+BM25 (RRF) search with auto-fallback to BM25 + modern-term expansion
  exact    Exact phrase/quote verification (FTS5 trigram + substring check)
  timeline Chronological trace from 《毛泽东年谱》 (or any book)
  poem     Search 《毛泽东诗词集》
  stats    Print corpus inventory, authority tiers, text_type breakdown, dedup & vector index stats

Open-source friendly:
  - Reads EMBED_API_KEY / EMBED_BASE_URL / EMBED_MODEL from env or corpus/.env (no hardcoded secrets)
  - Validates embed_model & vector dim against embedding_meta.json
  - Gracefully falls back to offline BM25 if API key, network, or embeddings.npy is unavailable
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import unicodedata
import urllib.request
from pathlib import Path
from typing import Any

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SKILL_DIR / "resources" / "config.json"
MODERN_TERMS_PATH = SKILL_DIR / "resources" / "modern_terms.json"


def load_config() -> dict[str, Any]:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {}


def load_env_file(path_str: str | None) -> None:
    if not path_str:
        return
    p = Path(path_str)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def resolve_paths(cfg: dict[str, Any]) -> dict[str, Path]:
    default_corpus = SKILL_DIR / "corpus"
    corpus_dir = Path(os.environ.get("JIAOYUAN_CORPUS_DIR") or cfg.get("corpus_dir") or default_corpus)
    if not corpus_dir.is_absolute():
        corpus_dir = (SKILL_DIR / corpus_dir).resolve()
    db = Path(os.environ.get("JIAOYUAN_CORPUS_DB") or cfg.get("corpus_db") or (corpus_dir / "corpus.db"))
    if not db.is_absolute():
        db = (SKILL_DIR / db).resolve()
    emb_dir = db.parent
    return {
        "corpus_dir": corpus_dir,
        "db": db,
        "npy": Path(os.environ.get("JIAOYUAN_EMBED_NPY") or cfg.get("embeddings_npy") or (emb_dir / "embeddings.npy")),
        "ids": Path(os.environ.get("JIAOYUAN_EMBED_IDS") or cfg.get("embedding_ids") or (emb_dir / "embedding_ids.json")),
        "meta": Path(os.environ.get("JIAOYUAN_EMBED_META") or cfg.get("embedding_meta") or (emb_dir / "embedding_meta.json")),
    }


def cmd_doctor(cfg: dict[str, Any], paths: dict[str, Path]) -> None:
    print("=== jiaoyuan-thought doctor 自检 ===")
    print(f"Skill 版本: {cfg.get('version', 'unknown')}")
    print(f"Python: {sys.executable} ({sys.version.split()[0]})")
    for pkg in ("jieba", "numpy", "pymupdf", "bs4", "lxml", "rapidocr_onnxruntime"):
        try:
            __import__(pkg)
            print(f"  [OK] {pkg}")
        except Exception:
            tag = "可选" if pkg == "rapidocr_onnxruntime" else "缺省"
            print(f"  [{tag}] {pkg}")
    print(f"语料库 DB: {paths['db']} -> {'存在' if paths['db'].exists() else '未构建（仍可用方法论拆局模式）'}")
    print(f"向量索引: {paths['npy']} -> {'存在' if paths['npy'].exists() else '未构建（将自动降级为 BM25）'}")
    has_key = bool(os.environ.get("EMBED_API_KEY", "").strip())
    print(f"EMBED_API_KEY: {'已配置' if has_key else '未配置（离线 BM25 模式）'}")
    print(f"EMBED_MODEL: {os.environ.get('EMBED_MODEL') or cfg.get('embed_model', 'BAAI/bge-m3')}")
    if paths["meta"].exists():
        try:
            em = json.loads(paths["meta"].read_text(encoding="utf-8"))
            print(f"向量元数据: status={em.get('status')} model={em.get('model')} dim={em.get('dim')} count={em.get('count')}")
        except Exception as e:
            print(f"向量元数据读取失败: {e}")


def normalize(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").strip()


def expand_modern_terms(query: str) -> tuple[str, list[str]]:
    if not MODERN_TERMS_PATH.exists():
        return query, []
    try:
        mapping = json.loads(MODERN_TERMS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return query, []
    ql = query.lower()
    added: list[str] = []
    for k, vals in mapping.items():
        if k.lower() in ql:
            for v in vals:
                if v not in added and v not in query:
                    added.append(v)
    return query, added[:6]


def tokenize_query(query: str) -> list[str]:
    q = normalize(query)
    try:
        import jieba
        jieba.setLogLevel(60)
        for w in [
            "主要矛盾", "次要矛盾", "实事求是", "群众路线", "统一战线", "持久战", "纸老虎",
            "农村包围城市", "调查研究", "解剖麻雀", "反对本本主义", "教条主义", "官僚主义",
            "冒险主义", "投降主义", "尾巴主义", "集中优势兵力", "各个击破", "治病救人",
            "十大关系", "人民内部矛盾",
        ]:
            jieba.add_word(w, freq=100000)
        toks = [t.strip() for t in jieba.cut(q) if t.strip() and not re.match(r"^[\W_]+$", t)]
    except Exception:
        toks = [t for t in re.split(r"[\s,，、。；;：:！？!?]+", q) if t]
    seen = set()
    return [t for t in toks if not (t in seen or seen.add(t))]


def make_fts_query(tokens: list[str], mode: str = "and") -> str:
    escaped = [f'"{t.replace(chr(34), "")}"' for t in tokens if t]
    return (" AND " if mode == "and" else " OR ").join(escaped) if escaped else ""


def load_context(conn: sqlite3.Connection, book_id: str, chunk_id: str, window: int) -> tuple[str, str]:
    if window <= 0:
        return "", ""
    cur = conn.cursor()
    row = cur.execute("SELECT rowid_id FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
    if not row:
        return "", ""
    rid = row[0]
    prev_t = [r[0] for r in reversed(cur.execute(
        "SELECT text FROM chunks WHERE book_id = ? AND rowid_id < ? ORDER BY rowid_id DESC LIMIT ?",
        (book_id, rid, window),
    ).fetchall())]
    next_t = [r[0] for r in cur.execute(
        "SELECT text FROM chunks WHERE book_id = ? AND rowid_id > ? ORDER BY rowid_id ASC LIMIT ?",
        (book_id, rid, window),
    ).fetchall()]
    return "\n".join(prev_t), "\n".join(next_t)


def build_filter_sql(args: argparse.Namespace) -> tuple[str, list[Any]]:
    clauses = []
    params: list[Any] = []
    if getattr(args, "tier", None):
        tiers = [t.strip() for t in args.tier.split(",") if t.strip()]
        if tiers:
            clauses.append(f"c.tier IN ({','.join(['?'] * len(tiers))})")
            params.extend(tiers)
    if getattr(args, "book", None):
        raw_books = [b.strip() for b in args.book.split(",") if b.strip()]
        books: list[str] = []
        for b in raw_books:
            if b == "wengao":
                books.extend([f"wengao{i}" for i in range(1, 21)])
            elif b == "zhuan":
                books.extend([f"zhuan_{i}" for i in range(1, 7)])
            else:
                books.append(b)
        if books:
            clauses.append(f"c.book_id IN ({','.join(['?'] * len(books))})")
            params.extend(books)
    if getattr(args, "type", None):
        types = [t.strip() for t in args.type.split(",") if t.strip()]
        if types:
            clauses.append(f"c.text_type IN ({','.join(['?'] * len(types))})")
            params.extend(types)
    if getattr(args, "year_from", None) is not None:
        clauses.append("c.year >= ?")
        params.append(args.year_from)
    if getattr(args, "year_to", None) is not None:
        clauses.append("c.year <= ?")
        params.append(args.year_to)
    if not getattr(args, "no_dedup", False) and not getattr(args, "book", None):
        clauses.append("c.is_canonical = 1")
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


SELECT_COLS = """
    c.id, c.book_id, c.book, c.tier, c.source_type, c.text_type, c.volume, c.title,
    c.date, c.year, c.page, c.is_ocr, c.also_in, c.text
"""

PRIORITY_ORDER = """
    CASE c.tier WHEN 'T1' THEN 1 WHEN 'T1-ext' THEN 2 WHEN 'T2' THEN 3 ELSE 4 END,
    CASE c.text_type WHEN '正文' THEN 1 WHEN '年谱条目' THEN 2 WHEN '注释' THEN 3 WHEN '编者按' THEN 4 WHEN '回忆或纪实' THEN 5 ELSE 6 END,
    COALESCE(c.year, 9999) ASC, c.page ASC
"""


def row_to_item(conn: sqlite3.Connection, r: tuple[Any, ...], context: int, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    prev_c, next_c = load_context(conn, r[1], r[0], context)
    item = {
        "id": r[0], "book_id": r[1], "book": r[2], "tier": r[3],
        "source_type": r[4], "text_type": r[5], "volume": r[6], "title": r[7],
        "date": r[8], "year": r[9], "page": r[10], "is_ocr": bool(r[11]),
        "also_in": r[12] or "", "text": r[13],
        "prev_context": prev_c, "next_context": next_c,
    }
    if extra:
        item.update(extra)
    return item


def format_results(items: list[dict[str, Any]], as_json: bool, header: str = "", mode_note: str = "") -> None:
    if as_json:
        print(json.dumps({"header": header, "mode": mode_note, "count": len(items), "results": items}, ensure_ascii=False, indent=2))
        return
    if header:
        suffix = f" | {mode_note}" if mode_note else ""
        print(f"=== {header} ({len(items)} 条{suffix}) ===\n")
    if not items:
        print("未在本地语料库中检出匹配内容。请勿编造原文或引句；可尝试缩短关键词、改用同义词或放宽 tier/book/type 过滤。")
        return
    for i, it in enumerate(items, 1):
        meta_parts = [f"[{it['tier']}·{it['source_type']}·{it['text_type']}]", it["book"]]
        if it.get("volume"):
            meta_parts.append(it["volume"])
        if it.get("title"):
            meta_parts.append(f"《{it['title']}》")
        if it.get("date"):
            meta_parts.append(it["date"])
        if it.get("page"):
            meta_parts.append(f"p.{it['page']}")
        if it.get("is_ocr"):
            meta_parts.append("OCR")
        print(f"{i}. {' | '.join(meta_parts)}")
        extra_meta = f"   id={it['id']}"
        if it.get("hit_by"):
            extra_meta += f" | 召回: {it['hit_by']}"
        if it.get("vec_sim") is not None:
            extra_meta += f" | sim={it['vec_sim']:.3f}"
        if it.get("also_in"):
            extra_meta += f" | 另见: {it['also_in']}"
        print(extra_meta)
        if it.get("prev_context"):
            print(f"   [上文] ...{it['prev_context'][-140:]}")
        print(f"   {it['text'].replace(chr(10), chr(10) + '   ')}")
        if it.get("next_context"):
            print(f"   [下文] {it['next_context'][:140]}...")
        print()


def bm25_candidates(conn: sqlite3.Connection, query: str, args: argparse.Namespace, limit: int) -> list[tuple[str, float]]:
    _, expanded = expand_modern_terms(query)
    tokens = tokenize_query(query)
    all_tokens = list(dict.fromkeys(tokens + expanded))
    if not all_tokens:
        return []
    flt_sql, flt_params = build_filter_sql(args)
    cur = conn.cursor()
    seen: dict[str, float] = {}

    if tokens:
        fts_and = make_fts_query(tokens, "and")
        sql = f"""
            SELECT c.id, bm25(chunks_fts, 0.0, 0.0, 0.0, 0.0, 3.0, 1.0) AS score
            FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.id
            WHERE chunks_fts MATCH ? {flt_sql}
            ORDER BY score ASC LIMIT ?
        """
        for cid, sc in cur.execute(sql, [fts_and] + flt_params + [limit]).fetchall():
            seen[cid] = float(sc)

    if len(seen) < limit and len(all_tokens) > 1:
        fts_or = make_fts_query(all_tokens, "or")
        sql = f"""
            SELECT c.id, bm25(chunks_fts, 0.0, 0.0, 0.0, 0.0, 3.0, 1.0) AS score
            FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.id
            WHERE chunks_fts MATCH ? {flt_sql}
            ORDER BY score ASC LIMIT ?
        """
        for cid, sc in cur.execute(sql, [fts_or] + flt_params + [limit * 2]).fetchall():
            if cid not in seen:
                seen[cid] = float(sc)
            if len(seen) >= limit:
                break

    return sorted(seen.items(), key=lambda x: x[1])[:limit]


def embed_query_api(query: str, cfg: dict[str, Any], expected_model: str | None = None) -> tuple[list[float], str]:
    api_key = os.environ.get("EMBED_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("未设置 EMBED_API_KEY")
    base_url = (os.environ.get("EMBED_BASE_URL") or cfg.get("embed_base_url") or "https://api.siliconflow.cn/v1/embeddings").strip().rstrip("/")
    if not base_url.endswith("/embeddings"):
        base_url += "/embeddings"
    model = (os.environ.get("EMBED_MODEL") or expected_model or cfg.get("embed_model") or "BAAI/bge-m3").strip()
    payload = json.dumps({"model": model, "input": [query], "encoding_format": "float"}).encode("utf-8")
    req = urllib.request.Request(
        base_url,
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data["data"][0]["embedding"], model


def vec_candidates(
    conn: sqlite3.Connection,
    query: str,
    args: argparse.Namespace,
    cfg: dict[str, Any],
    paths: dict[str, Path],
    limit: int,
) -> tuple[list[tuple[str, float]], str]:
    if not (paths["npy"].exists() and paths["ids"].exists() and paths["meta"].exists()):
        raise RuntimeError("本地向量索引不存在（embeddings.npy / embedding_meta.json）")
    meta = json.loads(paths["meta"].read_text(encoding="utf-8"))
    if meta.get("status") != "ready":
        raise RuntimeError("向量索引尚未构建完成")
    idx_model = meta.get("model", "")
    idx_dim = int(meta.get("dim", 0))
    cfg_model = os.environ.get("EMBED_MODEL") or cfg.get("embed_model") or idx_model
    if cfg_model and idx_model and cfg_model != idx_model:
        raise RuntimeError(f"模型不一致：索引={idx_model}，当前配置={cfg_model}；请重建向量索引或统一 EMBED_MODEL")

    import numpy as np

    qvec, used_model = embed_query_api(query, cfg, expected_model=idx_model)
    qarr = np.array(qvec, dtype=np.float32)
    if qarr.shape[0] != idx_dim:
        raise RuntimeError(f"向量维度不一致：查询={qarr.shape[0]}，索引={idx_dim}")
    qnorm = float(np.linalg.norm(qarr))
    if qnorm > 0:
        qarr /= qnorm

    mat = np.load(str(paths["npy"]), mmap_mode="r")
    ids = json.loads(paths["ids"].read_text(encoding="utf-8"))

    # Filter allowed IDs first via SQLite so filters (tier/type/year/dedup) are exact
    flt_sql, flt_params = build_filter_sql(args)
    if flt_sql:
        allowed = {r[0] for r in conn.execute(f"SELECT c.id FROM chunks c WHERE 1=1 {flt_sql}", flt_params).fetchall()}
    else:
        allowed = None

    # Fast dot product (float16 mat cast in chunks to keep RAM tiny)
    scores = mat.astype(np.float32) @ qarr
    if allowed is not None:
        mask = np.array([cid in allowed for cid in ids], dtype=bool)
        scores = np.where(mask, scores, -2.0)

    k = min(limit, len(ids))
    if k <= 0:
        return [], used_model
    top_idx = np.argpartition(scores, -k)[-k:]
    top_idx = top_idx[np.argsort(scores[top_idx])[::-1]]
    res = [(ids[i], float(scores[i])) for i in top_idx if scores[i] > -1.0]
    return res, used_model


def fetch_rows_map(conn: sqlite3.Connection, ids: list[str]) -> dict[str, tuple[Any, ...]]:
    if not ids:
        return {}
    placeholders = ",".join(["?"] * len(ids))
    rows = conn.execute(f"SELECT {SELECT_COLS} FROM chunks c WHERE c.id IN ({placeholders})", ids).fetchall()
    return {r[0]: r for r in rows}


def cmd_search(conn: sqlite3.Connection, args: argparse.Namespace, cfg: dict[str, Any], paths: dict[str, Path]) -> None:
    req_mode = args.mode or cfg.get("default_search_mode") or "hybrid"
    cand_k = max(args.top * 5, 30)

    bm25_res: list[tuple[str, float]] = []
    vec_res: list[tuple[str, float]] = []
    vec_model = ""
    fallback_reason = ""

    if req_mode in ("hybrid", "bm25"):
        bm25_res = bm25_candidates(conn, args.query, args, cand_k)

    if req_mode in ("hybrid", "vec"):
        try:
            vec_res, vec_model = vec_candidates(conn, args.query, args, cfg, paths, cand_k)
        except Exception as e:
            fallback_reason = str(e)
            if req_mode == "vec":
                print(f"ERROR: 向量检索不可用：{fallback_reason}", file=sys.stderr)
                sys.exit(1)
            if not bm25_res:
                bm25_res = bm25_candidates(conn, args.query, args, cand_k)

    _, expanded = expand_modern_terms(args.query)
    if vec_res and bm25_res:
        # RRF fusion (k=60), slight boost to exact BM25 hits
        rrf_k = 60.0
        scores: dict[str, float] = {}
        sim_map: dict[str, float] = {cid: s for cid, s in vec_res}
        bm25_set = {cid for cid, _ in bm25_res}
        vec_set = {cid for cid, _ in vec_res}
        for rank, (cid, _) in enumerate(bm25_res, 1):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
        for rank, (cid, _) in enumerate(vec_res, 1):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)[: args.top]
        row_map = fetch_rows_map(conn, [cid for cid, _ in ranked])
        items = []
        for cid, rrf_sc in ranked:
            if cid not in row_map:
                continue
            hit_by = "BM25+VEC" if (cid in bm25_set and cid in vec_set) else ("VEC" if cid in vec_set else "BM25")
            items.append(row_to_item(conn, row_map[cid], args.context, extra={
                "hit_by": hit_by,
                "rrf_score": round(rrf_sc, 5),
                "vec_sim": round(sim_map[cid], 4) if cid in sim_map else None,
            }))
        mode_note = f"模式: hybrid (BM25 + {vec_model} RRF)"
    elif vec_res:
        ranked = vec_res[: args.top]
        row_map = fetch_rows_map(conn, [cid for cid, _ in ranked])
        items = [
            row_to_item(conn, row_map[cid], args.context, extra={"hit_by": "VEC", "vec_sim": round(sim, 4)})
            for cid, sim in ranked if cid in row_map
        ]
        mode_note = f"模式: vec ({vec_model})"
    else:
        ranked = bm25_res[: args.top]
        row_map = fetch_rows_map(conn, [cid for cid, _ in ranked])
        items = [
            row_to_item(conn, row_map[cid], args.context, extra={"hit_by": "BM25", "score": round(sc, 4)})
            for cid, sc in ranked if cid in row_map
        ]
        exp_note = f" | 扩展词: {'/'.join(expanded)}" if expanded else ""
        fb_note = f" (降级: {fallback_reason})" if fallback_reason else ""
        mode_note = f"模式: bm25{fb_note}{exp_note}"

    format_results(items, args.json, f"检索: {args.query}", mode_note=mode_note)


def cmd_exact(conn: sqlite3.Connection, args: argparse.Namespace) -> None:
    phrase = normalize(args.query)
    # Strip stray nested quotes that often cause empty trigram misses from PowerShell calls
    phrase = re.sub(r"^[“”‘’\"']+|[“”‘’\"']+$", "", phrase).strip()
    if not phrase:
        format_results([], args.json, f"精确核验: {args.query}")
        return
    flt_sql, flt_params = build_filter_sql(args)
    cur = conn.cursor()
    rows = []
    if len(phrase) >= 3:
        escaped = phrase.replace('"', '""')
        sql = f"""
            SELECT {SELECT_COLS} FROM chunks_tri JOIN chunks c ON c.id = chunks_tri.id
            WHERE chunks_tri MATCH ? {flt_sql}
            ORDER BY {PRIORITY_ORDER} LIMIT ?
        """
        rows = cur.execute(sql, [f'"{escaped}"'] + flt_params + [args.top]).fetchall()
    if not rows:
        compact = re.sub(r"[\s，。、；：！？“”‘’\"'（）()《》]", "%", phrase)
        sql = f"""
            SELECT {SELECT_COLS} FROM chunks c
            WHERE c.text LIKE ? {flt_sql}
            ORDER BY {PRIORITY_ORDER} LIMIT ?
        """
        rows = cur.execute(sql, [f"%{compact}%"] + flt_params + [args.top]).fetchall()
    items = [row_to_item(conn, r, args.context) for r in rows[: args.top]]
    format_results(items, args.json, f"精确引文核验: 「{phrase}」", mode_note="模式: exact")


def cmd_timeline(conn: sqlite3.Connection, args: argparse.Namespace) -> None:
    if not getattr(args, "book", None):
        args.book = "nianpu"
    tokens = tokenize_query(args.query)
    flt_sql, flt_params = build_filter_sql(args)
    cur = conn.cursor()
    fts_q = make_fts_query(tokens, "and")
    sql = f"""
        SELECT {SELECT_COLS} FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.id
        WHERE chunks_fts MATCH ? AND c.year IS NOT NULL {flt_sql}
        ORDER BY c.year ASC, c.date ASC, c.page ASC LIMIT ?
    """
    rows = cur.execute(sql, [fts_q] + flt_params + [args.top]).fetchall()
    items = [row_to_item(conn, r, args.context) for r in rows]
    format_results(items, args.json, f"时间线追踪 ({args.book}): {args.query}", mode_note="模式: timeline")


def cmd_poem(conn: sqlite3.Connection, args: argparse.Namespace, cfg: dict[str, Any], paths: dict[str, Path]) -> None:
    args.book = "shici"
    if args.exact:
        cmd_exact(conn, args)
    else:
        cmd_search(conn, args, cfg, paths)


def cmd_stats(conn: sqlite3.Connection, args: argparse.Namespace, paths: dict[str, Path]) -> None:
    cur = conn.cursor()
    rows = cur.execute("""
        SELECT book_id, book, tier, source_type, COUNT(*) AS cnt,
               SUM(LENGTH(text)) AS chars, SUM(is_ocr) AS ocr_cnt,
               SUM(CASE WHEN year IS NOT NULL THEN 1 ELSE 0 END) AS dated_cnt,
               MIN(year) AS min_y, MAX(year) AS max_y
        FROM chunks
        GROUP BY book_id, tier
        ORDER BY CASE tier WHEN 'T1' THEN 1 WHEN 'T1-ext' THEN 2 WHEN 'T2' THEN 3 ELSE 4 END, book_id
    """).fetchall()
    type_rows = cur.execute("SELECT text_type, COUNT(*) FROM chunks GROUP BY text_type ORDER BY COUNT(*) DESC").fetchall()
    meta = dict(cur.execute("SELECT key, value FROM meta WHERE key IN ('build_time','dup_groups','non_canonical')").fetchall())
    emb_info = {"ready": False}
    if paths["meta"].exists():
        try:
            em = json.loads(paths["meta"].read_text(encoding="utf-8"))
            emb_info = {"ready": em.get("status") == "ready", "model": em.get("model"), "dim": em.get("dim"), "count": em.get("count"), "status": em.get("status")}
        except Exception:
            pass
    total_chunks = sum(r[4] for r in rows)
    total_chars = sum(r[5] or 0 for r in rows)
    if args.json:
        print(json.dumps({
            "build_time": meta.get("build_time", ""),
            "total_chunks": total_chunks, "total_chars": total_chars,
            "dup_groups": int(meta.get("dup_groups", 0)),
            "non_canonical": int(meta.get("non_canonical", 0)),
            "text_types": dict(type_rows),
            "embeddings": emb_info,
            "breakdown": [
                {"book_id": r[0], "book": r[1], "tier": r[2], "source_type": r[3],
                 "chunks": r[4], "chars": r[5], "ocr_chunks": r[6], "dated_chunks": r[7],
                 "year_range": f"{r[8]}-{r[9]}" if r[8] and r[9] else ""}
                for r in rows
            ],
        }, ensure_ascii=False, indent=2))
        return
    print(f"=== 教员的思想语料库统计 (构建于 {meta.get('build_time', '?')}) ===")
    print(f"总分块: {total_chunks:,} | 总字数: {total_chars:,} | 跨书重复组: {meta.get('dup_groups', 0)} (折叠 {meta.get('non_canonical', 0)} 块)")
    if emb_info.get("ready"):
        print(f"向量索引: READY | model={emb_info['model']} | dim={emb_info['dim']} | count={emb_info['count']:,}")
    else:
        print(f"向量索引: {emb_info.get('status', '未构建')}")
    print("文本类型分布: " + " | ".join(f"{k}={v}" for k, v in type_rows) + "\n")
    for r in rows:
        yr = f"{r[8]}-{r[9]}" if r[8] and r[9] else "-"
        pct = f"{100*r[7]/max(r[4],1):.0f}%"
        print(f"[{r[2]:6s}] {r[1]} ({r[3]}) | 块={r[4]:5d} | 字={r[5]:9,d} | 有日期={pct:>4s} | 年代={yr} | OCR={r[6]}")


def main() -> None:
    cfg = load_config()
    env_file = cfg.get("embed_env_file")
    if env_file:
        ep = Path(env_file)
        if not ep.is_absolute():
            ep = (SKILL_DIR / ep).resolve()
        load_env_file(str(ep))
    paths = resolve_paths(cfg)
    load_env_file(str(paths["corpus_dir"] / ".env"))

    parser = argparse.ArgumentParser(description="Hybrid search local Mao Zedong corpus")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--tier", help="Comma-separated tiers: T1,T1-ext,T2,T3")
        p.add_argument("--book", help="Comma-separated book_ids")
        p.add_argument("--type", help="Comma-separated text_types: 正文,注释,编者按,年谱条目,回忆或纪实,传记或解读")
        p.add_argument("--year-from", type=int)
        p.add_argument("--year-to", type=int)
        p.add_argument("--top", type=int, default=6)
        p.add_argument("--context", type=int, default=0)
        p.add_argument("--no-dedup", action="store_true", help="Include cross-book duplicate copies")
        p.add_argument("--mode", choices=["hybrid", "bm25", "vec"], default=None, help="Retrieval mode (default: hybrid with fallback)")
        p.add_argument("--json", action="store_true")

    ps = sub.add_parser("search", help="Hybrid BM25+Vector (RRF) search")
    ps.add_argument("query")
    add_common(ps)

    pe = sub.add_parser("exact", help="Exact phrase/quote verification")
    pe.add_argument("query")
    add_common(pe)

    pt = sub.add_parser("timeline", help="Chronological trace (default: nianpu)")
    pt.add_argument("query")
    add_common(pt)

    pp = sub.add_parser("poem", help="Search Mao Zedong poems")
    pp.add_argument("query")
    pp.add_argument("--exact", action="store_true")
    add_common(pp)

    pst = sub.add_parser("stats", help="Corpus statistics")
    pst.add_argument("--json", action="store_true")

    sub.add_parser("doctor", help="Check environment, paths, indexes, and API key status")

    args = parser.parse_args()
    if args.cmd == "doctor":
        cmd_doctor(cfg, paths)
        return
    if not paths["db"].exists():
        print(f"ERROR: 语料索引数据库不存在: {paths['db']}", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(f"file:{paths['db']}?mode=ro", uri=True)
    try:
        if args.cmd == "search":
            cmd_search(conn, args, cfg, paths)
        elif args.cmd == "exact":
            cmd_exact(conn, args)
        elif args.cmd == "timeline":
            cmd_timeline(conn, args)
        elif args.cmd == "poem":
            cmd_poem(conn, args, cfg, paths)
        elif args.cmd == "stats":
            cmd_stats(conn, args, paths)
    finally:
        conn.close()


if __name__ == "__main__":
    main()

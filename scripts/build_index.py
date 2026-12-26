#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build SQLite FTS5 dual index (jieba BM25 + exact trigram) from corpus/chunks.jsonl.

P0 upgrades:
  - Indexes text_type (正文 / 注释 / 编者按 / 年谱条目 / 回忆或纪实 / 传记或解读)
  - Cross-book duplicate clustering: assigns dup_group, is_canonical, and also_in
    keeping the highest-authority copy as canonical (T1 正文 > T1-ext 正文 > 年谱条目 > 注释 > T2 > T3).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from collections import defaultdict
from pathlib import Path

import jieba

ROOT = Path(__file__).resolve().parent.parent
CORPUS_DIR = ROOT / "corpus"
CHUNKS_PATH = CORPUS_DIR / "chunks.jsonl"
DB_PATH = CORPUS_DIR / "corpus.db"
STATS_PATH = CORPUS_DIR / "corpus_stats.json"

DOMAIN_TERMS = [
    "主要矛盾", "次要矛盾", "矛盾的主要方面", "矛盾的普遍性", "矛盾的特殊性",
    "对抗性矛盾", "非对抗性矛盾", "两类不同性质的矛盾", "敌我矛盾", "人民内部矛盾",
    "实事求是", "群众路线", "统一战线", "武装斗争", "党的建设", "三大法宝",
    "持久战", "论持久战", "战略防御", "战略相持", "战略反攻",
    "游击战", "运动战", "阵地战", "歼灭战", "消耗战", "蘑菇战", "速决战",
    "集中优势兵力", "各个击破", "战略上藐视", "战术上重视", "纸老虎",
    "农村包围城市", "工农武装割据", "星星之火", "根据地", "解放区",
    "调查研究", "解剖麻雀", "没有调查", "发言权", "从群众中来", "到群众中去",
    "反对本本主义", "本本主义", "教条主义", "经验主义", "主观主义",
    "官僚主义", "宗派主义", "形式主义", "命令主义", "尾巴主义",
    "冒险主义", "盲动主义", "机会主义", "投降主义", "左倾", "右倾", "党八股",
    "自由主义", "山头主义", "分散主义", "本位主义", "绝对平均主义",
    "惩前毖后", "治病救人", "团结批评团结", "批评与自我批评", "整风运动",
    "矛盾论", "实践论", "新民主主义论", "论联合政府", "论人民民主专政",
    "论十大关系", "十大关系", "关于正确处理人民内部矛盾的问题",
    "独立自主", "自力更生", "艰苦奋斗", "两个务必", "谦虚谨慎",
    "愚公移山", "为人民服务", "纪念白求恩", "改造我们的学习", "整顿党的作风",
    "党委会的工作方法", "工作方法六十条", "矛盾转化", "枪杆子", "知己知彼",
    "百花齐放", "百家争鸣", "古为今用", "洋为中用", "推陈出新",
    "抗日民族统一战线", "又团结又斗争", "以斗争求团结", "有理有利有节",
    "长征", "遵义会议", "延安整风", "西柏坡", "七届二中全会", "井冈山",
    "静火版", "红星照耀中国", "西行漫记", "毛远新", "寒流急",
]

STRIP_PUNCT_RE = re.compile(r"[\s\W_]+|〔\d+〕|\[\d+\]")
TIER_TYPE_RANK = {
    ("T1", "正文"): 1,
    ("T1-ext", "正文"): 2,
    ("T1", "年谱条目"): 3,
    ("T1", "注释"): 4,
    ("T1-ext", "注释"): 5,
    ("T1", "编者按"): 6,
    ("T1-ext", "编者按"): 7,
    ("T2", "回忆或纪实"): 8,
    ("T2", "编者按"): 9,
    ("T3", "传记或解读"): 10,
    ("T3", "编者按"): 11,
}
BOOK_RANK = {
    "maoxuan": 1, "wenji": 2, "junshi": 3, "wengao1": 4, "shici": 5,
    "nianpu": 6, "xixing": 7, "maoyuanxin": 8, "realstory": 9, "hanliuji2020": 10,
}


def setup_jieba() -> None:
    jieba.setLogLevel(60)
    for term in DOMAIN_TERMS:
        jieba.add_word(term, freq=100000)


def seg(text: str) -> str:
    if not text:
        return ""
    return " ".join(t.strip() for t in jieba.cut_for_search(text) if t.strip())


def normalize(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "")


def make_dedup_key(text: str) -> str:
    compact = STRIP_PUNCT_RE.sub("", text)
    if len(compact) < 90:
        return ""
    # Use a 120-char core slice starting slightly inside to avoid header diffs
    sig = compact[15:135] if len(compact) >= 150 else compact[:120]
    return hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]


def build() -> None:
    if not CHUNKS_PATH.exists():
        raise FileNotFoundError(f"Missing {CHUNKS_PATH}")

    t0 = time.time()
    setup_jieba()

    print("[INDEX] Loading chunks for cross-book deduplication...", flush=True)
    records = []
    groups: dict[str, list[int]] = defaultdict(list)

    with CHUNKS_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            idx = len(records)
            r["title"] = normalize(r.get("title", ""))
            r["text"] = normalize(r.get("text", ""))
            r["text_type"] = r.get("text_type", "正文")
            dkey = make_dedup_key(r["text"])
            r["_dkey"] = dkey
            if dkey:
                groups[dkey].append(idx)
            records.append(r)

    # Mark canonical & also_in for cross-book duplicate clusters
    dup_groups_count = 0
    dup_hidden_count = 0
    for dkey, idxs in groups.items():
        if len(idxs) <= 1:
            records[idxs[0]]["is_canonical"] = 1
            records[idxs[0]]["dup_group"] = ""
            records[idxs[0]]["also_in"] = ""
            continue
        # Only cluster duplicates across distinct books (or exact duplicates inside same book)
        idxs_sorted = sorted(
            idxs,
            key=lambda i: (
                TIER_TYPE_RANK.get((records[i]["tier"], records[i]["text_type"]), 20),
                BOOK_RANK.get(records[i]["book_id"], 20),
                records[i]["page"],
            ),
        )
        canon = idxs_sorted[0]
        others = []
        seen_label = set()
        for j in idxs_sorted[1:]:
            if records[j]["book_id"] != records[canon]["book_id"]:
                lbl = f"{records[j]['book']}" + (f" {records[j]['volume']}" if records[j].get("volume") else "") + f" p.{records[j]['page']}"
                if lbl not in seen_label:
                    seen_label.add(lbl)
                    others.append(lbl)
            records[j]["is_canonical"] = 0
            records[j]["dup_group"] = dkey
            records[j]["also_in"] = ""
            dup_hidden_count += 1
        records[canon]["is_canonical"] = 1
        records[canon]["dup_group"] = dkey
        records[canon]["also_in"] = "；".join(others[:4])
        dup_groups_count += 1

    for r in records:
        if "is_canonical" not in r:
            r["is_canonical"] = 1
            r["dup_group"] = ""
            r["also_in"] = ""

    print(f"[INDEX] Loaded {len(records):,} chunks | dup_groups={dup_groups_count:,}, non_canonical={dup_hidden_count:,}", flush=True)

    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(str(DB_PATH))
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode = OFF")
    cur.execute("PRAGMA synchronous = OFF")
    cur.execute("PRAGMA temp_store = MEMORY")
    cur.execute("PRAGMA cache_size = -128000")

    cur.execute("""
        CREATE TABLE chunks (
            rowid_id INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT UNIQUE,
            book_id TEXT,
            book TEXT,
            tier TEXT,
            source_type TEXT,
            text_type TEXT,
            volume TEXT,
            title TEXT,
            date TEXT,
            year INTEGER,
            page INTEGER,
            is_ocr INTEGER,
            is_canonical INTEGER,
            dup_group TEXT,
            also_in TEXT,
            text TEXT
        )
    """)
    cur.execute("""
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            id UNINDEXED,
            book_id UNINDEXED,
            tier UNINDEXED,
            text_type UNINDEXED,
            title_seg,
            text_seg,
            tokenize='unicode61 remove_diacritics 2'
        )
    """)
    cur.execute("""
        CREATE VIRTUAL TABLE chunks_tri USING fts5(
            id UNINDEXED,
            text_raw,
            tokenize='trigram'
        )
    """)
    cur.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")

    batch_c, batch_f, batch_t = [], [], []
    for i, r in enumerate(records, 1):
        dt = r.get("date", "")
        year = int(dt[:4]) if len(dt) >= 4 and dt[:4].isdigit() else None
        batch_c.append((
            r["id"], r["book_id"], r["book"], r["tier"], r["source_type"], r["text_type"],
            r.get("volume", ""), r["title"], dt, year, int(r.get("page", 0)),
            int(r.get("is_ocr", 0)), int(r["is_canonical"]), r["dup_group"], r["also_in"], r["text"],
        ))
        batch_f.append((r["id"], r["book_id"], r["tier"], r["text_type"], seg(r["title"]), seg(r["text"])))
        batch_t.append((r["id"], r["text"]))
        if len(batch_c) >= 2000:
            cur.executemany(
                "INSERT INTO chunks (id, book_id, book, tier, source_type, text_type, volume, title, date, year, page, is_ocr, is_canonical, dup_group, also_in, text) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                batch_c,
            )
            cur.executemany(
                "INSERT INTO chunks_fts (id, book_id, tier, text_type, title_seg, text_seg) VALUES (?,?,?,?,?,?)",
                batch_f,
            )
            cur.executemany("INSERT INTO chunks_tri (id, text_raw) VALUES (?,?)", batch_t)
            batch_c.clear(); batch_f.clear(); batch_t.clear()
            if i % 10000 == 0:
                print(f"  indexed {i:,} chunks ({time.time()-t0:.1f}s)...", flush=True)

    if batch_c:
        cur.executemany(
            "INSERT INTO chunks (id, book_id, book, tier, source_type, text_type, volume, title, date, year, page, is_ocr, is_canonical, dup_group, also_in, text) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            batch_c,
        )
        cur.executemany(
            "INSERT INTO chunks_fts (id, book_id, tier, text_type, title_seg, text_seg) VALUES (?,?,?,?,?,?)",
            batch_f,
        )
        cur.executemany("INSERT INTO chunks_tri (id, text_raw) VALUES (?,?)", batch_t)

    cur.execute("CREATE INDEX idx_chunks_book_page ON chunks(book_id, page)")
    cur.execute("CREATE INDEX idx_chunks_tier ON chunks(tier)")
    cur.execute("CREATE INDEX idx_chunks_type ON chunks(text_type)")
    cur.execute("CREATE INDEX idx_chunks_year ON chunks(year)")
    cur.execute("CREATE INDEX idx_chunks_canon ON chunks(is_canonical)")

    stats_json = STATS_PATH.read_text(encoding="utf-8") if STATS_PATH.exists() else json.dumps({"total_chunks": len(records)})
    cur.execute("INSERT INTO meta VALUES ('build_time', ?)", (time.strftime("%Y-%m-%d %H:%M:%S"),))
    cur.execute("INSERT INTO meta VALUES ('total_chunks', ?)", (str(len(records)),))
    cur.execute("INSERT INTO meta VALUES ('dup_groups', ?)", (str(dup_groups_count),))
    cur.execute("INSERT INTO meta VALUES ('non_canonical', ?)", (str(dup_hidden_count),))
    cur.execute("INSERT INTO meta VALUES ('stats', ?)", (stats_json,))

    conn.commit()
    cur.execute("PRAGMA optimize")
    conn.close()

    sz_mb = DB_PATH.stat().st_size / (1024 * 1024)
    print(f"[INDEX DONE] {len(records):,} chunks -> {DB_PATH} ({sz_mb:.1f} MB) in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus-dir", default=str(CORPUS_DIR))
    args = parser.parse_args()
    CORPUS_DIR = Path(args.corpus_dir).resolve()
    CHUNKS_PATH = CORPUS_DIR / "chunks.jsonl"
    DB_PATH = CORPUS_DIR / "corpus.db"
    STATS_PATH = CORPUS_DIR / "corpus_stats.json"
    build()

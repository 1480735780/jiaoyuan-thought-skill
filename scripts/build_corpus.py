#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Extract, normalize, OCR (for scanned/image-only pages), and chunk all books
in ./books into structured JSONL files under ./corpus/.

P0 upgrades:
  1. Strict title cleaning (strip NUL, newlines, control chars).
  2. Strict header-only & nianpu-entry date parsing (never guess from random body years).
  3. Article-level segmentation before chunking (no mid-sentence page breaks),
     plus embedded appendix detection (e.g. 关于若干历史问题的决议 in Maoxuan v3).
  4. text_type classification: 正文 / 注释 / 编者按 / 年谱条目 / 回忆或纪实 / 传记或解读.
  5. Cross-book duplicate detection metadata handled cleanly in build_index.py.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import time
import unicodedata
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import pymupdf as fitz  # PyMuPDF
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent / "books"
CORPUS_DIR = Path(__file__).resolve().parent.parent / "corpus"
PAGES_DIR = CORPUS_DIR / "raw_pages"
OCR_CACHE_DIR = CORPUS_DIR / "ocr_cache"

BOOKS = [
    {
        "book_id": "nianpu",
        "match": "毛泽东年谱",
        "book": "《毛泽东年谱（全九卷）》",
        "tier": "T1",
        "source_type": "官方年谱",
        "kind": "epub",
    },
    {
        "book_id": "maoxuan",
        "match": "毛泽东选集",
        "book": "《毛泽东选集（1-7卷）》",
        "tier": "T1",
        "source_type": "官方选集",
        "kind": "pdf",
    },
    {
        "book_id": "wenji",
        "match": "毛泽东文集",
        "book": "《毛泽东文集（全八卷）》",
        "tier": "T1",
        "source_type": "官方文集",
        "kind": "pdf",
    },
    {
        "book_id": "junshi",
        "match": "毛泽东军事文集",
        "book": "《毛泽东军事文集（1-6卷）》",
        "tier": "T1",
        "source_type": "军事文献",
        "kind": "pdf",
    },
    {
        "book_id": "wengao1",
        "match": "建国以来毛泽东文稿 第1册",
        "book": "《建国以来毛泽东文稿（第1册）》",
        "tier": "T1",
        "source_type": "官方文稿",
        "kind": "pdf",
    },
    {"book_id": "wengao2", "match": "建国以来毛泽东文稿 第二册", "book": "《建国以来毛泽东文稿（第2册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao3", "match": "建国以来毛泽东文稿 第三册", "book": "《建国以来毛泽东文稿（第3册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao4", "match": "建国以来毛泽东文稿 第四册", "book": "《建国以来毛泽东文稿（第4册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao5", "match": "建国以来毛泽东文稿 第五册", "book": "《建国以来毛泽东文稿（第5册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao6", "match": "建国以来毛泽东文稿 第六册", "book": "《建国以来毛泽东文稿（第6册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao7", "match": "建国以来毛泽东文稿 第七册", "book": "《建国以来毛泽东文稿（第7册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao8", "match": "建国以来毛泽东文稿 第八册", "book": "《建国以来毛泽东文稿（第8册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao9", "match": "建国以来毛泽东文稿 第九册", "book": "《建国以来毛泽东文稿（第9册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao10", "match": "建国以来毛泽东文稿 第十册", "book": "《建国以来毛泽东文稿（第10册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao11", "match": "建国以来毛泽东文稿 第十一册", "book": "《建国以来毛泽东文稿（第11册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao12", "match": "建国以来毛泽东文稿 第十二册", "book": "《建国以来毛泽东文稿（第12册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao13", "match": "建国以来毛泽东文稿 第十三册", "book": "《建国以来毛泽东文稿（第13册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao14", "match": "建国以来毛泽东文稿(2023新版) 14", "book": "《建国以来毛泽东文稿（第14册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao15", "match": "建国以来毛泽东文稿(2023新版) 15", "book": "《建国以来毛泽东文稿（第15册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao16", "match": "建国以来毛泽东文稿(2023新版) 16", "book": "《建国以来毛泽东文稿（第16册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao17", "match": "建国以来毛泽东文稿(2023新版) 17", "book": "《建国以来毛泽东文稿（第17册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao18", "match": "建国以来毛泽东文稿(2023新版) 18", "book": "《建国以来毛泽东文稿（第18册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao19", "match": "第19册", "book": "《建国以来毛泽东文稿（第19册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {"book_id": "wengao20", "match": "第20册", "book": "《建国以来毛泽东文稿（第20册）》", "tier": "T1", "source_type": "官方文稿", "kind": "pdf"},
    {
        "book_id": "shici",
        "match": "毛泽东诗词集",
        "book": "《毛泽东诗词集》",
        "tier": "T1",
        "source_type": "官方诗词",
        "kind": "pdf",
    },
    {
        "book_id": "xixing",
        "match": "西行漫记",
        "book": "《西行漫记（红星照耀中国）》",
        "tier": "T2",
        "source_type": "外部采访纪实",
        "kind": "pdf",
    },
    {
        "book_id": "maoyuanxin",
        "match": "毛远新的回忆",
        "book": "《毛远新的回忆（学习文辑·试编本）》",
        "tier": "T2",
        "source_type": "亲属回忆录",
        "kind": "pdf",
    },
    {
        "book_id": "realstory",
        "match": "毛泽东：真实的故事",
        "book": "《毛泽东：真实的故事》",
        "tier": "T3",
        "source_type": "第三方传记",
        "kind": "pdf",
    },
    {
        "book_id": "hanliuji2020",
        "match": "中国社会各阶级分析",
        "book": "《中国社会各阶级分析（2020·寒流急）》",
        "tier": "T3",
        "source_type": "现代解读纪念文",
        "kind": "pdf",
    },
    {
        "book_id": "shuxin",
        "match": "毛泽东书信选集",
        "book": "《毛泽东书信选集》",
        "tier": "T1",
        "source_type": "官方书信",
        "kind": "pdf",
    },
    {
        "book_id": "zaoqi",
        "match": "毛泽东早期文稿",
        "book": "《毛泽东早期文稿》",
        "tier": "T1",
        "source_type": "早期文稿",
        "kind": "txt",
    },
    {
        "book_id": "jjx_up",
        "match": "政治经济学批注和谈话（简本）上册",
        "book": "《毛泽东读社会主义政治经济学批注和谈话（上册）》",
        "tier": "T1",
        "source_type": "批注与谈话",
        "kind": "txt",
    },
    {
        "book_id": "jjx_down",
        "match": "政治经济学批注和谈话（简本）下册",
        "book": "《毛泽东读社会主义政治经济学批注和谈话（下册）》",
        "tier": "T1",
        "source_type": "批注与谈话",
        "kind": "txt",
    },
    {"book_id": "dushu_jiexi", "match": "毛泽东读书笔记解析", "book": "《毛泽东读书笔记解析》", "tier": "T3", "source_type": "读书笔记解析", "kind": "pdf"},
    {"book_id": "pinping_sida", "match": "毛泽东品评四大名著", "book": "《毛泽东品评四大名著》", "tier": "T2", "source_type": "品评小说", "kind": "pdf"},
    {"book_id": "duping_wubu", "match": "毛泽东读评五部古典小说", "book": "《毛泽东读评五部古典小说》", "tier": "T2", "source_type": "品评小说", "kind": "pdf"},
    {"book_id": "zhuan_1", "match": "毛泽东传_第一册", "book": "《毛泽东传（第1册）》", "tier": "T2", "source_type": "官方传记", "kind": "pdf"},
    {"book_id": "zhuan_2", "match": "毛泽东传_第二册", "book": "《毛泽东传（第2册）》", "tier": "T2", "source_type": "官方传记", "kind": "pdf"},
    {"book_id": "zhuan_3", "match": "毛泽东传_第三册", "book": "《毛泽东传（第3册）》", "tier": "T2", "source_type": "官方传记", "kind": "pdf"},
    {"book_id": "zhuan_4", "match": "毛泽东传_第四册", "book": "《毛泽东传（第4册）》", "tier": "T2", "source_type": "官方传记", "kind": "pdf"},
    {"book_id": "zhuan_5", "match": "毛泽东传_第五册", "book": "《毛泽东传（第5册）》", "tier": "T2", "source_type": "官方传记", "kind": "pdf"},
    {"book_id": "zhuan_6", "match": "毛泽东传_第六册", "book": "《毛泽东传（第6册）》", "tier": "T2", "source_type": "官方传记", "kind": "pdf"},
    {"book_id": "yulu1966", "match": "毛主席语录（1966年版）", "book": "《毛主席语录（1966年版）》", "tier": "T1-ext", "source_type": "历史语录本", "kind": "pdf"},
    {"book_id": "suliandangan", "match": "苏联解密档案选", "book": "《苏联解密档案选：毛泽东著作》", "tier": "T2", "source_type": "解密档案", "kind": "pdf"},
]

CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff\xad]")
MULTI_SPACE_RE = re.compile(r"[ \t\u3000]+")
WATERMARK_RE = re.compile(r"(?:^|\s)(?:B\s*S\s*l\s*i\s*l\s*i|z-library|1lib\.sk|z-lib\.sk)(?:\s|$)", re.I)
PURE_PAGE_NUM_RE = re.compile(r"^\s*[-—·•]?\s*\d{1,4}\s*[-—·•]?\s*$")

CN_DIGIT_MAP = {
    "〇": 0, "零": 0, "一": 1, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
CN_YEAR_OCR_FIX_RE = re.compile(r"([一二][〇零八九][〇零一二三四五六七八九]{2}年[一二三四五六七八九十〇零]{1,3}月[一二三四五六七八九十〇零]{1,3})曰")

# Parenthesized / header date patterns (ONLY applied to article header / title, never arbitrary body)
HEADER_ARABIC_DATE_RE = re.compile(r"[(（]?\s*(189\d|19\d\d|20[0-2]\d)\s*年(?:\s*(\d{1,2})\s*月)?(?:\s*(\d{1,2})\s*日)?\s*[)）]?")
HEADER_CN_DATE_RE = re.compile(
    r"[(（]\s*([一二][〇零九八][〇零一二三四五六七八九]{2})\s*年"
    r"(?:\s*([一二三四五六七八九十]{1,2})\s*月)?"
    r"(?:\s*([一二三四五六七八九十]{1,3})\s*日)?[^)）]{0,12}[)）]"
)
NIANPU_TITLE_YEAR_RE = re.compile(r"^(189\d|19\d\d|20[0-2]\d)\s*年")
NIANPU_ENTRY_DATE_RE = re.compile(r"^(\d{1,2})\s*月(?:\s*(\d{1,2})\s*日)?(?:\s|、|$)")
NIANPU_ENTRY_MONTH_RE = re.compile(r"^(\d{1,2})\s*月")

# Editorial / non-body title keywords
EDITORIAL_TITLE_RE = re.compile(
    r"^(?:总目录|目录|目\s*录|编委会|出版说明|第二版出版说明|本书出版的说明|再版说明|编辑说明|凡例|静火有言|后事交代|版本信息|前言|前言页|序言|后记|编后记|封面|封面页|版权页|扉页|书名页|纪念页|作者简介|内容简介|附录说明)$"
)
# Footnote block starters
NOTE_HEADER_RE = re.compile(r"^\s*(?:注\s*释|注\s*解|题\s*解|【注\s*释】)\s*$")
NOTE_ITEM_RE = re.compile(r"^\s*(?:〔\d+〕|\[\d+\]|\*\s*[^\s])")

# Known embedded appendix headings missing from Maoxuan PDF TOC
EMBEDDED_HEADINGS = [
    ("maoxuan", 790, 820, "附录：关于若干历史问题的决议", "1945-04-20", "编者按", r"(?:附录|关于若干历史问题的决议)"),
]


def cn_int(s: str) -> int | None:
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if s.startswith("十"):
        d = CN_DIGIT_MAP.get(s[1:])
        return 10 + d if d is not None else None
    if s.endswith("十"):
        d = CN_DIGIT_MAP.get(s[:-1])
        return d * 10 if d is not None else None
    if "十" in s:
        parts = s.split("十", 1)
        a = CN_DIGIT_MAP.get(parts[0], 1)
        b = CN_DIGIT_MAP.get(parts[1], 0)
        return a * 10 + b
    val = 0
    for ch in s:
        d = CN_DIGIT_MAP.get(ch)
        if d is None:
            return None
        val = val * 10 + d
    return val


def parse_header_date(text: str, min_year: int = 1893, max_year: int = 1976) -> str:
    """Strictly parse a publication/writing date from a header or title only."""
    if not text:
        return ""
    m_cn = HEADER_CN_DATE_RE.search(text)
    if m_cn:
        yr = "".join(str(CN_DIGIT_MAP.get(c, "")) for c in m_cn.group(1))
        if len(yr) == 4 and min_year <= int(yr) <= max_year:
            mo = cn_int(m_cn.group(2) or "")
            da = cn_int(m_cn.group(3) or "")
            if mo and 1 <= mo <= 12:
                if da and 1 <= da <= 31:
                    return f"{yr}-{mo:02d}-{da:02d}"
                return f"{yr}-{mo:02d}"
            return yr
    m_ar = HEADER_ARABIC_DATE_RE.search(text)
    if m_ar:
        yr = int(m_ar.group(1))
        if min_year <= yr <= max_year:
            mo = int(m_ar.group(2)) if m_ar.group(2) else None
            da = int(m_ar.group(3)) if m_ar.group(3) else None
            if mo and 1 <= mo <= 12:
                if da and 1 <= da <= 31:
                    return f"{yr}-{mo:02d}-{da:02d}"
                return f"{yr}-{mo:02d}"
            return str(yr)
    return ""


def clean_title(title: str) -> str:
    if not title:
        return ""
    t = unicodedata.normalize("NFKC", title)
    t = CTRL_RE.sub("", t)
    t = t.replace("\r", " ").replace("\n", " ")
    t = MULTI_SPACE_RE.sub(" ", t).strip()
    t = t.strip("*＊·• ")
    return t


def collapse_single_char_lines(text: str) -> str:
    lines = text.split("\n")
    non_empty = [ln.strip() for ln in lines if ln.strip()]
    if len(non_empty) < 10:
        return text
    short_cnt = sum(1 for ln in non_empty if len(ln) <= 2)
    if short_cnt / len(non_empty) < 0.55:
        return text
    out_blocks: list[str] = []
    cur: list[str] = []
    for ln in lines:
        s = ln.strip()
        if not s:
            if cur:
                out_blocks.append("".join(cur))
                cur = []
        else:
            if cur and re.search(r"[A-Za-z0-9]$", cur[-1]) and re.match(r"^[A-Za-z0-9]", s):
                cur.append(" " + s)
            else:
                cur.append(s)
    if cur:
        out_blocks.append("".join(cur))
    return "\n\n".join(out_blocks)


def normalize_text(text: str) -> str:
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text)
    t = CTRL_RE.sub("", t)
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    t = t.replace("◦", "〇").replace("◯", "〇").replace("○", "〇").replace("Ｏ", "〇")
    t = CN_YEAR_OCR_FIX_RE.sub(r"\1日", t)
    t = WATERMARK_RE.sub(" ", t)
    out_lines = []
    for line in t.split("\n"):
        line = MULTI_SPACE_RE.sub(" ", line).strip()
        if not line:
            out_lines.append("")
            continue
        if PURE_PAGE_NUM_RE.match(line):
            continue
        out_lines.append(line)
    res = re.sub(r"\n{3,}", "\n\n", "\n".join(out_lines)).strip()
    return collapse_single_char_lines(res)


def find_book_file(match_str: str) -> Path | None:
    if not ROOT.exists():
        return None
    for p in ROOT.rglob("*"):
        if p.is_file() and match_str in p.name:
            return p
    return None


def flatten_toc(toc: list[list[Any]]) -> list[dict[str, Any]]:
    out = []
    for item in toc or []:
        if len(item) >= 3 and isinstance(item[2], int) and item[2] > 0:
            title = clean_title(str(item[1]))
            if title:
                out.append({"level": int(item[0]), "title": title, "page": int(item[2])})
    out.sort(key=lambda x: (x["page"], x["level"]))
    return out


def extract_epub(meta: dict[str, Any], path: Path) -> None:
    out_file = PAGES_DIR / f"{meta['book_id']}.jsonl"
    print(f"[EXTRACT EPUB] {meta['book_id']} <- {path.name}")
    records = []
    with zipfile.ZipFile(path, "r") as z:
        opf_paths = [n for n in z.namelist() if n.lower().endswith(".opf")]
        ordered_files: list[str] = []
        if opf_paths:
            opf_path = opf_paths[0]
            opf_dir = os.path.dirname(opf_path)
            opf_soup = BeautifulSoup(z.read(opf_path), "xml")
            manifest = {}
            for item in opf_soup.find_all("item"):
                if item.get("id") and item.get("href"):
                    href = html.unescape(item["href"])
                    full = f"{opf_dir}/{href}".lstrip("/") if opf_dir else href
                    manifest[item["id"]] = full
            for itemref in opf_soup.find_all("itemref"):
                idref = itemref.get("idref")
                if idref in manifest:
                    ordered_files.append(manifest[idref])
        if not ordered_files:
            ordered_files = sorted(
                n for n in z.namelist() if n.lower().endswith((".xhtml", ".html", ".htm"))
            )
        current_vol = ""
        seq = 0
        namelist_set = set(z.namelist())
        for fpath in ordered_files:
            if fpath not in namelist_set:
                matches = [n for n in namelist_set if n.endswith(os.path.basename(fpath))]
                if not matches:
                    continue
                fpath = matches[0]
            raw = z.read(fpath)
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                content = raw.decode("gb18030", errors="replace")
            soup = BeautifulSoup(content, "lxml")
            for tag in soup(["script", "style"]):
                tag.decompose()
            title = ""
            h = soup.find(["h1", "h2", "h3"])
            if h:
                title = clean_title(h.get_text(" ", strip=True))
            if not title and soup.title:
                title = clean_title(soup.title.get_text(" ", strip=True))
            if re.search(r"第[一二三四五六七八九十]+卷", title):
                m_vol = re.search(r"第[一二三四五六七八九十]+卷", title)
                if m_vol:
                    current_vol = m_vol.group(0)
            blocks = []
            for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "div"]):
                if el.name == "div" and el.find(["p", "div", "h1", "h2", "h3", "h4", "li"]):
                    continue
                txt = normalize_text(el.get_text(" ", strip=True))
                if txt:
                    blocks.append(txt)
            text = "\n\n".join(blocks).strip()
            if len(text) < 20:
                continue
            seq += 1
            records.append({
                "page": seq, "volume": current_vol, "title": title, "text": text,
                "img_count": 0, "needs_ocr": False, "is_ocr": 0, "epub_file": fpath,
            })
    with out_file.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"  -> {len(records)} sections")


def extract_pdf(meta: dict[str, Any], path: Path) -> None:
    out_file = PAGES_DIR / f"{meta['book_id']}.jsonl"
    toc_file = PAGES_DIR / f"{meta['book_id']}.toc.json"
    print(f"[EXTRACT PDF] {meta['book_id']} <- {path.name}")
    doc = fitz.open(path)
    toc = flatten_toc(doc.get_toc())
    toc_file.write_text(json.dumps(toc, ensure_ascii=False, indent=2), encoding="utf-8")
    n = len(doc)
    ocr_needed = 0
    with out_file.open("w", encoding="utf-8") as f:
        for i in range(n):
            page = doc[i]
            text = normalize_text(page.get_text("text") or "")
            imgs = page.get_images(full=False)
            needs_ocr = len(text) < 30 and len(imgs) > 0
            if needs_ocr:
                ocr_needed += 1
            f.write(json.dumps({
                "page": i + 1, "text": text, "img_count": len(imgs),
                "needs_ocr": needs_ocr, "is_ocr": 0,
            }, ensure_ascii=False) + "\n")
    doc.close()
    print(f"  -> {n} pages, {ocr_needed} OCR, {len(toc)} TOC")


def _ocr_worker_batch(args: tuple[str, str, list[int], int, bool]) -> list[tuple[int, str]]:
    import glob as _glob
    import os as _os
    import sys as _sys
    _os.environ.setdefault("OMP_NUM_THREADS", "2")
    _os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
    book_id, pdf_path, page_nums, dpi, use_gpu = args
    import numpy as np
    import pymupdf as _fitz

    if use_gpu:
        sp = _os.path.join(_sys.prefix, "Lib", "site-packages", "nvidia")
        for d in _glob.glob(_os.path.join(sp, "*", "bin")):
            _os.environ["PATH"] = d + _os.pathsep + _os.environ.get("PATH", "")
            try:
                _os.add_dll_directory(d)
            except Exception:
                pass
        import onnxruntime as _ort
        if hasattr(_ort, "preload_dlls"):
            _ort.preload_dlls()

    import rapidocr_onnxruntime as _ro
    from rapidocr_onnxruntime import RapidOCR

    cfg_base = _os.path.dirname(_ro.__file__)
    det_m = _os.path.join(cfg_base, "models", "ch_PP-OCRv3_det_infer.onnx")
    cls_m = _os.path.join(cfg_base, "models", "ch_ppocr_mobile_v2.0_cls_infer.onnx")
    rec_m = _os.path.join(cfg_base, "models", "ch_PP-OCRv3_rec_infer.onnx")
    if use_gpu:
        ocr = RapidOCR(
            det_model_path=det_m, cls_model_path=cls_m, rec_model_path=rec_m,
            det_use_cuda=True, cls_use_cuda=True, rec_use_cuda=True,
            use_angle_cls=False, rec_batch_num=32,
        )
    else:
        ocr = RapidOCR(
            det_model_path=det_m, cls_model_path=cls_m, rec_model_path=rec_m,
            intra_op_num_threads=2, inter_op_num_threads=1,
            use_angle_cls=False, rec_batch_num=16,
        )
    doc = _fitz.open(pdf_path)
    results = []
    max_side = 1350
    for pnum in page_nums:
        try:
            page = doc[pnum - 1]
            rect = page.rect
            scale = dpi / 72.0
            longest = max(rect.width * scale, rect.height * scale, 1.0)
            if longest > max_side:
                scale = max_side / max(rect.width, rect.height, 1.0)
            pix = page.get_pixmap(matrix=_fitz.Matrix(scale, scale), colorspace=_fitz.csRGB, alpha=False)
            img_bgr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)[:, :, ::-1].copy()
            res, _ = ocr(img_bgr)
            txt = normalize_text("\n".join(item[1] for item in res if len(item) >= 2 and item[1])) if res else ""
        except Exception as e:
            txt = ""
            print(f"  [OCR ERR] {book_id} p.{pnum}: {e}", flush=True)
        results.append((pnum, txt))
    doc.close()
    return results


def run_ocr(dpi: int = 140, workers: int = 4, batch_size: int = 10, only: set[str] | None = None, use_gpu: bool = False) -> None:
    OCR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for meta in BOOKS:
        if meta["kind"] != "pdf":
            continue
        book_id = meta["book_id"]
        if only and book_id not in only:
            continue
        pages_file = PAGES_DIR / f"{book_id}.jsonl"
        if not pages_file.exists():
            continue
        pdf_path = find_book_file(meta["match"])
        if not pdf_path:
            continue
        cache_file = OCR_CACHE_DIR / f"{book_id}.jsonl"
        done_pages: dict[int, str] = {}
        if cache_file.exists():
            with cache_file.open("r", encoding="utf-8") as cf:
                for line in cf:
                    if line.strip():
                        obj = json.loads(line)
                        done_pages[int(obj["page"])] = obj["text"]
        todo = [
            int(json.loads(line)["page"])
            for line in pages_file.open("r", encoding="utf-8")
            if json.loads(line).get("needs_ocr") and int(json.loads(line)["page"]) not in done_pages
        ]
        if not todo:
            print(f"[OCR SKIP] {book_id}: 0 remaining (cached={len(done_pages)})")
            continue
        t0 = time.time()
        print(f"[OCR START] {book_id}: {len(todo)} pages (gpu={use_gpu}, workers={workers}, dpi={dpi})", flush=True)
        batches = [todo[i:i + batch_size] for i in range(0, len(todo), batch_size)]
        processed = 0
        with cache_file.open("a", encoding="utf-8") as cf:
            with ProcessPoolExecutor(max_workers=workers) as ex:
                for fut in as_completed([ex.submit(_ocr_worker_batch, (book_id, str(pdf_path), b, dpi, use_gpu)) for b in batches]):
                    batch_res = fut.result()
                    for pnum, txt in batch_res:
                        cf.write(json.dumps({"page": pnum, "text": txt}, ensure_ascii=False) + "\n")
                        processed += 1
                    cf.flush()
                    if processed % 50 == 0 or processed == len(todo):
                        el = time.time() - t0
                        rate = processed / max(el, 0.001)
                        eta = (len(todo) - processed) / max(rate, 0.001)
                        print(f"  [{book_id}] {processed}/{len(todo)} ({rate:.2f} p/s, el={el:.0f}s, eta={eta:.0f}s)", flush=True)
        print(f"[OCR DONE] {book_id}: {processed} pages in {time.time()-t0:.1f}s", flush=True)


def resolve_maoxuan_tier_vol(page: int, toc_vol: str) -> tuple[str, str, str]:
    if page >= 2045:
        return "T1-ext", "民间续编(静火版)", "第七卷(静火版)"
    elif page >= 1617:
        return "T1-ext", "民间续编(静火版)", "第六卷(静火版)"
    elif page >= 1211:
        return "T1", "官方选集", "第五卷"
    elif page >= 903:
        return "T1", "官方选集", "第四卷"
    elif page >= 647:
        return "T1", "官方选集", "第三卷"
    elif page >= 289:
        return "T1", "官方选集", "第二卷"
    elif page >= 19:
        return "T1", "官方选集", "第一卷"
    return "T1", "官方选集", toc_vol or "前页"


def classify_text_type(book_id: str, title: str, text: str, in_notes_section: bool) -> str:
    t_clean = clean_title(title)
    if EDITORIAL_TITLE_RE.match(t_clean) or any(k in t_clean for k in ["出版说明", "静火有言", "总目录", "编委会"]):
        return "编者按"
    if book_id == "nianpu":
        return "年谱条目"
    if book_id in ("xixing", "maoyuanxin"):
        return "回忆或纪实"
    if book_id in ("realstory", "hanliuji2020"):
        return "传记或解读"
    if in_notes_section:
        return "注释"
    first_lines = [ln.strip() for ln in text.split("\n") if ln.strip()][:3]
    if first_lines and NOTE_HEADER_RE.match(first_lines[0]):
        return "注释"
    # If chunk starts with 〔1〕 / [1] footnote marker in wengao, treat as 注释
    if book_id.startswith("wengao") and first_lines and re.match(r"^\s*(?:〔\d+〕|\[\d+\])", first_lines[0]):
        return "注释"
    # If chunk overwhelmingly consists of footnote items 〔1〕 ...
    all_lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if all_lines and sum(1 for ln in all_lines if NOTE_ITEM_RE.match(ln)) >= max(2, len(all_lines) // 2):
        return "注释"
    return "正文"


def reflow_paragraphs(text: str) -> list[str]:
    raw_paras = re.split(r"\n\s*\n", text.strip())
    paras: list[str] = []
    for rp in raw_paras:
        lines = [ln.strip() for ln in rp.split("\n") if ln.strip()]
        if not lines:
            continue
        merged = lines[0]
        for ln in lines[1:]:
            if (
                re.search(r"[。！？；：”’》）\]】…]$", merged)
                or len(ln) < 18
                or NOTE_HEADER_RE.match(ln)
                or re.match(r"^[一二三四五六七八九十\d]+[、.．)）]|^[〔\[(]\d+[〕\])]", ln)
                or NIANPU_ENTRY_DATE_RE.match(ln)
            ):
                merged += "\n" + ln
            else:
                if re.search(r"[A-Za-z0-9]$", merged) and re.match(r"^[A-Za-z0-9]", ln):
                    merged += " " + ln
                else:
                    merged += ln
        for sub in merged.split("\n"):
            sub = sub.strip()
            if sub:
                paras.append(sub)
    return paras


def split_blocks_to_chunks(paras: list[str], target: int = 520, max_len: int = 880, min_len: int = 80) -> list[str]:
    chunks: list[str] = []
    buf = ""
    for p in paras:
        if len(p) > max_len:
            if buf:
                chunks.append(buf.strip())
                buf = ""
            sents = re.split(r"(?<=[。！？；])", p)
            sbuf = ""
            for s in sents:
                if not s:
                    continue
                if len(sbuf) + len(s) > max_len and len(sbuf) >= min_len:
                    chunks.append(sbuf.strip())
                    sbuf = s
                else:
                    sbuf += s
            if sbuf.strip():
                chunks.append(sbuf.strip())
            continue
        if len(buf) + len(p) + 1 <= target:
            buf = (buf + "\n" + p).strip() if buf else p
        else:
            if len(buf) >= min_len:
                chunks.append(buf.strip())
                buf = p
            elif len(buf) + len(p) + 1 <= max_len:
                buf = (buf + "\n" + p).strip() if buf else p
            else:
                if buf:
                    chunks.append(buf.strip())
                buf = p
    if buf.strip():
        if chunks and len(buf) < min_len and len(chunks[-1]) + len(buf) + 1 <= max_len:
            chunks[-1] = chunks[-1] + "\n" + buf.strip()
        else:
            chunks.append(buf.strip())
    return chunks


def chunk_nianpu_section(sec_obj: dict[str, Any], meta: dict[str, Any]) -> list[dict[str, Any]]:
    title = clean_title(sec_obj.get("title", ""))
    vol = clean_title(sec_obj.get("volume", ""))
    pnum = int(sec_obj["page"])
    text = normalize_text(sec_obj.get("text", ""))
    if len(text) < 25:
        return []

    is_editorial = bool(EDITORIAL_TITLE_RE.match(title) or any(k in title for k in ["出版说明", "总目录", "编委会"]))
    m_yr = NIANPU_TITLE_YEAR_RE.search(title)
    base_year = m_yr.group(1) if m_yr else ""
    cur_date = base_year
    cur_month = ""

    paras = reflow_paragraphs(text)
    out: list[dict[str, Any]] = []
    # Split by date entries to preserve exact YYYY-MM-DD
    groups: list[tuple[str, list[str]]] = []
    cur_paras: list[str] = []
    for p in paras:
        if base_year:
            md = NIANPU_ENTRY_DATE_RE.match(p)
            if md:
                mo = int(md.group(1))
                da = int(md.group(2)) if md.group(2) else None
                if 1 <= mo <= 12:
                    if cur_paras:
                        groups.append((cur_date, cur_paras))
                        cur_paras = []
                    cur_month = f"{mo:02d}"
                    if da and 1 <= da <= 31:
                        cur_date = f"{base_year}-{mo:02d}-{da:02d}"
                    else:
                        cur_date = f"{base_year}-{mo:02d}"
            elif p.startswith("同月") and cur_month:
                if cur_paras:
                    groups.append((cur_date, cur_paras))
                    cur_paras = []
                cur_date = f"{base_year}-{cur_month}"
        cur_paras.append(p)
    if cur_paras:
        groups.append((cur_date, cur_paras))

    # Merge tiny consecutive same-year groups or keep date accurate
    idx = 0
    buf_date = ""
    buf_paras: list[str] = []
    buf_len = 0

    def flush() -> None:
        nonlocal idx, buf_paras, buf_len, buf_date
        if not buf_paras:
            return
        for piece in split_blocks_to_chunks(buf_paras, target=520, max_len=880, min_len=60):
            if len(piece) < 25:
                continue
            out.append({
                "id": f"nianpu_{pnum}_{idx}",
                "book_id": "nianpu",
                "book": meta["book"],
                "tier": meta["tier"],
                "source_type": meta["source_type"],
                "text_type": "编者按" if is_editorial else "年谱条目",
                "volume": vol,
                "title": title,
                "date": buf_date,
                "page": pnum,
                "is_ocr": 0,
                "text": piece,
            })
            idx += 1
        buf_paras = []
        buf_len = 0

    for gdate, gparas in groups:
        glen = sum(len(x) for x in gparas)
        # Keep separate chunk if month changes and buffer already reasonable
        if buf_paras and buf_len >= 220 and gdate[:7] != buf_date[:7]:
            flush()
        if buf_paras and buf_len + glen > 680:
            flush()
        if not buf_paras:
            buf_date = gdate
        buf_paras.extend(gparas)
        buf_len += glen
    flush()
    return out


def chunk_pdf_book(meta: dict[str, Any], pages: list[dict[str, Any]], toc: list[dict[str, Any]], ocr_map: dict[int, str]) -> list[dict[str, Any]]:
    book_id = meta["book_id"]

    # Clean TOC titles and keep article-level entries
    clean_toc: list[dict[str, Any]] = []
    for e in toc:
        t = clean_title(e["title"])
        if t:
            clean_toc.append({"level": e["level"], "title": t, "page": int(e["page"])})
    clean_toc.sort(key=lambda x: (x["page"], x["level"]))

    # Separate volume markers
    vol_entries = [
        e for e in clean_toc
        if re.search(r"第[一二三四五六七八九十\d]+[卷册部]", e["title"]) and e["level"] <= 2
    ]

    # Build article ranges using TOC (leaf / article starts)
    # Deduplicate same-page same-level: prefer deepest entry as article title on that page
    by_page: dict[int, list[dict[str, Any]]] = {}
    for e in clean_toc:
        by_page.setdefault(e["page"], []).append(e)

    article_starts: list[tuple[int, str]] = []
    for pg in sorted(by_page.keys()):
        chosen = max(by_page[pg], key=lambda x: x["level"])
        article_starts.append((pg, chosen["title"]))

    max_page = max((int(p["page"]) for p in pages), default=0)
    page_map: dict[int, dict[str, Any]] = {int(p["page"]): p for p in pages}

    # Build segments: (start_page, end_page, title)
    segments: list[tuple[int, int, str]] = []
    if article_starts:
        if article_starts[0][0] > 1:
            segments.append((1, article_starts[0][0] - 1, ""))
        for i, (sp, title) in enumerate(article_starts):
            ep = article_starts[i + 1][0] - 1 if i + 1 < len(article_starts) else max_page
            if ep >= sp:
                segments.append((sp, ep, title))
    else:
        segments.append((1, max_page, ""))

    def lookup_vol(pg: int) -> str:
        cur = ""
        for e in vol_entries:
            if e["page"] <= pg:
                cur = e["title"]
            else:
                break
        return cur

    out: list[dict[str, Any]] = []
    global_idx = 0

    for sp, ep, raw_title in segments:
        # Collect pages belonging to this article, merging across page breaks
        art_paras: list[tuple[int, int, str]] = []  # (page, is_ocr, text)
        for pg in range(sp, ep + 1):
            obj = page_map.get(pg)
            if not obj:
                continue
            txt = obj.get("text", "")
            is_ocr = 0
            if pg in ocr_map and len(ocr_map[pg].strip()) > len(txt.strip()):
                txt = ocr_map[pg]
                is_ocr = 1
            txt = normalize_text(txt)
            if len(txt) < 15:
                continue
            for p in reflow_paragraphs(txt):
                if p:
                    art_paras.append((pg, is_ocr, p))

        if not art_paras:
            continue

        # Parse article date strictly from title + first ~240 chars of article
        head_sample = raw_title + "\n" + "\n".join(x[2] for x in art_paras[:5])[:260]
        max_yr = 2026 if book_id in ("hanliuji2020", "maoyuanxin", "realstory") else 1976
        art_date = parse_header_date(head_sample, min_year=1893, max_year=max_yr)

        # Split inside article into (page, is_ocr, text_type, title, date, para)
        in_notes = False
        cur_title = raw_title
        cur_date = art_date
        force_type: str | None = None

        grouped: list[tuple[str, str, str, int, int, list[str]]] = []  # (title, date, ttype, start_pg, is_ocr, paras)
        cur_buf: list[str] = []
        cur_start_pg = art_paras[0][0]
        cur_any_ocr = 0
        cur_ttype = classify_text_type(book_id, cur_title, art_paras[0][2], False)

        def flush_group() -> None:
            if cur_buf:
                grouped.append((cur_title, cur_date, cur_ttype, cur_start_pg, cur_any_ocr, list(cur_buf)))
                cur_buf.clear()

        for pg, is_ocr, p in art_paras:
            # Check embedded appendix override (e.g. Maoxuan v3 p.827 决议)
            for emb_bid, lo, hi, emb_title, emb_date, emb_type, emb_pat in EMBEDDED_HEADINGS:
                if book_id == emb_bid and lo <= pg <= hi and re.search(emb_pat, p) and cur_title != emb_title:
                    # Also back-detect if we are already deep inside the appendix (e.g. 六届七中全会在此宣布)
                    flush_group()
                    cur_title = emb_title
                    cur_date = emb_date
                    force_type = emb_type
                    in_notes = False
                    cur_start_pg = pg
                    cur_any_ocr = is_ocr
                    cur_ttype = emb_type

            # Special fix for Maoxuan v3 missing appendix title page (p.815-840):
            # detect "六届七中全会" / "关于若干历史问题的决议" content even if heading page was blank
            if book_id == "maoxuan" and 818 <= pg <= 840 and ("扩大的六届七中全会" in p or "关于若干历史问题的决议" in p):
                if cur_title != "附录：关于若干历史问题的决议":
                    flush_group()
                    cur_title = "附录：关于若干历史问题的决议"
                    cur_date = "1945-04-20"
                    force_type = "编者按"
                    in_notes = False
                    cur_start_pg = pg
                    cur_any_ocr = is_ocr
                    cur_ttype = "编者按"

            # Detect note section transition inside T1/T1-ext articles
            if book_id in ("maoxuan", "wenji", "junshi", "wengao1", "shici"):
                if NOTE_HEADER_RE.match(p):
                    flush_group()
                    in_notes = True
                    cur_start_pg = pg
                    cur_any_ocr = is_ocr
                    cur_ttype = "注释"
                    cur_buf.append(p)
                    continue
                if in_notes and len(p) > 20 and not NOTE_ITEM_RE.match(p) and not p.startswith("—") and cur_buf:
                    # Stay in notes unless it looks like a clear new section/body header (conservative: keep notes to end of article)
                    pass

            next_ttype = force_type if force_type else classify_text_type(book_id, cur_title, p, in_notes)
            if cur_buf and next_ttype != cur_ttype:
                flush_group()
                cur_start_pg = pg
                cur_any_ocr = is_ocr
                cur_ttype = next_ttype

            if not cur_buf:
                cur_start_pg = pg
                cur_any_ocr = is_ocr
                cur_ttype = next_ttype
            else:
                cur_any_ocr = max(cur_any_ocr, is_ocr)
            cur_buf.append(p)

        flush_group()

        for g_title, g_date, g_ttype, g_pg, g_ocr, g_paras in grouped:
            # Join & split cleanly across paragraphs within the same article & text_type
            # Re-check note chunks if unflagged
            for piece in split_blocks_to_chunks(g_paras, target=520, max_len=880, min_len=80):
                if len(piece) < 25:
                    continue
                tier = meta["tier"]
                source_type = meta["source_type"]
                vol = lookup_vol(g_pg)
                if book_id == "maoxuan":
                    tier, source_type, vol = resolve_maoxuan_tier_vol(g_pg, vol)
                elif book_id == "wengao1":
                    vol = "第一册"

                # Refine chunk-level text_type for edge cases (e.g. footnote-only blocks)
                final_ttype = g_ttype
                if final_ttype == "正文":
                    final_ttype = classify_text_type(book_id, g_title, piece, False)

                global_idx += 1
                out.append({
                    "id": f"{book_id}_{g_pg}_{global_idx}",
                    "book_id": book_id,
                    "book": meta["book"],
                    "tier": tier,
                    "source_type": source_type,
                    "text_type": final_ttype,
                    "volume": clean_title(vol),
                    "title": clean_title(g_title),
                    "date": g_date,
                    "page": g_pg,
                    "is_ocr": g_ocr,
                    "text": piece,
                })

    return out


def run_chunk() -> None:
    out_path = CORPUS_DIR / "chunks.jsonl"
    stats: dict[str, dict[str, Any]] = {}
    total_chunks = 0
    total_chars = 0

    with out_path.open("w", encoding="utf-8") as out:
        for meta in BOOKS:
            book_id = meta["book_id"]
            pages_file = PAGES_DIR / f"{book_id}.jsonl"
            if not pages_file.exists():
                print(f"[CHUNK SKIP] {book_id}: missing {pages_file}")
                continue
            pages = [json.loads(line) for line in pages_file.open("r", encoding="utf-8") if line.strip()]
            ocr_map: dict[int, str] = {}
            cache_file = OCR_CACHE_DIR / f"{book_id}.jsonl"
            if cache_file.exists():
                for line in cache_file.open("r", encoding="utf-8"):
                    if line.strip():
                        obj = json.loads(line)
                        ocr_map[int(obj["page"])] = obj["text"]

            if meta["kind"] == "epub":
                records = []
                for sec in pages:
                    records.extend(chunk_nianpu_section(sec, meta))
            else:
                toc_file = PAGES_DIR / f"{book_id}.toc.json"
                toc = json.loads(toc_file.read_text(encoding="utf-8")) if toc_file.exists() else []
                records = chunk_pdf_book(meta, pages, toc, ocr_map)

            type_counts: dict[str, int] = {}
            b_chars = 0
            b_ocr = 0
            b_dated = 0
            for r in records:
                out.write(json.dumps(r, ensure_ascii=False) + "\n")
                b_chars += len(r["text"])
                b_ocr += r["is_ocr"]
                if r["date"]:
                    b_dated += 1
                type_counts[r["text_type"]] = type_counts.get(r["text_type"], 0) + 1
            total_chunks += len(records)
            total_chars += b_chars
            stats[book_id] = {
                "book": meta["book"], "tier": meta["tier"],
                "chunks": len(records), "chars": b_chars,
                "ocr_chunks": b_ocr, "dated_chunks": b_dated,
                "text_types": type_counts,
            }
            print(f"[CHUNK] {book_id:12s} | chunks={len(records):5d} | chars={b_chars:9,d} | dated={100*b_dated/max(len(records),1):4.0f}% | types={type_counts}")

    (CORPUS_DIR / "corpus_stats.json").write_text(
        json.dumps({"total_chunks": total_chunks, "total_chars": total_chars, "books": stats}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[CHUNK DONE] total_chunks={total_chunks:,}, total_chars={total_chars:,} -> {out_path}")


def extract_txt(meta: dict[str, Any], path: Path) -> None:
    out_file = PAGES_DIR / f"{meta['book_id']}.jsonl"
    print(f"[EXTRACT TXT] {meta['book_id']} <- {path.name}")
    raw = path.read_bytes()
    content = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            content = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not content:
        content = raw.decode("gb18030", errors="replace")
    text = normalize_text(content)
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    sections = []
    buf: list[str] = []
    blen = 0
    for p in paras:
        if buf and blen + len(p) > 2200:
            sections.append("\n\n".join(buf))
            buf = [p]
            blen = len(p)
        else:
            buf.append(p)
            blen += len(p)
    if buf:
        sections.append("\n\n".join(buf))
    with out_file.open("w", encoding="utf-8") as f:
        for i, sec in enumerate(sections, 1):
            f.write(json.dumps({"page": i, "text": sec, "img_count": 0, "needs_ocr": False, "is_ocr": 0}, ensure_ascii=False) + "\n")
    print(f"  -> {len(sections)} sections, {len(text):,} chars")


def main() -> None:
    global ROOT, CORPUS_DIR, PAGES_DIR, OCR_CACHE_DIR
    parser = argparse.ArgumentParser()
    parser.add_argument("--step", choices=["extract_text", "ocr", "chunk", "all"], default="chunk")
    parser.add_argument("--dpi", type=int, default=140)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--books-dir", default=str(ROOT), help="Directory containing user-provided books")
    parser.add_argument("--corpus-dir", default=str(CORPUS_DIR), help="Output corpus directory")
    parser.add_argument("--only", default="", help="Comma-separated book_ids to extract/ocr")
    parser.add_argument("--gpu", action="store_true", help="Enable CUDAExecutionProvider for RapidOCR")
    args = parser.parse_args()
    only_set = {x.strip() for x in args.only.split(",") if x.strip()} or None

    ROOT = Path(args.books_dir).resolve()
    CORPUS_DIR = Path(args.corpus_dir).resolve()
    PAGES_DIR = CORPUS_DIR / 'raw_pages'
    OCR_CACHE_DIR = CORPUS_DIR / 'ocr_cache'
    PAGES_DIR.mkdir(parents=True, exist_ok=True)
    OCR_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    if args.step in ("extract_text", "all"):
        for meta in BOOKS:
            if only_set and meta["book_id"] not in only_set:
                continue
            p = Path(meta["path"]) if meta.get("path") else find_book_file(meta["match"])
            if not p or not p.exists():
                print(f"[MISSING] {meta['book_id']} ({meta.get('path') or meta['match']})")
                continue
            if meta["kind"] == "epub":
                extract_epub(meta, p)
            elif meta["kind"] == "txt":
                extract_txt(meta, p)
            else:
                extract_pdf(meta, p)

    if args.step in ("ocr", "all"):
        run_ocr(dpi=args.dpi, workers=args.workers, batch_size=args.batch_size, only=only_set, use_gpu=args.gpu)

    if args.step in ("chunk", "all"):
        run_chunk()


if __name__ == "__main__":
    main()

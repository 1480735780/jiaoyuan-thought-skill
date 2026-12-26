<div align="center">
  <img src="./assets/cover.png" alt="教员的思想 Skill" width="220" />
  <h1>教员的思想 Skill（<code>jiaoyuan-thought</code>）</h1>
  <p>
    <img src="https://img.shields.io/badge/Version-v0.0.1-8f140c?style=flat-square" alt="Version">
    <img src="https://img.shields.io/badge/License-MIT-c99745?style=flat-square" alt="License: MIT">
    <img src="https://img.shields.io/badge/AgentSkills-Compatible-8f140c?style=flat-square" alt="AgentSkills Compatible">
    <img src="https://img.shields.io/badge/Hybrid_Recall-BM25_%2B_BGE--M3-5a120d?style=flat-square" alt="Hybrid Recall">
  </p>
  <p><em>“雄关漫道真如铁，而今迈步从头越。”</em><br/>
  <sub>—— 毛泽东《忆秦娥·娄山关》（1935 年 2 月）</sub></p>
  <p><em>“天地转，光阴迫。一万年太久，只争朝夕。”</em><br/>
  <sub>—— 毛泽东《满江红·和郭沫若同志》（1963 年 1 月）</sub></p>
</div>

<div align="center">
  <strong>献给 12 月 26 日 · 以实事求是拆现代之局，以原典考据守事实之本</strong><br/>
  <sub>没有调查就没有发言权；能断就断，该问才问；拿原典作证据，拿实践作裁判。</sub>
</div>

<br/>

这是一个把 **毛泽东思想方法论** 与 **本地分级原典混合检索引擎** 结合在一起的开源 Agent Skill（`v0.0.1`），兼容 **Antigravity / Codex / Claude Code** 及所有支持 `SKILL.md` 开放标准的客户端。

它**不是**背诵语录的复读机，也**不是**第一人称角色扮演器。它只干两件事：
1. **拆局**：摆清事实 → 戳破表象 → 抓主要矛盾 → 给出可执行的 **「破局思路」** → 落到唯一中心任务和苏格拉底式追问。
2. **考据**：引用原话、查时间线、找诗词意象、排查伪语录时，先查本地 SQLite + 向量混合索引，给足书名、卷/篇名、日期、权威层级（`T1 / T1-ext / T2 / T3`）与 `text_type`（区分“教员本人正文”与“编者注释/按语”），查不到绝不编造。

<p align="center"><sub><em>“牢骚太盛防肠断，风物长宜放眼量。” —— 《七律·和柳亚子先生》（1949 年 4 月）</em></sub></p>

---

## 与现有开源项目的关系与特色

本项目站在两个优秀开源项目的肩膀上并做了系统融合与升级：
- 吸收了 **`Maoxuan-Changzheng`** 的调查前置、矛盾重构、12 个心智模型、5 种错误模式照妖镜与苏格拉底式反问；
- 吸收了 **`xinqingnian-maoxuan-skill`** 的信息充分度决策门、8 站按需方法卡调用链、0 级安全熔断与误用红线；
- **本项目新增特色**：
  1. **本地双索引 + 混合召回引擎**：`SQLite FTS5 (jieba BM25 + trigram 精确核验)` + 可选 `OpenAI 兼容 Embedding API（默认硅基流动 BAAI/bge-m3）` RRF 融合；**无 API Key 或离线时自动优雅降级**为 BM25 + `modern_terms.json` 现代词→原典词扩展。
  2. **四段骨架（独立「破局思路」板块）**：不只分析道理，还直接给出 3–4 步可照着干的教员式破局打法。
  3. **T1 / T1-ext / T2 / T3 权威分层 + `text_type` 六分类**：严格隔离“教员本人正文”与“注释/编者按/回忆录/传记/现代解读”。
  4. **跨书去重 + 已核验金句库 + 伪语录辟谣库 + 历史争议坦荡规则**。
  5. **《军事文集》与《诗词集》专库用法 + 单文件 HTML 复盘报告规范**。

---

## 目录结构

```text
jiaoyuan-thought-skill/
├── SKILL.md                          # 核心入口（触发规则、工作流、四段骨架、硬红线）
├── LICENSE                           # MIT License
├── requirements.txt                  # Python 依赖（OCR 依赖按需选装）
├── .env.example                      # Embedding API 环境变量模板（零密钥）
├── resources/
│   ├── config.example.json           # 可移植配置模板
│   ├── config.json                   # 默认相对路径配置
│   └── modern_terms.json             # 现代词 → 原典词同义扩展表
├── references/                       # 9 份按需加载参考卡
│   ├── 01-methodology-cards.md       # 8 站工作卡 + 12 模型 + 5 种错误模式
│   ├── 02-reasoning-and-style.md     # 适度教员式犀利通俗文风与对照示范
│   ├── 03-intake-and-socratic.md     # 信息充分度决策门（C 类豁免）与苏格拉底追问
│   ├── 04-risks-and-boundaries.md    # 0 级安全熔断、误用红线、三层出处规范
│   ├── 05-corpus-and-tiers.md        # 权威分层、检索技巧与版本重叠说明
│   ├── 06-military-and-poetry.md     # 《军事文集》与《诗词集》特色用法
│   ├── 07-html-report-spec.md        # 可选单文件 HTML 复盘报告规范
│   ├── 08-verified-quotes.md         # 已核验高频金句速查库
│   └── 09-pseudo-quotes-and-history.md # 伪语录辟谣库与历史争议话题规则
├── scripts/
│   ├── search_corpus.py              # 本地混合检索 & 精确核验 & doctor 自检 CLI
│   ├── build_corpus.py               # 通用语料抽取/清洗/分篇/可选 OCR 脚本
│   ├── build_index.py                # SQLite FTS5 双索引 + 跨书去重构建脚本
│   └── build_embeddings.py           # OpenAI 兼容 Embedding API 向量建库（断点续传）
└── docs/
    └── eval-cases.md                 # 8 题盲测题集与评分标准
```

> **版权与安全声明**：本仓库**不包含**任何受版权保护的书籍原文（PDF/EPUB/TXT）、生成的 `corpus.db` / `embeddings.npy` 或任何 API Key。用户需自行准备合法获取的电子书并在本地建库。

---

## 快速安装

### 1. 安装 Skill 本身（不建库也能用方法论拆局模式）

- **Codex**：放到 `~/.codex/skills/jiaoyuan-thought/`
- **Claude Code**：放到 `~/.claude/skills/jiaoyuan-thought/`（或项目内 `.claude/skills/`）
- **Antigravity**：放到 `~/.gemini/config/skills/jiaoyuan-thought/`（或工作区 `.agents/skills/`）

```bash
git clone https://github.com/1480735780/jiaoyuan-thought-skill.git ~/.codex/skills/jiaoyuan-thought
```

### 2. （推荐）自建本地原典检索库

1. 安装 Python 依赖：
   ```bash
   pip install -r requirements.txt
   # 若包含扫描版 PDF 需要本地 OCR，再额外安装：
   # pip install rapidocr_onnxruntime onnxruntime
   ```
2. 把你合法持有的电子书（EPUB / PDF / TXT）放进 `./books/`（支持自动匹配《毛选》《文集》《军事文集》《年谱》《建国以来文稿》《诗词集》《书信选集》《早期文稿》《西行漫记》等常见文件名）。
3. 抽取、清洗、分篇并构建 SQLite FTS5 双索引：
   ```bash
   python scripts/build_corpus.py --books-dir ./books --corpus-dir ./corpus --step all
   python scripts/build_index.py --corpus-dir ./corpus
   ```
4. **（可选）开启 `BGE-M3` 语义向量混合召回**：
   ```bash
   cp .env.example corpus/.env
   # 编辑 corpus/.env 填入 EMBED_API_KEY（兼容任意 OpenAI /v1/embeddings 接口）
   python scripts/build_embeddings.py --corpus-dir ./corpus --test
   python scripts/build_embeddings.py --corpus-dir ./corpus --batch-size 32 --sleep 0.5
   ```
   > 免费额度推荐硅基流动的 `BAAI/bge-m3`（1024 维，支持 8192 tokens 与中英混合查询）。建索引与查询必须使用同一个模型；切换模型后脚本会自动校验报错提醒重建。
5. 运行自检：
   ```bash
   python scripts/search_corpus.py doctor
   ```

---

## 常用检索命令

```bash
# 混合召回（无 Key 或离线自动降级为 BM25 + 现代词扩展）
python scripts/search_corpus.py search "团队互相甩锅不敢担责" --tier T1 --type 正文 --top 5

# 精确引文核验 / 伪语录排查
python scripts/search_corpus.py exact "没有调查就没有发言权"

# 《年谱》时间线追踪
python scripts/search_corpus.py timeline "统一战线" --year-from 1935 --year-to 1945 --top 8

# 诗词 / 军事专库
python scripts/search_corpus.py poem "雄关漫道真如铁" --exact
python scripts/search_corpus.py search "集中优势兵力" --book junshi --top 5
```

---

## 支持语料与参考书目（作者本地实测 44 册 / 约 1,978 万净字数）

> 仓库本身不含受版权保护的书籍原文。以下为 `build_corpus.py` 默认支持识别与分层、且作者在本地已完成全量建库实测的 **44 册书目清单**（50,490 个分块、约 1,978 万净字数）：

| 权威层级 | 收录书目 | 册数 | 说明 |
| :--- | :--- | :---: | :--- |
| **`T1` 官方一手文献** | 《毛泽东年谱（全九卷）》《建国以来毛泽东文稿（第 1–20 册全套）》《毛泽东文集（全八卷）》《毛泽东军事文集（1–6 卷）》《毛泽东选集（第 1–5 卷）》《毛泽东早期文稿》《毛泽东书信选集》《毛泽东读社会主义政治经济学批注和谈话（上/下册）》《毛泽东诗词集》 | **29 册** | 优先作为原典依据与时间线锚点（正文与注释已自动分离） |
| **`T1-ext` 续编与历史语录本** | 《毛泽东选集（第 6–7 卷·静火版）》《毛主席语录（1966 年版）》 | **2 组** | 引用时显式标注来源性质，便于溯源与辟谣 |
| **`T2` 官方传记、档案与回忆** | 《毛泽东传（第 1–6 册）》《苏联解密档案选：毛泽东著作》《西行漫记（红星照耀中国）》《毛泽东品评四大名著》《毛远新的回忆（学习文辑·试编本）》《毛泽东读评五部古典小说》 | **11 册** | 交叉印证与历史现场补充，不混作教员本人原话 |
| **`T3` 第三方研究与现代解读** | 《毛泽东读书笔记解析》《毛泽东：真实的故事》《中国社会各阶级分析（2020·寒流急）》 | **3 册** | 仅作视角参考，与一手原著严格隔离 |

---

## 致谢与声明

- 致敬方法论灵感来源：`Maoxuan-Changzheng`、`xinqingnian-maoxuan-skill`
- 本项目仅用于个人学习、历史研究与现代问题分析方法探讨；谈及历史事件保持坦荡、实事求是，严格区分历史研究与现实建设性行动。
- 协议：**MIT License**

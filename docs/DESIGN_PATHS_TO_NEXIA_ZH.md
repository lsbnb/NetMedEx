# 設計：把 Path Finder 選定的路徑逐段交給 NEXIA

狀態：草稿，待確認（2026-12-08）

## 1. 目標與範圍

**目標**：使用者在 Path Finder（Find Paths／Find Bridges）找到並高亮的 2–5 hop 路徑，NEXIA 能逐段看到每一段的關係、方向、支持文獻與原文引述，並以這些文獻的摘要逐段驗證與引用。

**不做**（都已實測有害或證據不足，見第 8 節）：
- 不把 `max_hops` 傳給自動檢索，不開啟 3–5 hop 的自動路徑搜尋。
- 不擴大跨文獻橋接的保留名額，不把橋接偵測自動擴到 3–5 hop。
- 不改預設的 Layer 回覆格式，不改檢索排序。

原則：**只處理使用者明確選定的路徑**。這些路徑是人挑的，不是系統猜的，所以不會出現過去實驗中「自動塞進的路徑和文獻排擠掉好文獻」的問題。

## 2. 現況

| 環節 | 現在的行為 | 問題 |
|---|---|---|
| 前端 `visible_subnetwork` | 有變暗效果的路徑高亮時，送出 `spotlight_paths`：每條路徑只有節點**名稱** | 沒有圖譜節點 ID，後端無法逐段取證據 |
| chat.py 一般提問 | 完全不讀 `spotlight_paths` | 使用者找到的路徑，NEXIA 看不到 |
| chat.py「依畫面綜合回答」 | 把路徑寫成一行行名稱（「Highlighted Pathways on Screen」） | 沒有每段的關係、方向、PMID、引述 |
| 可見節點上限 | 超過 60 個時依度數截斷（`MAX_DISPLAYED_CONTEXT_NODES`） | 路徑上的節點可能被截掉 |
| 自動檢索 | `max_hops` 固定為 2，不產生 3 hop 以上路徑 | 維持不變（見第 1 節） |

Path Finder 的高亮資料其實已經帶有圖譜節點 ID（`raw`）、名稱與邊 ID（`webapp/callbacks/node_connect.py` 的 `_build_highlight_paths_and_pills`），只是前端送往聊天時丟掉了。

## 3. 改動後的資料流

### 3.1 前端（`webapp/assets/clientside_scripts_v10.js`）
`visible_subnetwork` 新增欄位 `selected_paths`：
```json
[{"raw": ["MESH:D017255_Chemical", "102_Gene", "351_Gene", "406901_Gene"],
  "names": ["acitretin", "adam 10", "abeta", "mir-107"],
  "source": "find_paths"}]
```
- 來源：畫布上目前作用中的非聊天路徑（與 `spotlight_paths` 相同的篩選），最多 10 條，依畫面順序。
- 保留舊欄位 `spotlight_paths`，維持相容。

### 3.2 圖譜層（`netmedex/graph_rag.py`）
新增公開方法 `describe_selected_paths(paths) -> list[dict]`，每條路徑回傳：
- **每一段**：兩端名稱、依記錄方向排列的關係、`DIRECTIONAL`／`SYMMETRIC`、選定的 PMID 與原文引述、信心值、該邊的全部 PMID、方向衝突（沿用 `_select_edge_support` 與 `_format_path` 現有邏輯）。
- **整條路徑的標記**（都由圖譜資料直接算出，不靠模型判斷）：
  - `single_paper`：有一篇 PMID 同時支持所有段。
  - `cross_paper`：沒有任何一篇 PMID 涵蓋所有段，也就是跨文獻串聯。這是把現有 `_is_cross_paper_bridge` 的 2-hop 定義推廣到 n hop，只用在使用者選定的路徑上。
  - `same_sentence_hops`：哪幾段的引述是同一篇的同一句（沿用已寫好的 `_sentence_fingerprint`）。同一句拆出來的段，不算跨文獻證據。
  - `weakest_hop`：依序取 沒有引述的段 → `SYMMETRIC`（只有關聯）→ 信心值最低的段。
  - `missing_edge`：圖譜中已經沒有這條邊（例如 Undo 之後），該段標示為無證據。

### 3.3 聊天層（`netmedex/chat.py`）

**何時使用**（建議的預設，見第 9 節待決定 1）：有 `selected_paths`，而且符合下列任一條件：
- (a) 是「依畫面綜合回答」；
- (b) 問題指涉畫面或路徑（沿用 `_refers_to_displayed_graph`，加入「路徑、這條、這些路徑、path(s)」等詞）；
- (c) 問題提到任一路徑上的實體。

都不符合時不注入，避免使用者問了無關的問題，卻被畫面上殘留的路徑干擾。

**圖譜 context**：在現有的 Knowledge Graph Structure 前面加一個 `USER-SELECTED PATHS` 區塊（格式見第 4 節）。

**文獻 context**：沿用現有的 `_context_with_bridge_papers`「Top-K 完全不動、往後附加」機制：
- 每一段取它選定的 PMID；已在 Top-K 裡的不重複加入。
- 優先補「整條鏈中還沒有任何摘要支持的段」。
- 上限 `MAX_SELECTED_PATH_PAPERS = 6`（新常數，與自動橋接的 `MAX_BRIDGE_PAPERS=3` 分開）。
- 每篇附加的摘要標註它支持哪一段，例如「Hop 3 of selected path 1: abeta —[related_to]→ mir-107」。

**可見節點上限**：截斷到 60 個時，路徑上的節點一律保留，剩下的名額再依度數排。

**提示規則**：只有在區塊存在時才注入（第 5 節），預設系統提示一字不變。

## 4. 區塊格式（以使用者 AD session 的實際路徑為例）

```
USER-SELECTED PATHS (chosen by the user in Path Finder; discuss each one):
P1 [4 hops; cross-paper chain: no single paper reports every hop]
  Hop 1: acitretin --[upregulates, DIRECTIONAL]--> adam 10 [PMID:37212107] {EVIDENCE: "...induce the expression of ADAM 10 gene, the alpha-secretase of human amyloid-beta protein precursor"}
  Hop 2: adam 10 --[decreases, DIRECTIONAL]--> abeta [PMID:37212107] {EVIDENCE: (same sentence as Hop 1)}
  Hop 3: abeta --[related_to, SYMMETRIC]--> mir-107 [PMID:37686720] {EVIDENCE: "Circulating levels of let-7g-5p, miR-107, and miR-144-3p were associated with overall diet quality... In silico analysis showed..."}
  Hop 4: mir-107 --[associated_with, SYMMETRIC]--> amci [PMID:34366343] {EVIDENCE: "A prediction model comprising these five miRNAs showed outstanding accuracy (81.25%) to discriminate aMCI"}
  Same sentence: Hop 1 and Hop 2 are read off one sentence of PMID:37212107 (one finding).
  Weakest hop: Hop 3 (association only; the link to abeta comes from in-silico analysis).
```

這是使用者截圖中實際高亮的一條路徑，正好說明區塊的價值：
- 圖上看起來是「藥物 → 酶 → 病理 → miRNA → 臨床表型」的五節點機制；
- 其實：
  - 前兩段是同一篇論文的同一句話；
  - 第三段是另一篇綜述裡的飲食關聯加計算預測；
  - 第四段是第三篇論文的生物標記預測模型；
- 所以它是「一個發現 ＋ 一個計算預測的關聯 ＋ 一個標記關聯」的跨文獻假說，不是已確立的機制。

上一輪示範案例中，階梯格式正是把這條鏈誤寫成「可檢驗的治療軸」。

## 5. 提示規則（草稿，英文，只在區塊存在時注入）

```
USER-SELECTED PATH RULES:
1. Discuss every path in USER-SELECTED PATHS, in order, written as `A —[relation]→ B —[relation]→ C` with the exact node names so each line stays clickable.
2. Cite the PMID given for each hop. If a hop has no quote or is marked missing, say that this hop has no supporting sentence.
3. Say in plain words what kind of path it is: one paper reports the whole chain; or the chain joins findings from different papers, which makes it a hypothesis to test rather than an established mechanism. Hops read off the same sentence count as one finding.
4. Name the weakest hop and why. A chain is never stronger than its weakest hop: if any hop is an association, the whole chain is an association.
5. Do not add hops, entities or directions that the block does not give.
```

這些規則放進現有的 Layer 架構：單篇文獻支持整條、且每段都有方向性的鏈，可依現行規則進 Layer 3；跨文獻鏈一律放在 Layer 2／3 的假說，並列出最弱環節。

## 6. 介面
- 輸入框上方顯示一條提示「NEXIA 會參考畫面上 N 條路徑」，可點 × 取消本次參考（待決定 3）。
- 回覆中的路徑行沿用現有的可點擊高亮，因為規則 1 要求使用畫面上的節點名稱。

## 7. 測試
- `tests/test_selected_paths.py`：
  - `describe_selected_paths`：單篇鏈、跨文獻鏈、同句段、邊已不存在、記錄方向與走訪方向相反；
  - 注入條件 (a)(b)(c) 與不注入的情況；
  - 沒有路徑時，系統提示與 context 和現在逐字相同；
  - 附加文獻有上限、Top-K 不變、標註正確；
  - 60 節點截斷時路徑節點保留。
- 前端：`selected_paths` 的欄位與上限，以現有的 Node 測試方式檢查。

## 8. 為什麼不做那幾項（過去的實測）

| 被提議的做法 | 已有的證據 |
|---|---|
| 自動檢索開啟跨文獻橋接名額 | product_bridge_test（11/28）：每題橋接 0.85 → 2.85 條，P1 +0.2 pp，引用支持率 −2.1 pp（跨文獻題 −6.1 pp，p=0.021），不上線 |
| 自動附加橋接文獻 | 同上：附加 54 篇只有 13 篇是金標，整體少了 8 篇金標文獻 |
| 圖譜補文獻取代一般檢索 | bigpool_test（11/30）：KG+ 比同字數的一般文字檢索，引用支持率 −5.2 pp |
| 把 `max_hops` 傳給自動檢索 | 長路徑分支只在「A 到 B」問句啟動，且會讓候選數暴增；沒有證據支持 |

這些實驗都用 BioASQ，金標多為單篇事實，量不到跨文獻假說發現的價值。所以這裡的結論是「自動放大沒有證據支持」，不是「跨文獻路徑沒有價值」。這也是本設計只處理使用者選定路徑的原因。

## 9. 評估

**免費檢查**（實作後、上線前）：
- 路徑來源：
  - 使用者真實 session 中帶有 Path Finder 高亮的快照（例如 dd3486fa 的 10 條）；
  - 用 Path Finder 的同一個函式，在 48 題 BioASQ 圖上，以問題錨點為端點找 2–4 hop 路徑。
- **逐段落地率**：每一段選定的 PMID，在 PubTator 標註中是否同時標到這段的兩個實體（以節點 ID 比對，不靠字串）。這個比例決定逐段引用能有多可靠。
- 附加文獻數、Top-K 是否不變、提示長度增加多少。

**付費比較**（另寫事先登記，估計 < US$10）：
- 同一個問題（「請評估畫面上這些路徑」），比較 OLD（現況：只有名稱）與 NEW（逐段區塊加補文獻）。
- 指標：
  - 逐段引用率；
  - 逐段引用正確率：被引用的 PMID 摘要確實支持該段；
  - 把跨文獻鏈說成已確立機制的比率；
  - 易讀性。

## 10. 改動範圍
- `webapp/assets/clientside_scripts_v10.js`：payload 加 `selected_paths`。
- `netmedex/graph_rag.py`：`describe_selected_paths`。
- `netmedex/chat.py`：注入條件、區塊、補文獻、規則、60 節點截斷時保留路徑節點。
- `tests/test_selected_paths.py`。
- 不動：Layer 格式、檢索排序、預設提示、自動橋接設定。

## 11. 待決定
1. **注入時機**：只在問題相關時注入（建議，第 3.3 節 a/b/c），或只要畫面上有路徑就注入。
2. **補文獻上限**：6 篇（建議）。每篇摘要約 2,000 字元，6 篇約增加 12,000 字元的 context。
3. **提示列**：是否在輸入框上方顯示「NEXIA 會參考 N 條路徑」。
4. **60 節點截斷**：是否一併改成路徑節點優先保留（建議一併做，改動很小）。

## 12. 追加（2026-12-09）：兩端在全部文獻中的共同提及數

依發現評估第一階段的結果（`evaluation/nov2026/discovery_p1/RESULTS_ZH.md`：圖中「沒有直接相連」的兩端，幾乎都已在全部文獻中被大量一起提到），對使用者選定的多段路徑：

- **查詢**：若兩端在圖中沒有直接相連，向 PubTator3 查詢兩端在全部文獻（含 PMC 全文）中的共同提及篇數與關係篇數（`netmedex/pubtator_global.py`）。
- **區塊**：加一行「Endpoints across all of PubMed」，並加規則 6：已被一起研究過的兩端是已知組合，不是新發現；只有從未一起出現的才可稱為未探索。
- **實體代碼**：以 autocomplete 先查節點名稱、再查別名，取得 PubTator 代碼，且概念 ID 必須相符。PubTator3 不接受在 AND／關係查詢中直接使用 MeSH ID。
- **快取、時限與失敗處理**：結果在程序內快取；全部查詢限時 8 秒，失敗或逾時就不顯示該行，不影響回答。
- **關閉方式**：設定 `NETMEDEX_DISABLE_GLOBAL_COOCCURRENCE=1`；測試中預設關閉（`tests/conftest.py`）。

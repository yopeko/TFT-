# TFT 鐵頭輔助系統（Phase 1 引擎＋Phase 2 Streamlit 面板＋Phase 3 資料管線）

## 你在自己電腦要做的事（Windows / PowerShell，Anaconda）

```powershell
cd C:\Users\chenp\OneDrive\桌面\站奇教練
python -m pytest -q                    # 應顯示 79 passed（含面板整局模擬、AI 教練假連線測試）
python demo.py                         # 看範例局面的 Top 3 推薦
streamlit run app.py                   # 副螢幕面板，瀏覽器開 http://localhost:8501

# 1) 主資料：MetaTFT Set 19 圖鑑（英雄／羈絆／裝備／海克斯，繁中）
python -m etl.metatft_lookup --check-meta data/daily_meta.json
# 2) 海克斯強度：OP.GG 評級
python -m etl.opgg_augment_tiers
# 3) 陣容庫：MetaTFT 真實陣容與出裝 → data/daily_meta.json（每天跑一次）
python -m etl.metatft_comps            # 名次統計預設只用大師以上；--rank diamond / all 可切換
```

### 每天自動更新
`更新資料.bat` 依序跑：重抓圖鑑（新海克斯）→ Gemini 補分類新海克斯（沒設金鑰就跳過）→ 陣容（大師以上）→ OP.GG 評級。
Windows 工作排程器已建立「TFT鐵頭輔助_每日更新資料」：每天 12:00 執行 `更新資料.bat auto`（不會停住，輸出寫到
`data/update_log.txt`）；那時電腦沒開，會在下次開機後補跑。要改時間或停用：開「工作排程器」找這個名稱。

### 段位篩選
MetaTFT 的 `comps_stats` 接受和網站相同的 `rank=` 參數（`CHALLENGER,GRANDMASTER,MASTER`）。篩段位只影響平均名次、
前四率、每場使用人數；陣容組成與出裝 MetaTFT 不分段位。大師以上樣本少（剛改版時常只有幾千場），所以樣本門檻降為
150 場；達標陣容不到 10 套時自動退回鑽石以上。面板側邊欄會顯示目前用的段位與樣本數。

第 3 步取樣本數前 20 大陣容（`--top`、`--min-games` 可調），出裝用每隻英雄最常見的三件套，
平均名次／前四率／每場使用人數由 MetaTFT 的名次分布計算。原始回應快取在 `data/raw/`，`--offline` 可離線重算。

第 1 步會：
1. 下載 `TFTSet19_latest_zh_tw.json` 快取到 `data/metatft_lookup_zh_tw.json`（`--refresh` 強制重抓）
2. 輸出 `data/augments/augments_all.json`、`traits.json` 與 `batches/batch_XX.json/.csv`（每 50 個一批，給 LLM 分類）
3. 檢查 `daily_meta.json` 的英雄／羈絆／裝備／海克斯 ID 是否都在圖鑑裡
4. 加 `--sync-items data/daily_meta.json` 可用圖鑑重寫散件、合成表、裝備中文名

第 2 步把 OP.GG 海克斯頁內嵌的評級（OP / S / A / B / C）存成 `data/augment_tiers.json`，matcher 會自動讀取。
每天跑一次就好，不要高頻率抓取。

> 為什麼不用 CommunityDragon：截至 2026-12-07 它還沒收錄 Set 19（`TFTSet18` 是 Set 10 復刻）。
> `etl/extract_augments.py` 保留給 CDragon 跟上之後使用。

### 海克斯分類（data/augment_tags.json）
2026-12-08 已由 Claude 分類全部 367 個海克斯（原始結果 `data/augments/tags_raw/claude_all.json`），合併後的
`data/augment_tags.json` 會被 matcher 自動讀取；圖鑑的英雄專屬、關聯羈絆、遊戲內節奏標籤也會一起併入。
換版本有新海克斯時，擇一補分類：
- 自動：`python -m etl.gemini_classify_augments`（用 AI Studio 金鑰，只分類還沒有的；`--all` 全部重做）
- 手動：照 `prompts/augment_classify.md` 貼給聊天介面 → 存到 `data/augments/tags_raw/` → `python -m etl.merge_augment_tags`

### AI 教練解說（Google AI Studio / Gemini，免費額度）
1. 到 https://aistudio.google.com/apikey 申請金鑰
2. 雙擊 `設定AI金鑰.bat` 貼上（會存成 `.streamlit/secrets.toml`；也可改用環境變數 `GEMINI_API_KEY`）
3. 重開面板，右欄上方按「🧠 AI 教練解說」。只有按按鈕才會呼叫，省額度；可填回合讓建議更準。
模型預設 `gemini-flash-lite-latest`（實測約 4 秒；一般 Flash 常忙線或思考 40 秒以上），可用環境變數 `GEMINI_MODEL` 換；
名稱失效或忙線時會自動改用其他可用的 Flash 模型（lite 優先）。

解說的運作方式：
- **結構化輸出**：用 `responseSchema` 要 Gemini 回 JSON（`pick` 建議陣容／`why`／`actions` 2～4 條／`augment`／`tempo`），
  `pick` 限定只能是推薦清單裡的陣容。模型不收 schema 時，自動改成只要求 JSON、格式寫在提示詞裡。
- **串流**：用 `streamGenerateContent?alt=sse` 邊收邊顯示，半截的 JSON 由 `core/coach_output.py` 補齊後即時排版。
- **幻覺檢查**：收完後拿圖鑑全部中文名（英雄、羈絆、裝備、海克斯）比對回覆，提到了送出的 JSON 裡沒有的名稱就標 ⚠️；
  都對得上顯示 ✅。限制：完全捏造、圖鑑裡也沒有的名稱抓不到。
- **統計**：每次解說記一行到 `data/coach_log.jsonl`（本機，不上傳），`python -m core.coach_output` 印出
  成功率、JSON 解析率、幻覺率、選第幾名、首字與總延遲，可直接放進報告。

### 斯米奇 9 羈絆查詢（第二頁）
面板左上「🎵 斯米奇 9 羈絆查詢」或側邊欄切到這頁。Set 19 的斯米奇要啟動 9 項以上非唯一羈絆才會解鎖，這頁幫你找最省事的補牌方案：
- 合作名單（照遊戲內選 3～6 位，或略過）、貼上遊戲隊伍規劃器的陣容碼（`02…TFTSet19`）匯入場上
- 場上棋子可 🔒 鎖定（方案一定保留）、K/DA 切換星數、移到備戰席；備戰席優先於商店
- 等級＋額外人口（旗手冠冕等）、已有紋章（每枚對應羈絆 +1，K/DA +1 星）、已解鎖的需解鎖英雄
- 角色池可搜尋、依羈絆或費用篩選；右邊列出方案（場上留／備戰上／商店買、省事度成本、買牌金額、差 1 的羈絆），
  可「套用此方案」、取得方案陣容碼、買到後一鍵放進備戰席；名稱可切英文
- 邏輯在 `core/smeech.py`（beam search，約 0.5 秒），資料全來自 MetaTFT 圖鑑；上次的局存在 `data/smeech_state.json`

## 結構
```
data/daily_meta.json        陣容庫（MetaTFT 真實資料，etl/metatft_comps.py 產生）＋合成表
data/mock_meta.json         固定的 5 套 Mock，只給測試用
core/models.py              Comp / PlayerState / CompMatchResult 等資料類別
core/matcher.py             計分引擎、rank_comps()、to_llm_context()
etl/metatft_lookup.py       MetaTFT 圖鑑（主資料）→ 海克斯批次檔、合成表；--check-meta 驗證 ID
etl/opgg_augment_tiers.py   OP.GG 海克斯評級 → data/augment_tiers.json
etl/metatft_comps.py        MetaTFT 陣容 API → data/daily_meta.json
etl/extract_augments.py     CommunityDragon 版（Set 19 尚未收錄，備用）
etl/merge_augment_tags.py   合併 LLM 分類結果
etl/gemini_classify_augments.py  用 Gemini 自動分類新海克斯
core/llm_coach.py           AI 教練：to_llm_context → Gemini generateContent（只用標準庫）
prompts/augment_classify.md 分類提示詞
tests/                      pytest（79 項；test_app.py 用 Streamlit AppTest 模擬整局點擊）
demo.py                     範例執行
core/smeech.py              斯米奇 9 羈絆：羈絆計算、陣容碼、補牌方案搜尋
pages/1_斯米奇九羈絆.py     斯米奇 9 羈絆查詢頁
app.py                      Streamlit 副螢幕面板（左欄輸入、右欄 Top 3 推薦；可 📌 鎖定陣容固定在第一個）
```

## 計分規則（相對計畫書的修改）
- **總分** = 0.70·S_item + 0.20·S_augment + 0.10·S_meta（權重在 `ScoringConfig` 可調）。
- **S_item**：取有指定裝備的英雄（依 priority，最多 4 位，權重 1.0/0.8/0.5/0.3），每個 BiS 裝是一個欄位。
  - 成裝命中 BiS 或 alt 白名單 → 直接算該欄位滿足，**不拆回散件**；不在白名單 = Bad Slam，不計分；白名單內但欄位已滿 = 多餘成裝，不計分。
  - 散件依優先順序分配，先湊「能立即合成」的，再補半成品；每個散件只用一次，同名溢位自然截斷。
  - 欄位得分：有成裝 1、散件齊 1、半成品 0.5。S_item = 加權平均 ×100。
- **S_augment**：命中陣容 bis_augments 100；否則用 `augment_tags.json` 比對羈絆、Fast 8/Reroll、主 C 類型；沒有 LLM 標籤時，改用圖鑑自動標籤（關聯羈絆、英雄專屬海克斯、Reroll／給經驗的節奏線索），再沒有才給 50；有 OP.GG 評級時再混合強度：0.7×契合分 + 0.3×評級分（OP 100、S 90、A 75、B 55、C 35）；沒選海克斯時全部 50（不影響排名）。可換成自己的 `AugmentScorer`。
- **徽章／神器分開推薦**：一般裝備（bis/alt）才計入 S_item；每隻英雄另有 `emblem_items`（徽章）與 `artifact_items`（神器），
  結果裡的 `emblem_recs` / `artifact_recs` 標出狀態：已持有、可立即合成（用一般裝備分配後剩下的散件）、缺散件、可遇不可求（神器）。
  持有但本陣容沒推薦的徽章／神器列在 `off_plan_specials`，不算 Bad Slam。
- **S_meta**：固定區間正規化到 0–100：平均名次 5.0→0、3.5→100；前四率 40%→0、65%→100；6:4 加權。
- **pick_rate 單位**：每場（8 人）平均幾位玩家使用；> 1.3 觸發高同行警示。
- `to_llm_context()` 輸出可直接 `json.dumps` 塞進 LLM 教練提示詞的結構。

## Mock 資料（data/mock_meta.json，僅測試用）
陣容組成參考 OP.GG 12-06 公開陣容頁（全段位，非大師以上），與 MetaTFT 同陣容 cluster 吻合。
英雄／羈絆／裝備／海克斯 ID 已全部對到 MetaTFT Set 19 圖鑑（`--check-meta` 全過）；英雄費用、站位為手動假設。
本季沒有的舊裝已換成同配方的本季裝備（詳見 `daily_meta.json` 的 metadata.assumptions）。

# TFT 鐵頭輔助系統（Phase 1 引擎＋Phase 2 Streamlit 面板＋Phase 3 資料管線）

## 你在自己電腦要做的事（Windows / PowerShell，Anaconda）

```powershell
cd <專案資料夾>
.venv\Scripts\python.exe -m pytest -q  # 應顯示 157 passed（含面板整局模擬、AI 教練假連線測試）
.venv\Scripts\python.exe demo.py       # 看範例局面的 Top 3 推薦
.\啟動面板.bat                          # 副螢幕面板，瀏覽器開 http://localhost:8501

# 1) 主資料：MetaTFT Set 19 圖鑑（英雄／羈絆／裝備／海克斯，繁中）
python -m etl.metatft_lookup --check-meta data/daily_meta.json
# 2) 海克斯強度：OP.GG 評級
python -m etl.opgg_augment_tiers
# 3) 陣容庫：MetaTFT 真實陣容與出裝 → data/daily_meta.json（每天跑一次）
python -m etl.metatft_comps            # 名次統計預設只用大師以上；--rank diamond / all 可切換
```

`.venv` 是用 Anaconda 的 Python 3.9 建在專案裡的環境（`python -m venv .venv`，再
`.venv\Scripts\python.exe -m pip install -r requirements.txt`）。Anaconda 本身沒裝 Streamlit，用它跑 pytest 會略過面板測試。
`啟動面板.bat` 與 `更新資料.bat` 有 `.venv` 就用它，沒有才用 Anaconda。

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
同一步還會抓每套陣容的對局明細（一套一個請求，共約 20 個），整理成預估用的校準值（見「用對局資料校準」），
結尾會印「對局校準：N/20 套」。抓不到的陣容沿用上次的快取，再沒有就只有那一套退回規則常數，不會讓更新中斷。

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
3. 重開面板，右欄上方按「🧠 AI 教練解說」。只有按按鈕才會呼叫，省額度；回合、等級、金幣、血量、主力張數有填就會一併交給教練。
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
- **中途斷線重試**：Gemini 忙線時會先回 HTTP 200、送出幾段文字，之後才在串流裡塞 error 事件。面板偵測到就丟掉半截內容
  整段重來（最多試 3 次），都失敗才顯示錯誤，不會把半截建議當成完整的。
- **多情境評估**：`python eval_coach.py [次數]` 用固定亂數種子產生不同局內狀態，走和面板相同的流程實際呼叫 Gemini，
  結果寫到 `data/coach_eval.jsonl` 並印出統計。2026-12-18 跑 24 個情境：23 個拿到完整建議（3 個靠重試）、1 個連續忙線；
  提到的 187 個名稱全部對得上資料；回覆時間中位數 1.6 秒。修正前的結果留在 `data/coach_eval_before_fix.jsonl`（24 次有 5 次半截）。

### 斯米奇 9 羈絆查詢（第二頁）
面板左上「🎵 斯米奇 9 羈絆查詢」或側邊欄切到這頁。Set 19 的斯米奇要啟動 9 項以上非唯一羈絆才會解鎖，這頁幫你找最省事的補牌方案：
- 合作名單（照遊戲內選 3～6 位，或略過）、貼上遊戲隊伍規劃器的陣容碼（`02…TFTSet19`）匯入場上
- 場上棋子可 🔒 鎖定（方案一定保留）、K/DA 切換星數、移到備戰席；備戰席優先於商店
- 等級＋額外人口（旗手冠冕等）、已有紋章（每枚對應羈絆 +1，K/DA +1 星）、已解鎖的需解鎖英雄
- 角色池可搜尋、依羈絆或費用篩選；右邊列出方案（場上留／備戰上／商店買、省事度成本、買牌金額、差 1 的羈絆），
  可「套用此方案」、取得方案陣容碼、買到後一鍵放進備戰席；名稱可切英文
- 邏輯在 `core/smeech.py`（beam search，約 0.5 秒），資料全來自 MetaTFT 圖鑑；上次的局存在 `data/smeech_state.json`

### Demo 影片（video/）
`video/TFT_demo.mp4` 是自動產生的三分鐘內 Demo 影片：簡報頁＋面板自動操作錄影＋AI 語音旁白（微軟 edge-tts，非真人）。
旁白稿在 `video/narration.py`，改完重跑即可（面板要先開著；錄影那步會呼叫一次 Gemini）：
```powershell
video\.venv\Scripts\python.exe video\make_video.py            # 全部重做；也可只跑 tts / stills / demo / compose
```
工具裝在獨立的 `video/.venv`（edge-tts、playwright、imageio-ffmpeg、numpy、pillow），不影響面板的環境。
`video/deck/` 是簡報頁的複本，影片的靜態畫面從這裡畫出來。

### 線上 Demo 版（Streamlit Community Cloud）
`demo` 分支是公開展示用的固定快照：資料停在建立分支那天，`main` 之後怎麼更新都不影響它。
分支根目錄有 `DEMO_MODE` 檔（只在 `demo` 分支），面板看到它就進 Demo 模式（`core/demo.py`）：
- 頂端顯示資料快照日期，取代「資料過期，請雙擊更新資料.bat」的警告
- 不開放 AI 教練（不需要也不讀任何金鑰，訪客不會用掉額度）
- 斯米奇頁不讀寫 `data/smeech_state.json`（雲端伺服器是所有訪客共用的，局面只留在各自分頁）

部署（只要做一次）：用 GitHub 帳號登入 https://share.streamlit.io → Create app → 選這個 repo、分支 `demo`、
主檔 `app.py` → Deploy。不用設定 secrets。之後 `demo` 分支有新 commit，Cloud 會自動重新部署。
要換成新的快照：先跑 `更新資料.bat`、提交到 `main`，再把 `main` 合併進 `demo` 並推送。
本機想看 Demo 模式：`$env:TFT_DEMO = "1"` 後再啟動面板（`TFT_DEMO=0` 則強制關閉）。

## 結構
```
data/daily_meta.json        陣容庫（MetaTFT 真實資料，etl/metatft_comps.py 產生）＋合成表＋卡池表
data/mock_meta.json         固定的 5 套 Mock，只給測試用
core/models.py              Comp / PlayerState / CompMatchResult 等資料類別
core/matcher.py             契合分、rank_comps()（依預估名次排序）、to_llm_context()
core/forecast.py            三段式預估：抽牌機率、存錢升等、存活機率、刷牌時機、預估名次
etl/metatft_lookup.py       MetaTFT 圖鑑（主資料）→ 海克斯批次檔、合成表；--check-meta 驗證 ID
etl/opgg_augment_tiers.py   OP.GG 海克斯評級 → data/augment_tiers.json
etl/metatft_comps.py        MetaTFT 陣容 API＋各陣容對局明細（校準值）→ data/daily_meta.json
etl/extract_augments.py     CommunityDragon 版（Set 19 尚未收錄，備用）
etl/merge_augment_tags.py   合併 LLM 分類結果
etl/gemini_classify_augments.py  用 Gemini 自動分類新海克斯
core/llm_coach.py           AI 教練：to_llm_context → Gemini generateContent（只用標準庫）
prompts/augment_classify.md 分類提示詞
tests/                      pytest（155 項；test_forecast.py 用手寫小陣容驗三段式；test_app.py 用 Streamlit AppTest 模擬整局點擊）
demo.py                     範例執行
eval_coach.py               AI 教練多情境評估（實際呼叫 Gemini）
core/coach_output.py        AI 教練結構化輸出：半截 JSON 解析、幻覺檢查、執行紀錄與統計
core/smeech.py              斯米奇 9 羈絆：羈絆計算、陣容碼、補牌方案搜尋
pages/1_斯米奇九羈絆.py     斯米奇 9 羈絆查詢頁
app.py                      Streamlit 副螢幕面板（左欄輸入、右欄依預估名次的 Top 3；可 📌 鎖定陣容固定在第一個）
```

## 排名依據：預估名次（三段式）
面板與 `rank_comps()` 依**預估名次**由小到大排（`core/forecast.py`）。下一節的契合分只是其中一項輸入。

```
預估名次 = P(撐得到) × [到了多強 + 晚刷代價 + 到位差距] + (1 − P(撐得到)) × 7.5
到位差距 = Σ 比重 ×（一般到位率 − 你的到位率）× 那隻英雄的到位落差 ÷ Σ 比重
```

- **到了多強**：MetaTFT 平均名次（大師以上），依樣本數往全體平均收縮；收縮的力道與目標每天由資料估
  （2026-12-09：等效 180 場、往 4.49 名）。再減 1.5 ×（裝備契合分 − 全部陣容平均）/100、
  0.5 ×（海克斯契合分 − 全部陣容平均）/100。只看相對優勢，所以什麼都沒填時就是照平均名次排。
- **到得了嗎**：取拿裝順序前三位英雄（比重 1.0 / 0.6 / 0.4），問「打到最後（6-1）湊不湊得齊目標星數」。
  - 看到幾格該費用的牌 = 你的刷牌預算（存到刷牌回合的金幣 ÷ 2 次，在升得到的等級）＋每回合一次免費商店
    ＋一般玩家在更高等級再刷的次數。逐格用「這隻剩幾張 ÷ 同費剩幾張」推進，算抽到所需張數的機率（Markov 鏈）。
  - **一般到位率**是同一個算法代入一般玩家的打法。輸入和一般玩家一樣時兩者相等、名次不加不減，
    只有差距會影響名次。面板顯示成「到得了 X%（一般 Y%）」。
  - 目標星數、一般玩家怎麼刷、到位落差都是對局資料量的（下一節）。
  - 有填血量而且比一般少：站穩之後才拿得到的牌（之後的免費商店、升更高再刷）要打折，
    折數 = 你活到那回合的機率 ÷ 一般玩家的。血少的人等不到後期的牌。
- **什麼時候刷**：從「現在刷」逐回合比到表定回合之後 5 回合，取預估名次最好的時間點。表定回合：Fast 8 = 4-2 升 8、
  Fast 9 = 5-1 升 9、Reroll lvl 5 / 6 / 7 = 3-5 / 4-1 / 4-5。晚刷錢多、等級高，但比表定多打的那幾場會掉血：
  預期掉的血 × 0.025 名，所以場上偏強可以多存，偏弱就得早刷。比表定早刷只在升得到那套的刷牌等級時才考慮——
  6 等就把 Fast 9 的陣容提前亂刷不算一種打法，所以血少時排前面的會是現在刷得動的陣容。
- **撐得到嗎**：從現在到刷牌那回合，每場輸的機率依場上戰力（偏弱 0.7 / 普通 0.5 / 偏強 0.3），輸一場扣
  「階段基礎傷害 + 對面平均存活數」；刷完再算 3 場（輸贏各半）。血量歸零前都撐過的機率。只估到刷完後 3 場，不是整局。

### 用對局資料校準
`etl/metatft_comps.py` 每天抓 MetaTFT 的 `comp_details`（每套陣容一包對局統計），整理後寫進 `daily_meta.json`：
各陣容的 `calib`（一般打法）與最上層的 `calib`（名次收縮）。精簡後的原始回應快取在 `data/raw/metatft_comp_details_1100.json`。

| 校準的東西 | 資料怎麼量 | 取代原本的假設 |
|---|---|---|
| 目標星數 | 過半數最終盤面做到的最高星數；出場不到一半的當變體，不算主力 | 5 費 1 星、賭注內的輸出位 3 星、其餘 2 星 |
| 一般刷幾次 | 這套陣容的玩家在各等級平均刷牌次數（例：阿璃 8 等 26.8 次、9 等 7.9 次） | `ref_roll_gold`：40 金，賭陣 110 金 |
| 升級時間 | 過半數玩家會升到的等級，最常在哪一回合升（決定免費商店的機率） | 只算刷牌那一回合 |
| 到位落差 | 沒做到目標的盤面平均名次 − 做到的盤面平均名次，每隻英雄各自量（0.4～3.7，加權平均 1.94） | `hit_gap` 全部 2.0 |
| 名次收縮 | 經驗貝氏：一場名次的變異 ÷ 陣容之間真實差異的變異 | `shrink_k` 250、`prior_place` 4.5 |

資料印證、所以沒改的：`dead_place` 7.5（最終等級低於刷牌等級的盤面平均 7.4～7.9 名）；Fast 8 在 4-2 升 8、Fast 9 在 5-1 升 9。

**模型對不對得上資料**（2026-12-09，20 套陣容、59 隻主力，`一般到位率` 模型值 vs 資料值）：
第一主力平均差 0.09（最大 0.40）；全部主力平均差 0.13，平均高估 0.10。對得上的例子：阿璃 0.85 / 0.82、汎 0.88 / 0.90、
姬亞娜 0.91 / 0.91、賈克斯 0.90 / 0.87。高估最多的是被好幾套陣容共用的副 C（梅爾 0.86 / 0.60）——模型只算同一套陣容的同行，
沒算別套也在搶——以及只有五到七成盤面會放的 5 費（斯米奇 0.95 / 0.54）。你和一般玩家用同一個模型算，所以這個偏差大部分會抵銷。

**校準不了、仍是假設的**：
- `item_swing`：同一隻英雄「白名單三件套」和其他三件套的名次差有正有負——順風的人才湊得齊好裝，量不出乾淨的數字。
- `aug_swing`：MetaTFT 本季沒有陣容 × 海克斯的統計。
- `commit_held`（決定賭三星時通常已經有 3 張）：資料沒有中途的持有張數。這個值是用上面的對照調的——
  設 3 張時賭陣主 C 對得上，設 0 張會低估 0.2 以上；2 星目標則是 0 張才對得上。
- `hp_place`、`lose_prob`、`buffer_fights`、`buffer_lose`、`end_stage`：資料沒有血量和逐場勝負。

**讀這些數字要記得**：
- 對局明細是**全段位**（這支 API 不吃段位參數），所以只取占比和名次「差」，不取絕對名次；平均名次仍然是大師以上。
- 到位落差是相關，不是因果：沒到位的人通常血也少、裝也差。把它當上限；打對折（`gap_scale` 0.5）時有 29% 的局面第一名會換。
- 只統計「最後玩成這套」的盤面，中途轉走的人不在裡面，所以一般到位率偏樂觀。
- 沒有 `calib` 的陣容（抓不到資料、Mock）退回規則常數：只算刷牌那一回合，`hit_gap` 1.0。這是推估不是量到的：
  模型算「只在刷牌等級刷」的到位率約 0.66，資料的最終到位率約 0.82，差不多一半沒到位的後來會補上，
  所以取最終落差 1.94 的一半。`ForecastConfig(use_calib=False)` 可以強制關掉校準。

### 沒填不等於 0
| 沒填的欄位 | 處理 |
|---|---|
| 等級或金幣 | 不算「到得了嗎」；賭陣逾時沿用舊的回合規則（最多 +1.5 名） |
| 血量或回合 | 不算「撐得到嗎」；到位率也不依血量打折 |
| 回合（有填等級金幣） | 當作現在刷 |
| 某隻主力的張數 | 那隻照一般情況：一般玩家到這回合為止看過的免費商店，加上決定玩這套時已有的張數（3 星目標 3 張，其餘 0 張）。有填就照填的算，填 0 就是 0 |
| 場上戰力 | 普通 |

### 常數：查到的與假設的
查到的（Set 19、Patch 19.1；[tftflow](https://tftflow.com/tables/set19/shop-odds-pool-size-xp-table) 與
[LittleBuddyBot](https://www.littlebuddybot.com/en/system-tables/) 兩處一致）：各等級商店機率、升級經驗、
各費卡池張數與英雄數、[各階段玩家傷害](https://www.littlebuddybot.com/en/player-damage/)。卡池表由
`etl/metatft_comps.py` 寫進 `daily_meta.json` 的 `pool`（含需解鎖的英雄數，英雄帶 `unlock` 標記）。

假設的（都在 `ForecastConfig`，可調）。右欄是 2026-12-09 資料、150 個隨機局面裡，該常數 ×0.5 / ×1.5
（整數與名次類改用括號內的值）時第一名換人的比例：

| 常數 | 預設 | 意義 | 第一名換人 |
|---|---|---|---|
| `gap_scale` | 1.0 | 資料量到的到位落差打幾折 | 29% / 16% |
| `buffer_fights` | 3（1 / 5） | 刷完還要再撐幾場 | 19% / 17% |
| `buffer_lose` | 0.5 | 刷完之後每場輸的機率 | 13% / 18% |
| `survivors` | 2–5 | 輸的時候對面平均剩幾隻 | 15% / 13% |
| `item_swing` | 1.5 | 裝備契合分差 100 分差幾名 | 13% / 13% |
| `base_income` | 5 | 每回合基本收入 | 13% / 8% |
| `key_weights` | 1.0, 0.6, 0.4 | 前三位主力在到位率裡的比重 | 11% / 7% |
| `end_stage` | 6-1（5-5 / 6-5） | 免費商店算到哪一回合 | 6% / 7% |
| `xp_progress` | 0.4 | 目前等級的經驗條已有幾成 | 6% / 7% |
| `shrink_k` | 資料估（180） | 平均名次收縮的等效樣本數 | 7% / 5% |
| `aug_swing` | 0.5 | 海克斯契合分差 100 分差幾名 | 7% / 3% |
| `commit_held` | 3 星目標 3 張（2 / 4） | 決定賭三星時通常已有幾張 | 6% / 5% |
| `hp_place` | 0.025 | 晚刷多掉 1 血換算幾名（約 40 血 1 名） | 6% / 1% |
| `passive_xp` | 2（1 / 3） | 每回合自動經驗 | 5% / 4% |
| `lose_prob` | 0.7 / 0.5 / 0.3 | 偏弱／普通／偏強每場輸的機率 | 5% / 4% |
| `interest_cap` | 5（3 / 7） | 利息上限 | 5% / 3% |
| `min_presence` | 0.5（0.3 / 0.7） | 出場低於這個比例的不算主力 | 0% / 3% |
| `streak_gold` | 1 | 連勝敗平均多拿的金幣 | 3% / 3% |
| `contest_hold` | 0.5 | 每個同行拿走目標張數的幾成 | 3% / 2% |
| `dead_place` | 7.5（6.5 / 8.0） | 撐不到就出局算第幾名 | 2% / 1% |
| `max_delay` | 5（3 / 8） | 最多比表定晚幾回合刷 | 1% / 0% |
| `hit_gap`、`ref_roll_gold` | 1.0、40 / 110 | 只在沒有對局資料時使用 | 0% / 0% |

校準前後比較：關掉校準（`use_calib=False`）會讓 57% 的局面第一名不同，所以這次校準實際改變了推薦，不只是換數字。

`hp_place` 是對著下面六個局面挑的（Fast 8 的 11 套陣容裡有幾套符合）。沒有一個值能全部符合：調低，50 金的人還會繼續存；
調高，沒錢的人會硬刷。0.025 保住最常見的「錢夠了就刷」：

| 局面 | 期望 | 符合 |
|---|---|---|
| 4-2、8 等、50 金、普通 | 現在刷 | 11 / 11 |
| 4-2、8 等、50 金、偏強 | 現在刷 | 9 / 11 |
| 3-5、6 等、30 金、普通 | 等到升得起 8 等再刷 | 2 / 11 |
| 3-5、6 等、30 金、45 血、偏弱 | 不等，7 等先刷 | 11 / 11 |
| 4-2、8 等、10 金、普通 | 至少再存一回合 | 6 / 11 |
| 4-2、8 等、10 金、25 血、偏弱 | 現在刷 | 11 / 11 |

### 限制
- 血很少的時候預估名次偏樂觀（多半落在 5 名多）：「撐得到嗎」只估到刷完後 3 場；到位差距最多把名次推到
  「沒到位的盤面」的平均（大約 +1.2 名），而那些盤面多半只是差一點，不是瀕死。
- 有校準資料時，沒填張數的三星目標等於假設你跟得上一般進度（到 4-1 大約已有 4～5 張）。
  實際比這少時填進去，預估會變差——這是把假設換成事實，不是多一張反而扣分。
- 落後節奏時（3-5 才 6 等 30 金）多半建議在表定回合用升得到的等級先刷，而不是多等幾回合升 8，見上表第三列。
- 別套陣容也在搶同一隻英雄（例如梅爾）沒有算進同行。
- 沒有模擬場地效果、對手強弱、連勝連敗；需解鎖的英雄當作已經解鎖。
- 買牌的錢當作由賣掉換下來的英雄支應，不從刷牌預算扣。
- 名次只顯示到一位小數。

## 契合分（「到了多強」的輸入；相對計畫書的修改）
- **總分** = 0.70·S_item + 0.20·S_augment + 0.10·S_meta（權重在 `ScoringConfig` 可調）。面板不再用它排序，只在預估名次相同時當第二順位。
- **S_item**：取有指定裝備的英雄（依 priority，最多 4 位，權重 1.0/0.8/0.5/0.3），每個 BiS 裝是一個欄位。
  - 成裝命中 BiS 或 alt 白名單 → 直接算該欄位滿足，**不拆回散件**；不在白名單 = Bad Slam，不計分；白名單內但欄位已滿 = 多餘成裝，不計分。
  - 散件依優先順序分配，先湊「能立即合成」的，再補半成品；每個散件只用一次，同名溢位自然截斷。
  - 欄位得分：有成裝 1、散件齊 1、半成品 0.5。S_item = 得分加總 ÷ **滿編權重**（4 位 × 3 件）×100。
    分母固定，所以主 C 的一件裝備在每套陣容都值一樣多；以前用「這套陣容有幾個欄位」當分母，只列 3 位英雄的陣容會平白占便宜。
- **S_augment**：命中陣容 bis_augments 100；否則用 `augment_tags.json` 比對羈絆、Fast 8/Reroll、主 C 類型；沒有 LLM 標籤時，
  改用圖鑑自動標籤（關聯羈絆、英雄專屬海克斯、Reroll／給經驗的節奏線索）。可換成自己的 `AugmentScorer`。
  - **泛用型與沒標籤的不參與平均**（它們對每套陣容都一樣，只會把有表態的沖淡）：選了之冠再選兩個泛用海克斯，之冠的拉力不變。
    全部都是泛用或沒選時給 50（不影響排名）。
  - **OP.GG 評級決定拉多用力**：分數 = 50 +（契合分 − 50）×（0.7 + 0.3 × 評級分/100），評級分 OP 100、S 90、A 75、B 55、C 35。
    相符的海克斯評級越高分數越高，不相符的評級越高扣越多；推薦海克斯也照這條算。以前是把評級分直接混進去，
    會出現「不相符的 C 級比 S 級高分」的顛倒。
- **賭陣逾時扣分**（只在沒填等級金幣時使用）：依回合數等比例，Reroll lvl 5 從 3-6 起每回合 +10 到 4-1 扣滿 30；
  lvl 6 從 4-2 到 4-5；lvl 7 從 4-6 到 5-1。以前拿「4.1 − 3.7」這種階段小數內插，跨階段時會從 10 直接跳到 30。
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

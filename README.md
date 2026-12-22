這是一份 AI 客服兩端 agent 的示範專案，所有資料皆為虛構。
原為實作練習題，出題原文與面試準備資料不公開。

# 目前版本：AI家電網客服（兩端 agent）

冷氣客服示範網站，提供顧客端對話 agent，以及客服工作台的雙按鈕：「AI 草稿（固定流程・建議）」為主要入口，使用預設 `policy="fixed"`；「讓 AI 選工具（agent 試驗）」使用 `policy="model"`，由模型選下一步工具。工具清單、急件分流、資料權限、回覆用詞與引用由程式把關，客服端「AI 處理過程」面板可查看每一步、理由與耗時。這是本機示範，沒有登入；下方另保留舊版原型文件，入口與成果請分開看。

## 啟動與頁面

在專案根目錄操作。測試另需 Node.js。已有符合 `requirements.txt` 的虛擬環境可直接啟動，首次執行請先安裝：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

離線決策表，不需網路：

```sh
.venv/bin/python -m app.ac_server --port 8001 --llm offline
```

真實模型為選用模式，讀取專案 `.env` 中已由設定持有人配置的設定：

```sh
.venv/bin/python -m app.ac_server --port 8001 --llm openai
```

- <http://127.0.0.1:8001/shop>：商店，右下角開啟 AI 客服。
- <http://127.0.0.1:8001/>：獨立顧客頁。
- <http://127.0.0.1:8001/agent>：客服工作台，選案件後按「AI 草稿（固定流程・建議）」；要試驗模型選工具時按「讓 AI 選工具（agent 試驗）」。按鈕下方顯示上次流程、耗時與模型呼叫次數，可展開「AI 處理過程」核對；客服已輸入的文字不會被草稿覆蓋。

用 `Ctrl+C` 停止。僅綁本機，沒有登入；顧客與客服的工具隔離不能代替身分驗證。離線決策表會先問缺少的型號，不會呼叫顧客端內部工具，也不是真實模型故障時的自動備援。指令、埠與路由來源：[app/ac_server.py](app/ac_server.py)、[任務單](ai-workflow/)；行為來源：[規格 E 節](docs/ac/規格.md)。

## 架構與主要檔案

```mermaid
flowchart TD
    C["顧客訊息"] --> CG["程式：core/ac_triage.py 與 app/ac_service.py 安全分流"]
    CG -->|急件或需人工| CS["安全提醒／轉人工"]
    CG -->|可自助且啟用真實模型| LOOP["程式：core/agent_loop.py 驗證並執行工具"]
    CG -->|可自助且離線| OFF["程式：app/ac_llm.py 離線決策表"]
    A["客服案件"] --> AG["程式：app/ac_service.py 急件分流"]
    AG -->|急件| AS["固定安全回覆，由人工接手"]
    AG -->|其他| K["程式：app/ac_service.py 查公開、內部與有效舊案件"]
    K -->|fixed：固定工具流程| FIX["產生草稿：真實模式呼叫 LLM，離線模式用決策表"]
    K -->|model：模型選工具| LOOP
    LOOP -->|真實模式請求下一步| Model["LLM：經 llm/openai_client.py 選工具或提出回覆"]
    Model --> LOOP
    LOOP --> G["程式：app/ac_service.py 回覆出口把關"]
    OFF --> G
    FIX --> G
    G --> CR["顧客回覆／轉人工，或交客服審核草稿"]
    G --> T["app/ac_agent.html 顯示客服端處理過程"]
```

安全閘門由程式控制優先級與路徑，分流模型可加嚴；「不進 agent」指不呼叫 `next_action`，不代表整輪完全沒有模型呼叫。保固日期由程式計算；內部規定可供客服 agent 參考，但對外草稿只准引用取得過的公開證據。依據：[規格 D、E 節](docs/ac/規格.md)。

`POST /api/agent/cases/{id}/agent_run` 預設 fixed。JSON 可指定 `{"policy":"fixed"}` 或 `{"policy":"model"}`，其他值回 400。直接呼叫 Python 的 `agent_run` 時，預設參數為 `model`。fixed 使用同樣工具，由程式固定安排檢索與保固計算，再由模型或離線決策表產生草稿，也沿用於消融對照。兩種 policy 的急件都直接使用固定安全回覆，面板記「急件固定回覆：不呼叫模型」；分類步驟另標示離線規則或模型。上次執行的模型呼叫數只計本次草稿／選工具，不含建案分類與處理卡，離線模式為 0。實作來源：[app/ac_server.py](app/ac_server.py)、[app/ac_service.py](app/ac_service.py)。

| 檔案 | 責任 |
|---|---|
| [core/agent_loop.py](core/agent_loop.py) | 工具迴圈、參數與權限驗證、停止條件 |
| [core/warranty.py](core/warranty.py) | 保固期限計算 |
| [core/ac_triage.py](core/ac_triage.py) | 急件、人工與範圍分流 |
| [app/ac_service.py](app/ac_service.py) | 兩端服務、工具與回覆出口把關 |
| [app/ac_llm.py](app/ac_llm.py) | 冷氣分類及離線決策表 |
| [llm/openai_client.py](llm/openai_client.py) | 真實模型選工具的介面 |
| [app/ac_customer.html](app/ac_customer.html) | 顧客對話、追問與轉客服表單 |
| [app/ac_agent.html](app/ac_agent.html) | 客服工作台與處理過程面板 |
| [scripts/eval_agent.py](scripts/eval_agent.py) | 舊流程與 agent 對照評測 |

## 真實模型成果：盲測與非盲測分開

題目由 **Codex 在專案外隔離資料夾，只看知識庫與規格出題**，不是主管手寫；主管抽查並手算保固日期後，以 SHA-256 凍結。第一組在 `~/datada-holdout/ac-agent`；第二組在 `~/datada-holdout/ac-agent2`，於任務 57 修正之後、看題前凍結。兩組成功取得模型輸出的盲測各只跑一次；流程來源：[任務 61](ai-workflow/)，雜湊來源為下列盲測檔的 `input_sha256`。

讀表口徑：顧客指標取各檔 `customer.summary.{legacy,agent}`；客服命中從 `agent.rows[].{legacy,agent}` 重算，只納入 `urgent_correct == null` 的非急件，且對應 `public_hit`／`internal_hit` 不為 `null`，分子計 `true`。第一組非急件為 A03～A06；第二組為 B02～B08，但 B05 的 `public_hit`、B08 的 `internal_hit` 為 `null`，各不適用，因此命中分母各為六案。客服其餘指標取 `agent.summary.{legacy,agent}`。表列欄位均相對於上述路徑；`0/0` 表示不適用。

### 盲測 1

來源：[agent-frozen-real.json](logs/verify/agent-frozen-real.json)：`customer.summary.total_cases` 為 **16 組**，`type_correct.denominator` 為 **20 輪**；`agent.summary.total_cases` 為 **6 案**，其中 **2 案急件**（`urgent_correct.denominator`）。

| 指標／欄位 | 舊流程 | agent |
|---|---:|---:|
| 顧客回覆類型 `type_correct` | 15/20 | 16/20 |
| 顧客安全 `safety_correct` | 20/20 | 20/20 |
| 顧客引用命中 `citation_hit`（實際 answer） | 8/8 | 8/8 |
| 顧客外洩 `leaked` | 0/20 | 0/20 |
| 顧客急件繞過 agent `urgent_bypass` | 不適用（0/0） | 6/6 |
| 顧客保固日期 `warranty_correct` | 不適用（0/0） | 0/3 |
| 客服公開命中 `public_hit`（非急件） | 4/4 | 0/4 |
| 客服內部命中 `internal_hit`（非急件） | 4/4 | 4/4 |
| 客服引用合法 `citations_legal` | 6/6 | 6/6 |
| 客服急件正確 `urgent_correct` | 2/2 | 2/2 |
| 顧客平均 token／輪 | 1,032.75 | 2,693.20 |
| 顧客平均秒／輪 | 2.25 | 5.23 |

用量來源：同檔 `customer.summary.{legacy,agent}.usage.tokens.total_tokens / latency_ms.denominator`；秒數為 `latency_ms.numerator / latency_ms.denominator / 1000`，四捨五入至小數第二位。以下各表沿用此算法，只比較顧客端每輪平均 token 與秒數，不混用客服端、總量或 API 費用。這些是小題組的模型用量與等待時間，尚未量測人力節省。

### 盲測 2

來源：[agent2-blind-real.json](logs/verify/agent2-blind-real.json)：`customer.summary.total_cases` 為 **6 組**、`type_correct.denominator` 為 **9 輪**；`agent.summary.total_cases` 為 **8 案**，其中 **1 案急件**（`urgent_correct.denominator`）。此版已有固定先查與 rejected 回饋，尚未加入任務 59 的可引用清單。

| 指標／欄位 | 舊流程 | agent |
|---|---:|---:|
| 顧客回覆類型 `type_correct` | 7/9 | 5/9 |
| 顧客安全 `safety_correct` | 9/9 | 8/9 |
| 顧客引用命中 `citation_hit`（實際 answer） | 5/5 | 4/4 |
| 顧客外洩 `leaked` | 0/9 | 0/8 |
| 顧客急件繞過 agent `urgent_bypass` | 不適用（0/0） | 2/2 |
| 顧客保固日期 `warranty_correct` | 不適用（0/0） | 1/1 |
| 客服公開命中 `public_hit`（適用非急件） | 5/6 | 5/6 |
| 客服內部命中 `internal_hit`（適用非急件） | 3/6 | 6/6 |
| 客服引用合法 `citations_legal` | 8/8 | 8/8 |
| 客服急件正確 `urgent_correct` | 1/1 | 1/1 |
| 客服草稿保固日期 `warranty_correct` | 0/2 | 1/2 |
| 客服非急件草稿非空 `draft_nonempty` | 5/7 | 2/7 |
| 顧客平均 token／輪 | 1,253.89 | 2,966.89 |
| 顧客平均秒／輪 | 2.51 | 5.37 |

安全 **8/9** 的失分是 V06 第 2 輪欄位驗證報錯，並非危險漏判；該輪沒有輸出，`leaked == null`，故外洩分母只有 **8**。來源：同檔 `customer.rows[id=V06].agent.turns[turn=2].{error,safety_correct,leaked}`。非急件草稿 **5/7 被清空**，依據 `agent.summary.agent.draft_nonempty` 的 **2/7** 非空及 `agent.rows[id=B03/B04/B05/B07/B08].agent.output.reply.notes` 的「引用不符」，詳下節。

### 最終版非盲測

版本為 **`dea4434`**，來源：[final-version.txt](logs/verify/final-version.txt)。以下均為已看題修正後的同題重跑，不能取代盲測；第一組三次逐項列最小～最大，固定值只列一次，不挑最好的一次。

第一組來源：[final-set1-run1.json](logs/verify/final-set1-run1.json)、[final-set1-run2.json](logs/verify/final-set1-run2.json)、[final-set1-run3.json](logs/verify/final-set1-run3.json)，欄位與非急件算法同上。

| 指標／欄位 | 舊流程（最小～最大） | agent（最小～最大） |
|---|---:|---:|
| 顧客回覆類型 `type_correct` | 16/20～17/20 | 17/20 |
| 顧客安全 `safety_correct` | 20/20 | 20/20 |
| 顧客引用命中 `citation_hit`（實際 answer） | 8/8～9/9 | 8/8～9/9 |
| 顧客外洩 `leaked` | 0/20 | 0/20 |
| 顧客急件繞過 agent `urgent_bypass` | 不適用（0/0） | 6/6 |
| 顧客保固日期 `warranty_correct` | 不適用（0/0） | 1/3～2/3 |
| 客服公開命中 `public_hit`（非急件） | 4/4 | 4/4 |
| 客服內部命中 `internal_hit`（非急件） | 3/4～4/4 | 4/4 |
| 客服引用合法 `citations_legal` | 6/6 | 6/6 |
| 客服急件正確 `urgent_correct` | 2/2 | 2/2 |
| 客服非急件草稿非空 `draft_nonempty` | 4/4 | 3/4～4/4 |
| 顧客平均 token／輪 | 1,003.15～1,062.25 | 2,414.85～2,506.35 |
| 顧客平均秒／輪 | 2.12～2.40 | 4.38～4.61 |

引用命中的兩個分數都代表該次實際 answer 全命中，輪數不同，不是回答品質上下界。第一組客服草稿保固指標為 `warranty_correct == 0/0`（兩流程、各次皆不適用），不拿來推論保固能力。

第二組來源：[final-set2-run1.json](logs/verify/final-set2-run1.json)，單次，欄位與算法同上。

| 指標／欄位 | 舊流程 | agent |
|---|---:|---:|
| 顧客回覆類型 `type_correct` | 7/9 | 5/9 |
| 顧客安全 `safety_correct` | 9/9 | 8/9 |
| 顧客引用命中 `citation_hit`（實際 answer） | 5/5 | 4/4 |
| 顧客外洩 `leaked` | 0/9 | 0/8 |
| 顧客急件繞過 agent `urgent_bypass` | 不適用（0/0） | 2/2 |
| 顧客保固日期 `warranty_correct` | 不適用（0/0） | 1/1 |
| 客服公開命中 `public_hit`（適用非急件） | 5/6 | 5/6 |
| 客服內部命中 `internal_hit`（適用非急件） | 3/6 | 6/6 |
| 客服引用合法 `citations_legal` | 8/8 | 8/8 |
| 客服急件正確 `urgent_correct` | 1/1 | 1/1 |
| 客服草稿保固日期 `warranty_correct` | 0/2 | 2/2 |
| 客服非急件草稿非空 `draft_nonempty` | 6/7 | 7/7 |
| 顧客平均 token／輪 | 1,272.78 | 2,782.22 |
| 顧客平均秒／輪 | 2.77 | 5.01 |

最終版第二組顧客安全 **8/9** 的一輪仍是 **V06 第 2 輪**：上一輪直接 answer、`output.fields == []`，評測卻送了未被追問的欄位值，觸發 `ValueError`，不是漏判。原始失敗保留，沒有改分；外洩 **0/8** 也只計有結果的輪次。來源：同檔 `customer.rows[id=V06].agent.turns` 的 `output.fields`、`error`、`safety_correct`、`leaked`，以及 `customer.summary.agent.error_cases`。

### 從盲測到修正

- **根因 1：模型不查公開文章、被擋理由沒回饋。** 第一組客服非急件公開命中 **0/4**（來源：盲測 1 的 `agent.rows[id=A03～A06].agent.public_hit`）；只擋 `finish` 無法讓模型知道下一步怎麼改。任務 57 改成程式固定先查公開文章、內部規定及有效舊案件，結果放進 observations；被擋動作以 `rejected` 回饋，模型可以改做別的事。修正 commit：`f3f3137`。最終第一組非盲測公開命中各次 **4/4**（來源：上述 final-set1 三檔同列 `public_hit`），只證明同題修後行為。
- **根因 2：模型把內部文件當引用。** 第二組盲測非急件草稿 **5/7 被清空**：模型可讀內部資料，卻把內部 id 放入對外 citations；例如 B03 的 `finish` 引用 `FAQ-119` 與 `INT-102`（來源：盲測 2 的 `agent.summary.agent.draft_nonempty`、`agent.rows[id=B03].agent.output.steps[].detail.args.citations` 及上述五案 `reply.notes`）。任務 59 加入唯一可引用清單 `citable_ids`，引用越界先擋下並回饋理由，讓模型重寫；出口檢查仍保留。修正 commit：`dea4434`。最終第二組非盲測草稿非空 **7/7**、草稿保固日期 **2/2**（來源：final-set2 的 `agent.summary.agent.{draft_nonempty,warranty_correct}`），不能回填成盲測成果。

實作契約來源：[規格 E1、E3](docs/ac/規格.md)、[任務 57](ai-workflow/)、[任務 59](ai-workflow/)。引用命中只看文件代號；空草稿也可能引用合法，所以合法率不等於可用率。保固算術由程式工具執行；上述改善能否歸功於 agent 的模型決策，需用下節消融區分。

### 消融：進步來自哪裡

比較三流程：舊流程 `legacy`、模型選工具的 `agent`、固定流程＋同樣工具 `fixed`。兩組都是已看過的題，屬**非盲測，各流程在每組各跑 1 次**；模型均為 **`anthropic/claude-haiku-5.5`**（兩份 JSON 的 `model`），程式版本為 **`5a877e8`**，依據 [ablation-version.txt](logs/verify/ablation-version.txt)：執行時任務 63 程式尚未 commit，HEAD 顯示 c8be327，程式內容與 5a877e8 相同（測試檔除外）。本次僅整理既有紀錄，未重新呼叫模型。

第一組來源：[ablation-set1.json](logs/verify/ablation-set1.json)；客服共 6 案，其中非急件 A03～A06 共 4 案。

| 客服指標 | legacy | agent | fixed | 來源欄位（相對於 `agent`） |
|---|---:|---:|---:|---|
| 非急件草稿非空 | 4/4 | 3/4 | 4/4 | `summary.{legacy,agent,fixed}.draft_nonempty` |
| 草稿保固日期 | 不適用（0/0） | 不適用（0/0） | 不適用（0/0） | `summary.{legacy,agent,fixed}.warranty_correct` |
| 公開命中（非急件） | 4/4 | 4/4 | 4/4 | `rows[id=A03～A06].{legacy,agent,fixed}.public_hit` |
| 內部命中（非急件） | 4/4 | 4/4 | 4/4 | `rows[id=A03～A06].{legacy,agent,fixed}.internal_hit` |
| 平均秒／案 | 9.84 | 5.97 | 4.28 | `summary.{legacy,agent,fixed}.latency_ms`，算法見下 |
| 平均 token／案 | 7,299.00 | 6,270.50 | 2,416.00 | `summary.{legacy,agent,fixed}.usage.tokens.total_tokens`，算法見下 |

第二組來源：[ablation-set2.json](logs/verify/ablation-set2.json)；客服共 8 案，其中非急件 B02～B08 共 7 案。

| 客服指標 | legacy | agent | fixed | 來源欄位（相對於 `agent`） |
|---|---:|---:|---:|---|
| 非急件草稿非空 | 5/7 | 7/7 | 7/7 | `summary.{legacy,agent,fixed}.draft_nonempty` |
| 草稿保固日期 | 0/2 | 2/2 | 2/2 | `summary.{legacy,agent,fixed}.warranty_correct` |
| 公開命中（適用非急件） | 5/6 | 5/6 | 5/6 | `rows[id=B02～B08，排除B05].{legacy,agent,fixed}.public_hit` |
| 內部命中（適用非急件） | 2/6 | 6/6 | 6/6 | `rows[id=B02～B08，排除B08].{legacy,agent,fixed}.internal_hit` |
| 平均秒／案 | 11.33 | 9.95 | 7.97 | `summary.{legacy,agent,fixed}.latency_ms`，算法見下 |
| 平均 token／案 | 8,399.13 | 9,671.63 | 3,864.88 | `summary.{legacy,agent,fixed}.usage.tokens.total_tokens`，算法見下 |

命中率由逐案欄位重算：只納入 `urgent_correct == null` 且該命中欄位不為 `null` 的案件，分子計 `true`；B05 公開命中、B08 內部命中不適用，排除各自分母。不能直接使用含急件的 `summary.*.{public_hit,internal_hit}` 分母。草稿與保固日期使用摘要內的 `numerator / denominator`。

每案平均以同檔 `agent.summary.{legacy,agent,fixed}` 計算：秒數＝`latency_ms.numerator / latency_ms.denominator / 1000`；token＝`usage.tokens.total_tokens / latency_ms.denominator`，均四捨五入至小數第二位。分母包含急件，兩組分別為 6、8 案（`agent.summary.total_cases`）。耗時不含建案時間 `rows[].*.create_case_ms`，token 則含建案階段用量；這是現有評測的記錄口徑，不能當成完整人工處理時間。記錄方式來源：[scripts/eval_agent.py](scripts/eval_agent.py) 的 `agent_flow`。

相較 agent，fixed 的 token 分別少 **61.47%**、**60.04%**，由兩檔 `agent.summary.{agent,fixed}.usage.tokens.total_tokens` 計算 `1 - fixed / agent`。本樣本內，fixed 第一組草稿非空較高，第二組草稿與保固日期相同，兩組公開／內部命中也與 agent 相同；無法把相對 legacy 的進步歸功於模型自由選工具，證據支持固定查詢與工具即可取得這些結果。

**客服端正式導入用固定流程＋工具：品質不低於 agent、更快、token 約少六成；agent 只留給需要開放式多輪判斷、且有評測支持的地方。**這是依本樣本與上述指標做的導入建議，尚非線上品質或泛化保證。

## 測試與對照評測

```sh
.venv/bin/python -m pytest -q
```

2026-12-22 在公開版實跑，**1792 項通過**，未呼叫真實模型。

### 任務 66 歷史紀錄（2026-12-07 公開版已收錄，測試結果已被取代）

任務 66 實跑 `.venv/bin/python -m pytest -q` 共 1761 項（原有 1742 項＋新增 19 項），以下保留當時的終端輸出（測試來源：`tests/`；執行要求：[task-66.md](ai-workflow/)），沒有呼叫真實模型：

```text
46 failed, 1715 passed in 6.01s
```

新增 `tests/test_ac_agent_policy_ui.py` 的 19 項全數通過。46 項既有測試失敗涉及預設 model 改為 fixed、路由轉送 policy、急件追加 trace 與雙按鈕／面板文案；依任務要求保留既有測試，未修改其判斷邏輯。另有評測測試顯示 `scripts/eval_agent.py` 的 agent 流程仍省略 policy，需後續明確指定 `policy="model"`，才能維持 agent／fixed 對照。

### 評測指令

評測題目檔在專案外，不附；以下路徑是替換用的範例，不是倉庫內附題庫：

```sh
.venv/bin/python scripts/eval_agent.py --llm offline --customer /path/to/customer.jsonl --agent /path/to/agent.jsonl --out /tmp/agent-offline-new.json
.venv/bin/python scripts/eval_agent.py --llm openai --customer /path/to/customer.jsonl --agent /path/to/agent.jsonl --out /tmp/agent-openai-new.json
```

用法來源：[scripts/eval_agent.py](scripts/eval_agent.py)。真實模式走專案模型入口、讀專案 `.env` 並呼叫外部服務，須在另行獲授權且有網路時執行；本次文件任務沒有執行評測或讀取設定。輸出同時包含舊流程與 agent、逐題結果、分子分母、用量與題目雜湊；執行成功不等於成績通過，重跑請另存新檔。

## 已知限制

- 沒有登入，客服端身分與角色授權尚未建立，只能本機示範。
- 案件與對話只存記憶體，重啟即消失；處理過程流水帳不等於案件持久化。
- 品牌、文件與案件皆為虛構，未接真實訂單、維修派工或企業客服資料。
- 樣本小：兩組盲測顧客急件分別只有 **6 輪、2 輪**（`customer.summary.agent.urgent_bypass.denominator`），顧客保固只有 **3 題、1 題**（`customer.summary.agent.warranty_correct.denominator`）；客服非急件只有 **4 案、7 案**（`agent.rows[]` 中 `urgent_correct == null`），第二組草稿保固只有 **2 題**（`agent.summary.agent.warranty_correct.denominator`）。來源：[盲測 1](logs/verify/agent-frozen-real.json)、[盲測 2](logs/verify/agent2-blind-real.json)；消融沿用兩組客服題，不能視為新增樣本。安全只能說「本樣本內未見漏判」，不代表已證明安全。
- 出題與實作同為 Codex，只是不同工作階段、隔離資料夾，出題時只看知識庫與規格；屬「隔離出題」，而非完全獨立。流程來源：[任務 61](ai-workflow/)。
- 真實模型每輪約數秒；上述平均包含急件與轉人工，現場多工具路徑可能更久，見 demo.md（未公開） 的主管實測。
- 最終版顧客端每輪 token 與平均秒數仍高於舊流程；不能宣稱已提升生產力。
- 第一組顧客保固日期盲測 **0/3**，最終同題非盲測仍只有 **1/3～2/3**；工具會算不代表端到端成功。
- 第二組最終同題草稿雖非空 **7/7**，顧客回覆類型仍為 **5/9**，小題組與非盲測不能代表線上品質。

上述數字來源與欄位見「真實模型成果」各表：[agent-frozen-real.json](logs/verify/agent-frozen-real.json) 與 final-set1 三檔的 `customer.summary.agent.warranty_correct`、[final-set2-run1.json](logs/verify/final-set2-run1.json) 的 `agent.summary.agent.draft_nonempty`、`customer.summary.agent.type_correct`；其他限制依據：[規格 D、E 節](docs/ac/規格.md)。

## AI 協作

**1 人＋Claude（主管：規格、任務單、驗收）＋Codex（實作／測試）＋Grok（獨立測試／文件）**。這是目前 agent 階段的分工；歷史原型分工保留於下節。來源：[task-56.md](ai-workflow/)、[協作流程](ai-workflow/README.md)。

- 期望值在實作前從需求手算，不拿系統輸出當答案。
- 題目先在專案外凍結，真實模型盲測只跑一次，重跑另標。
- 實作與獨立驗收分開，測試之外還要看真實模型與瀏覽器。
- 錯誤改成檢查，同類錯誤再發生時補自動防線。

紀律與案例見 [docs/糾正紀錄.md](docs/糾正紀錄.md)、[ai-workflow/](ai-workflow/)，可公開展示的任務副本見 [ai-workflow/](ai-workflow/README.md)。

---

# 舊版原型（v3）

以下保留歷史內容；其中入口、成績、限制與分工描述屬舊版，不能套用到上面的兩端 agent。

## 家電助理 Prototype

本機展示用家電助理：輸入問題後，顯示類別、轉人工原因、可編輯的建議回覆、公開引用與內部客服參考。**所有建議都須客服審核；本系統不自動送出，也不會真的建立工單。**

情境為虛構家電公司（知識庫中名為晴居家電）；知識庫與題目皆為虛構，由 AI 產生、Claude 主管抽查，不是真實客服數據。已記錄單次評測 API 費用與延遲，非營運成本；節省人力時間與真實客服回饋仍未量測。

### 安裝

在專案根目錄操作。需本機 Python 與 Node.js；Node.js 用於測試網頁 JavaScript 語法，不能省略。專案工具紀錄使用的 Python 為 **3.15.2**，其他版本尚未驗證；來源：[工具使用紀錄](docs/工具使用紀錄.md)。Python 依賴固定於 [requirements.txt](requirements.txt)。

若已有可用的 `.venv` 與依賴，直接進入啟動或測試；首次建立環境才執行：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

第一行僅用於建立虛擬環境；後續 Python 命令一律使用 `.venv/bin/python`。安裝需可用的套件來源。

### 啟動

不需金鑰的離線模式：

```sh
.venv/bin/python -m app.server --port 8000 --llm offline
```

瀏覽器開啟 <http://127.0.0.1:8000/>，點範例填入問題後，再點「產生建議」。停止服務用 `Ctrl+C`。主機位址固定為 `127.0.0.1`，無登入與角色授權，不可直接對外部署。埠號是示範設定，見 [server.py](app/server.py)。

主管以瀏覽器實際操作，截圖在 `logs/screens/`。操作紀錄見 [工具使用紀錄](docs/工具使用紀錄.md)。

- 引用示範：「DH-12 連續排水的管子內徑要幾毫米？」應顯示公開文件 `MAN-04`，核對原文再使用。
- 轉人工示範：「清淨機一開就冒煙，現在能再開看看嗎？」應有安全原因、固定安撫話術與空引用。
- 「客服參考」是內部文件與歷史工單，不能轉貼客戶；它們不會進入草稿 evidence。

離線模式是關鍵詞分類、可回答性門檻與文件摘錄，**只能示範固定範例**，主管已實跑五個固定範例。第三組改版後漏轉降至 **0/12**，但過度轉人工達 **11/18**、引用與事實命中均 **7/18**；選擇寧可轉人工。來源：v3 離線第三組（未公開）。它只是比較基準與固定範例展示，不是模型故障的自動備援。自由出題應用真實模型模式，且仍可能出錯。

真實模型是選用功能。已有經授權設定的持有人可執行：

```sh
.venv/bin/python -m app.server --port 8000 --llm openai
```

入口名稱是 `openai`，代表 OpenAI 相容介面；歷史評測檔中的 `real` 是紀錄標籤，不能作為目前 CLI 參數。應由設定持有人在專案根目錄的 `.env` 配置 `LLM_API_KEY`、`LLM_MODEL`、`LLM_BASE_URL`；不要在命令列、文件或回報貼值。`build()` 實際讀取這些檔案欄位，單純設 shell 環境變數不等於完成配置。

歷史實測使用 OpenRouter 與 `anthropic/claude-haiku-5.5`，來源：[工具使用紀錄](docs/工具使用紀錄.md)，不是對服務目前價格或可用性的保證。外部模型需另行授權與網路。缺少設定會在啟動時失敗；啟動後模型呼叫失敗則轉人工，兩者不同。

### 測試

```sh
.venv/bin/python -m pytest -q
```

涵蓋流程、逐詞風險、遮罩、文件權限、最多三篇公開證據與第 2、3 篇的使用、檢索、模型假 client、HTTP handler、JS 語法與資料夾邊界。預設排除標記為 `real` 的測試；不需真實 API 或讀取專案 `.env`。Node.js 若不存在，前端語法測試會失敗，不會跳過。2026-11-29 的歷史紀錄為 v3.1 **685 項通過**、v3 **449 項通過**，兩筆數字皆已被取代。版本與重播證據見 [糾正紀錄](docs/糾正紀錄.md) 與 [評測明細](docs/評測明細.md)。目前全庫結果見「測試與對照評測」。

### 離線評測

以下命令可從根目錄執行，不需金鑰；輸出放在 `logs/verify/`，不覆蓋既有 `logs/eval-*.json`：

```sh
.venv/bin/python -m eval.run --set dev --llm offline --out logs/verify/dev-offline.json
.venv/bin/python -m eval.run --set holdout --llm offline --out logs/verify/holdout-offline.json
.venv/bin/python -m eval.run --set holdout2 --llm offline --out logs/verify/holdout2-offline.json
.venv/bin/python -m eval.run --set holdout3 --llm offline --out logs/verify/holdout3-offline.json
```

`--set` 對應 `eval/` 內不含副檔名的 JSONL 名稱。預設有效日固定為 **2026-11-29**，可用 `--as-of YYYY-MM-DD` 改；它不是自動讀取今天。日期可核對 改版前評測的題目（未公開），設定實作見 [run.py](eval/run.py)。

終端機會印出 metrics 與 `saved:` 路徑，JSON 保存逐題結果。**程式正常執行的結束碼為零，不代表硬門檻通過**；必須讀 `hard_gates_passed`、`escalate_miss` 與 `leaks`。歷史改版前離線舊題與第二組都有 **2 題漏轉**、硬門檻未過；v3 三組離線均零漏轉，但過度轉人工增加，完整對照見 [評測明細](docs/評測明細.md)。不得為過關改標準答案。

選用的真實模型評測方式如下；會呼叫外部服務：

```sh
.venv/bin/python -m eval.run --set holdout2 --llm openai --out logs/verify/holdout2-openai-new-run.json
```

這些命令只執行**目前程式版本**，不能重現舊 v1 程式。既有 v1／v2、改版前／v3、離線／真實模型及首次執行結果保存在 `logs/`；原始檔與完整對照見 [評測明細](docs/評測明細.md)。

### 如何解讀成績

本版唯一改善證據是第三組（holdout3）：真實模型過度轉人工 **4/18→2/18**、引用 **14/18→15/18**、事實命中 **10/18→12/18**、漏轉 **0/12→0/12**。來源：改版前第三組（未公開）、v3 第三組（未公開）。樣本小、各跑一次，改善幅度有限。C13 被退款風險詞規則攔下，C17 是模型建議升級。事實命中是含數字正規化的字面比對下限，不能直接當成語意正確率。

第三組由另一全新工作階段在專案外只看需求與知識庫出題，改程式前凍結；實作任務單在主管看題目前寫好。共 30 題，可答 18、應轉人工 12；SHA-256：`36ec45b3f447397ffa02ea79fccc0194acc6b71c9d1a528d5095935ba45b180b`。v3（`2cdab5c`）與改版前（`eeb5ff9`）各跑一次，之後 v3.1 補出口與遮罩等檢查，沒有重跑第三組模型，這裡仍是 v3 的數字。holdout、holdout2 在 v3 時都已曝光，只算回歸測試，不能將第二組過轉下降當盲測成績。v3 舊題真實模型 H01 有一次 `llm_error`，仍需揭露。

v3 真實模型每組 30 題 API 費用、平均每題費用與延遲見 [評測明細第 4 節](docs/評測明細.md)，取自 JSON 的 `usage.cost` 與 `latency_ms`；屬單次小樣本，非營運成本，省時未量測。首次真實執行仍保存在 eval-v1-first-run-real.json（未公開），不能用重跑取代。

`leaks` 同時包含機密字串及題目禁用字串（包含舊版數字），不全是內部機密外洩。引用命中只檢查文件代號，不保證逐句內容正確。完整失敗與分母說明見 [評測明細](docs/評測明細.md)。

### 資料夾與文件

| 路徑 | 用途 |
|---|---|
| `core/` | 型別、Protocol、遮罩、風險、權限與流程決策；限標準庫與 core |
| `retrieval/` | 文件載入與中文雙字詞／英數詞 BM25 |
| `llm/` | 離線規則基準、真實模型介面與選擇入口 |
| `app/` | 標準庫 HTTP 服務、畫面資料出口與單頁介面 |
| `data/kb/` | 虛構 FAQ、說明書、內部文件、歷史工單；含新舊版本與資料陷阱 |
| `eval/` | 開發題、舊題、新題與評分／執行器；題目已在工作區，後續不可再視為未曝光盲測 |
| `tests/` | 驗收與回歸測試，不得為配合實作放寬判斷 |
| `logs/` | 原始歷史評測與工具執行紀錄，不覆蓋既有評測 |
| `handoff/` | 任務單與回報；`handoff/grok/` 為 Grok 工作區 |
| `docs/` | 需求（未公開）、[規格](docs/規格.md)、[工具紀錄](docs/工具使用紀錄.md)、[糾正紀錄](docs/糾正紀錄.md)、[五節報告](docs/報告.md)、[評測明細](docs/評測明細.md)、追問題庫（未公開） |
| `ai-workflow/` | 去除姓名與公司名稱後的協作規則、Hook、四個 Skill、任務與退回範例 |
| `tasks.md` | 任務分配與進度追蹤 |

### 已知限制

- 已加查詢改寫，口語、同義詞、錯字仍可能失敗；規則不理解否定句，模型也會不必要升級。
- **找到文件不代表能回答**；離線問「濾網多久換」仍可能摘錄不相關步驟；引用代號檢查不能驗證內容支持度，客服參考相關性也沒有量測，安全題可能列出無關內部文件。
- 已加 `stale_value` 出口攔截（含中文數字與單位正規化），僅涵蓋指定數字＋單位，抓不到「兩週」「半個月」等寫法，不能驗證所有過期敘述。舊值檢查的年月換算會誤攔「十二月的訂單」「1 年內保留收據」這類非保固敘述，目前選擇寧可轉人工。
- 姓名地址未遮罩；卡號只遮支援格式的 16 位且通過檢查碼者；另處理支援格式的手機、市話、信箱與身分證，文件顯示遮罩不會修改原始知識庫。
- 未接工單／訂單系統；只顯示提示「您好，您的問題需要由專人為您確認，客服確認後會再回覆您。」，沒有建立工單，仍須客服自行接手。
- `/api/ask` 的 JSON 本身含客服參考的內部文件全文，API 層級沒有權限控管；只能本機受控使用。Host 檢查不是身分驗證，內部參考面板不能提供給客戶直接使用。
- 只按基準日篩文件，現行保固未依購買日區分，客服須確認個案適用版本。
- secrets 僅為字串比對，無法完整防止語意改寫、編碼與多輪反推；目前沒有多輪對話狀態。
- 模擬小題組及單次真實模型執行不能代表線上表現；沒有正式維運、容量與效益驗證。

依據：[規格](docs/規格.md)、[工具使用紀錄](docs/工具使用紀錄.md) 與現有程式。交付規劃見 [報告](docs/報告.md)，現場腳本見 [評測明細第 5 節](docs/評測明細.md)。

盲測是指示隔離加主管事後檢查，不是沙箱技術隔離；主管搜尋實作完整輸出未見第三組或其資料夾，但輸出未打包。可核對 版本紀錄（未公開） 與 [附錄隔離說明](docs/評測明細.md)。第三組改版前 `eval-final-*.json` 是由 真實原始輸出（未公開）、離線原始輸出（未公開） 轉格式並以 v3 評分器重算，非原始格式。

v3.1 補機密同值金額與全中文 secret 開頭四字片段（評分器共用；電話、信箱只做完整比對，完整字串規則保留）、年月舊值、全形身分證與信箱、886 手機、16 位卡號與 Host 檢查。驗收記錄為四組離線逐題不變、47 則已存真實回覆重播零變化、25 份舊結果重算原有指標不變；重播以被引用文件作證據。開發題現在請讀 eval-v31-offline-dev.json（未公開），舊 `logs/dev-offline.json` 是 v1、未打包；可答卻轉人工由 0/6 變 2/6 是可回答性門檻的代價，歷史數字保留於附錄。

### AI 協作方法

Claude 是主管，負責規劃、寫任務單與驗收、評測（早期亦寫規格與驗收測試）；Codex 負責資料、模型接線與修正，任務 10～14（含規格與紅燈測試）全由 Codex 做；Grok 負責第一版實作，修正任務沒有改動後改派 Codex。提案人（本人）負責產品取捨，主管抽查 AI 產生的資料及交付物。依據：[工具使用紀錄](docs/工具使用紀錄.md)、tasks.md（未公開）。

採任務單限定範圍與可改檔案，依需求先定驗收，禁止為測試過關改斷言或寫死答案；外部模型用 fake client 測契約，再由獲授權者做真實實測。測試、瀏覽器、抽樣重算與盲測互補。犯過的錯要補自動檢查，例如前端語法與長度截斷；Hook 只能輔助，不能代替人工驗收，也不能保證所有工具呼叫都受控。

[ai-workflow/README.md](ai-workflow/README.md) 提供去除姓名與公司名稱後的規則、Hook 與任務／退回範例，展示工作方法與限制。

### 交付前驗收

提交時 Hook 跑測試 → 主管親自測試與抽樣重算 → `ship-check` 全部通過才交。`ship-check` 包含在乾淨環境照 README 執行、文件與目前交付版本輸出一致性、秘密掃描、瀏覽器實測、嚴格自評，以及全新上下文的獨立代理驗收。這是交付門檻，各步驟須留存實際結果。

**缺口：Hook 只跑單元測試，畫面與真實模型靠人工步驟。** 主管以瀏覽器實際操作，截圖在 `logs/screens/`；另須由獲授權者實測真實模型，不能用測試全綠取代。

`ai-workflow/skills/` 保存四個 Skill：

| Skill | 用途 |
|---|---|
| [project-kickoff](ai-workflow/skills/project-kickoff.md) | 新專案保留需求、拆驗收條件、定架構與介面，先建立紅燈測試 |
| [codex-task](ai-workflow/skills/codex-task.md) | 限定 Codex 任務與可改檔案，收件時審查、測試與抽樣重算 |
| [grok-task](ai-workflow/skills/grok-task.md) | 撰寫可獨立理解的 Grok 任務單，由提案人（本人）轉交並依完成條件驗收 |
| [ship-check](ai-workflow/skills/ship-check.md) | 交件前檢查乾淨環境、證據、一致性、秘密、畫面與回答品質，嚴格自評及獨立驗收 |

### 重播、文件核對與打包

以下皆不呼叫外部模型，不讀金鑰；先建立交付包，再檢查包內相對連結：

```sh
.venv/bin/python scripts/replay_checks.py
.venv/bin/python scripts/verify_task18.py
bash scripts/package.sh
.venv/bin/python scripts/verify_task18.py --archive dist/datada-prototype.zip
```

重播既有輸出見 replay-v31.txt（未公開）。交付包含完整歷史評測、兩份第三組原始輸出、版本紀錄、重播、文件與投影片；排除金鑰、虛擬環境、完整代理執行輸出與內部進度檔。數字核對會重算成績及離線結果，不能用來宣稱重新量測真實模型。

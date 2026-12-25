# 社福職位雷達（Welfare Job Radar）

每日讀取香港社福機構嘅官方招聘資料，搵出要社工資格嘅職位，標示學歷級別同年資要求，再出一個可以搜尋嘅網頁。
程式核心沿用 Teaching Job Radar（Claude edition）：同一套讀取、去重、狀態頁同通知機制，只係換咗來源、分類規則同網頁預設。

## 來源（`config/sites.yaml`）

| 類型 | 來源 |
|---|---|
| 職位板 API | 社聯「社福機構職位空缺」 |
| 職位列表（每個職位一頁） | 保良局、香港耀能協會、救世軍、基督教家庭服務中心、協康會、扶康會、楊震、靈實、香港青少年服務處、博愛醫院、中華基督教青年會 |
| 每週 PDF | 鄰舍輔導會、救世軍社會服務部 |
| 職位表連每週 PDF | 匡智會（只睇最近兩個月） |
| 單頁全文 | 小童群益會、香港心理衞生會、浸信會愛羣 |
| 要自己睇 | 仁濟醫院社會服務部（每週 PDF 放喺 robots.txt 唔准讀嘅資料夾，程式唔會繞過） |

冇列入嘅大機構：東華三院（只登 CTgoodjobs 同明報 JUMP）；明愛、耆康會、家福會、路德會、仁愛堂（Cloudflare 擋機械人）；
聖公會福利協會、青協、懷智（robots.txt 禁止自動讀取）。呢批要靠求職網電郵提示，暫時未做。

求職網由程式直接讀，2026-12-25 試過，唔得，唔使再試：

- CTgoodjobs：robots.txt 准一般程式讀（要求相隔 2 秒），但實際回 HTTP 403 要求瀏覽器驗證。
- JobsDB：robots.txt 唔准讀 `/job/` 廣告頁，亦唔准讀唔係以 `?keywords` 或 `?advertiserid` 開頭嘅查詢網址；
  准讀嘅搜尋列表（`/jobs?keywords=…`）同樣回 HTTP 403 要求瀏覽器驗證。
- 人才辦網站（hkengage.gov.hk）有轉載求職網廣告，但搜「社工」只有十幾個，幾乎全部係主任或經理級，冇用。

所以求職網只可以喺每日報告人手補查：JobsDB 列表用 WebFetch（時得時唔得，要一頁一頁開），CTgoodjobs 要用瀏覽器。

## 「合適」點樣計（`config/preferences.yaml`）

- 要社工資格（職位名或者內文寫明註冊社工、社會工作學位／文憑）。
- 學歷級別喺 `welfare.levels` 入面，預設學位級同文憑級都計。「文憑加 N 年或者學位」當學位級；「文憑或以上」當文憑級。
- 學位持有人嘅**必須**年資唔超過 `welfare.max_required_years`（預設 2）。「有經驗優先」唔當要求。
- 職位名唔係管理／督導職級（`welfare.senior_titles`）。
- `welfare.less_preferred`（院舍、學校社工、復康、偏遠地區）嘅職位仍然計「啱」，但會標「非首選」同排後啲。復康指殘疾人士服務同精神健康服務；廣告只係寫「有相關經驗優先」唔計。

級別係睇廣告寫嘅學歷要求，唔係睇職銜，因為各機構叫法唔同（ASWO、社工 I、SW3、社會工作員）。
判斷係規則式，申請前要開官方頁核對。

## 執行

```
pip install -r requirements.txt
python -m unittest discover -s tests && node --test tests/*.test.mjs
python -m monitor.run                 # 讀全部來源，寫入 data/store.json 同 dist/data
python -m monitor.run --sources naac  # 只讀一個來源
```

部署方法同教席版一樣，見 `SETUP_zh-HK.md`：推上 GitHub、用 Actions 部署 Pages、手動行一次「Daily vacancy monitor」。
Discord 通知預設關閉，設好 `DISCORD_WEBHOOK_URL` 之後先喺 `preferences.yaml` 開返。

## 邊啲職位計做「啱」

網頁「全部職位」預設只顯示程式判斷為「啱申請」嘅職位（可以轉做「所有社工職位」或者「全部職位」）：

1. **係社工職位**：職位名寫明社工／社會工作，或者廣告要求申請人係註冊社工，或者只接受社工學歷。
   「社會科學、心理學、社會工作或相關學科」呢類一列學科嘅要求唔計（例如 Research Assistant）；「註冊社工優先」同「交由註冊社工跟進」都唔計。
2. **學歷級別**喺 `preferences.yaml` 嘅 `welfare.levels` 之內（預設學位級同文憑級）。
3. **要求年資**唔超過 `welfare.max_required_years`（預設 2 年；「優先」唔當係要求）。
4. **唔係主管／督導職級**（`welfare.senior_titles`）。

## 網頁同每日報告

網頁（`dist/`）得三頁：**今日報告**（一入去就見）、**全部職位**（資料庫，可以搵同篩選）、**來源**（每個機構今日讀成點，同程式讀唔到、要自己睇嘅機構）。

每日報告唔係程式寫嘅：`tools/welfare_report.py candidates` 列出最近新出同快截止嘅職位，寫報告嘅人（或者 AI）讀完廣告之後決定報邊啲、
補查求職網上面機構網站冇嘅職位，再用 `tools/welfare_report.py publish decisions.json` 寫入 `dist/data/report.json`。
職位名、連結、截止日一律由資料帶出，唔由人手打；人手補查嘅職位要寫明來源同連結。報告入面唔可以有任何人嘅個人資料。
`dist/manual-sources.json` 係程式讀唔到嘅機構名單。
報告頁顯示七日：當日嘅報告，加之前六日報過而仲未截止嘅職位（每日一組、每個職位一行）。之前嗰六日由 `publish` 由上一份報告帶落嚟，
已截止或者落咗架嘅會自動除去；每份報告亦帶住 45 日內報過嘅職位清單，所以同一個職位唔會報兩次，除非佢快截止。

## 核對過同未核對嘅地方

寫讀取規則嘅環境連唔到機構網站，只可以喺 GitHub Actions 行完之後睇 `dist/data/jobs.json` 嘅結果，再對住真網頁改。
頭兩輪行完之後改咗：標題（連結只寫「Apply」「Read more」嗰啲）、職位編號、分頁、小童群益會同匡智會嘅版面、協康會只有英文版嘅職位。
未核對：小童群益會只登英文嘅職位，程式會用 `Accept-Language: en` 再讀一次同一頁，未知網站係咪咁樣分語言。

想睇某個來源實際讀到乜，可以手動行「Probe sources」（`tools/probe.py`），佢唔會改已儲存嘅資料。

`tests/teaching/` 係原本教席版嘅設定，只用嚟行返核心程式嘅測試。

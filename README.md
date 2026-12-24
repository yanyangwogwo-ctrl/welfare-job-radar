# 社福職位雷達（Welfare Job Radar）

每日讀取香港社福機構嘅官方招聘資料，搵出要社工資格嘅職位，標示學歷級別同年資要求，再出一個可以搜尋嘅網頁。
程式核心沿用 Teaching Job Radar（Claude edition）：同一套讀取、去重、狀態頁同通知機制，只係換咗來源、分類規則同網頁預設。

## 來源（`config/sites.yaml`）

| 類型 | 來源 |
|---|---|
| 職位板 API | 社聯「社福機構職位空缺」 |
| 職位列表（每個職位一頁） | 保良局、香港耀能協會、救世軍、基督教家庭服務中心、協康會、匡智會、扶康會、楊震、靈實、香港青少年服務處、博愛醫院、中華基督教青年會 |
| 每週 PDF | 鄰舍輔導會、仁濟醫院社會服務部、救世軍社會服務部 |
| 單頁全文 | 小童群益會、香港心理衞生會、浸信會愛羣 |

冇列入嘅大機構：東華三院（只登 CTgoodjobs 同明報 JUMP）；明愛、耆康會、家福會、路德會、仁愛堂（Cloudflare 擋機械人）；
聖公會福利協會、青協、懷智（robots.txt 禁止自動讀取）。呢批要靠求職網電郵提示，暫時未做。

## 「合適」點樣計（`config/preferences.yaml`）

- 要社工資格（職位名或者內文寫明註冊社工、社會工作學位／文憑）。
- 學歷級別喺 `welfare.levels` 入面，預設只計學位級。「文憑加 N 年或者學位」當學位級；「文憑或以上」唔當。
- 學位持有人嘅**必須**年資唔超過 `welfare.max_required_years`（預設 2）。「有經驗優先」唔當要求。
- 職位名唔係管理／督導職級（`welfare.senior_titles`）。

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

## 未驗證嘅地方

寫呢批讀取規則嘅環境連唔到機構網站，所以 19 個來源都未對住真網頁行過，只用仿照實際版面嘅樣本測試。
第一次喺 GitHub Actions 行完，要睇狀態頁邊個來源報錯，再逐個修正。最冇把握係仁濟 PDF 同三個單頁全文來源嘅分段。

`tests/teaching/` 係原本教席版嘅設定，只用嚟行返核心程式嘅測試。

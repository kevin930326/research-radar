# 量測環境怎麼用（Story 6.3、ADR-0079）

量測環境是另一套服務（Compose 專案 `radar-bench`），有自己的資料庫、自己的檔案儲存（RustFS），只放量測腳本
自己產生的測試資料。它和你平常開發用的那一套（專案 `radar`）完全分開：名字、資料庫、儲存、埠都不同。

設定寫錯時它不會起來：api 和 worker 啟動時都會檢查三件事（三道保護），任何一件沒過就停：

1. 連的資料庫名稱要以 `_bench` 結尾。
2. 資料庫裡不能已經有論文，也不能有 email 不是 `@example.test` 的成員。
3. 不能設定 Anthropic 或 Cloudflare Workers AI 的金鑰（量測不花錢）。

另外，檔案儲存的前綴要是 `bench/`、bucket 名稱要以 `-bench` 結尾。量測環境裡跑任何 `radar` 指令（包括遷移）也會先
檢查設定，不對就不做。

下面的指令都在 repo 的根目錄執行。

## 開

```sh
deploy/bench.sh up
```

第一次會建映像，要幾分鐘。最後會在 api、worker 裡各檢查一次三道保護，做完印「量測環境起來了」，api 只開在本機的
18000 埠。

## 量

```sh
python3 deploy/bench_measure.py --out <放結果的資料夾>
```

每一項量 3 次，結果是一份 JSON 和一份 Markdown 表。量的 PDF 是執行時產生的，量完就刪。

- 表裡只有成功的那幾次；讀檔結果不對、或量的時候記憶體不夠被核心砍掉（OOM）的那一次，列在表下面的「失敗」，這時
  指令最後的結束碼是 1。
- 第一頁文字很多的那份 PDF 如果讀不了、原因是超過讀檔的記憶體上限，會列在「讀不了、照實記錄」，不算失敗。
- 「同時跑兩個排程指令」與「讀檔的同時跑兩個排程指令」這三項，表格的「共同區間」是 worker 裡一個小程式（watcher）
  親眼看到它們同時在跑的時間（毫秒）；沒看到同時在跑，那一次算失敗。旁邊一欄是 watcher 兩次查看之間最長隔了多久，
  比這更短的重疊它看不到，也不算。
- 每一項開始前，排程佇列裡要是空的（沒有還在等或正在做的工作）；不是空的就先等它做完，等太久那一次算失敗、後面的
  不量。腳本不會刪佇列裡的工作。
- 量到一半出錯（例如 worker 被核心砍掉）：已經量好的照樣寫進結果，最後一節寫停在哪，結束碼是 1。登出沒成功也是 1。
- 最後一項（2026-12-19 加）`worker-read-50mib-with-two-enqueues-llm-library`：和「讀 50 MiB 的同時跑兩個排程指令」
  一樣，但 worker 這一次啟動時先把 Anthropic 程式庫讀進記憶體（正式主機的 worker 第一次做 AI 工作就會讀進來、之後一直
  留著）。腳本重啟 worker 之前在容器裡放一個標記檔，worker 看到它才先讀；只讀程式庫，不連線、不呼叫模型（量測環境本來
  就沒有金鑰）。其他項目重啟 worker 之前一律先拿掉標記，並確認那一次**沒有**讀（看不到那一次啟動的紀錄就停下、寫「無法確認」）；量到一半當掉留下標記也一樣，重跑結果
  不受影響；量完最後一項也會拿掉標記、重啟 worker 回到一般狀態。表格下面另有一節列每次的證據、失敗那幾次已經量到的峰值與
  OOM，和沒讀的同一項比「最少剩餘」少了多少（只比較成功的輪次）。**量到的是下限**：只讀程式庫，沒有建 client、沒有處理回應，
  正式主機的 worker 做過 AI 工作之後還會多一些，判斷夠不夠時要留安全距離。
  - 重跑時要先通過前置檢查（含三道保護）才會拿掉標記。被保護擋下（例如上一次留下的資料讓資料庫不是空的）就停在那裡、
    標記還留著：照下面「手動刪掉量測資料庫與 `bench/` 底下的檔案」重建量測環境再 `deploy/bench.sh up`（容器重建，標記也
    一起消失），再重跑。
  - 停在「無法確認 worker 這次啟動有沒有載入…」：這次啟動的日誌可能被輪替掉了（每個容器只留 3 份、每份 10 MiB）。先
    `deploy/bench.sh down` 再 `deploy/bench.sh up`，再重跑；`up` 被三道保護擋下就照上一點重建。
- 加 `--scale 0.02` 之類的小倍數只是試跑：項目名稱前面有「試跑-」，表格第一行也會寫「不是正式量測」。

## 關

```sh
deploy/bench.sh down
```

只停容器；量測資料庫和儲存裡的東西留著，下次 `up` 接著用。確認都停了：

```sh
docker compose --env-file /dev/null -p radar-bench -f compose.bench.yaml --profile measure ps --all
```

（沒有任何一列就是都停了；`--profile measure` 連量測時用的取樣容器一起看。）

## 手動刪掉量測資料庫與 `bench/` 底下的檔案

量測資料庫和檔案各自放在一個 volume（像一個只給這套服務用的硬碟）。先關掉量測環境，再刪這兩個 volume：

```sh
deploy/bench.sh down
docker volume rm radar-bench_bench-db-data radar-bench_bench-rustfs-data
```

- `radar-bench_bench-db-data`：量測資料庫（`radar_bench`）。
- `radar-bench_bench-rustfs-data`：量測的檔案儲存，`bench/` 底下的檔案都在這裡（這個儲存只給量測用）。
- 只刪名字開頭是 `radar-bench_` 的。**不要刪** `radar_` 開頭的（那是開發環境的真實資料）。
- 刪了之後下次 `deploy/bench.sh up` 會從空的重新建。

只想清掉 `bench/` 底下的檔案、資料庫留著（量測環境要開著）：

```sh
docker compose --env-file /dev/null -p radar-bench -f compose.bench.yaml run --rm --no-deps -T api \
  python -I -c 'import os, boto3
c = boto3.client("s3", endpoint_url=os.environ["RADAR_OBJECT_STORE_ENDPOINT_URL"], region_name=os.environ["RADAR_OBJECT_STORE_REGION"], aws_access_key_id=os.environ["RADAR_OBJECT_STORE_ACCESS_KEY_ID"], aws_secret_access_key=os.environ["RADAR_OBJECT_STORE_SECRET_ACCESS_KEY"])
b = os.environ["RADAR_OBJECT_STORE_BUCKET"]
n = 0
for page in c.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix="bench/"):
    for o in page.get("Contents", []):
        c.delete_object(Bucket=b, Key=o["Key"]); n += 1
print("刪了", n, "個")'
```

## 事後自己數開發資料庫（只讀）

量測不會碰開發資料庫；想自己確認時，量測前後各跑一次，兩次的數字要一樣。這幾個指令只讀
（`default_transaction_read_only=on`：這次連線裡任何寫入都會被拒絕）。

論文數、成員數、上傳項目數：

```sh
docker compose -p radar exec -T -e PGOPTIONS='-c default_transaction_read_only=on' db \
  psql --username postgres --dbname radar --tuples-only --no-align --command \
  "SELECT (SELECT count(*) FROM paper) AS papers, (SELECT count(*) FROM member) AS members, (SELECT count(*) FROM upload_item) AS upload_items"
```

開發的檔案儲存裡 `pdf/` 底下有幾個檔（只列、不改）：

```sh
docker compose -p radar exec -T api python -I -c 'import os, boto3
c = boto3.client("s3", endpoint_url=os.environ["RADAR_OBJECT_STORE_ENDPOINT_URL"], region_name=os.environ["RADAR_OBJECT_STORE_REGION"], aws_access_key_id=os.environ["RADAR_OBJECT_STORE_ACCESS_KEY_ID"], aws_secret_access_key=os.environ["RADAR_OBJECT_STORE_SECRET_ACCESS_KEY"])
n = sum(len(p.get("Contents", [])) for p in c.get_paginator("list_objects_v2").paginate(Bucket=os.environ["RADAR_OBJECT_STORE_BUCKET"], Prefix=os.environ.get("RADAR_OBJECT_STORE_PREFIX", "") + "pdf/"))
print("pdf/ 底下", n, "個")'
```

（開發的 api 沒設定物件儲存時，第二個指令會說找不到 `RADAR_OBJECT_STORE_ENDPOINT_URL`，代表開發環境還沒有任何上傳的檔案。）

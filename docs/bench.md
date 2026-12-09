# 量測環境怎麼用（Story 6.3、ADR-0079）

量測環境是另一套服務（Compose 專案 `radar-bench`），有自己的資料庫、自己的檔案儲存（RustFS），只放量測腳本
自己產生的測試資料。它和你平常開發用的那一套（專案 `radar`）完全分開：名字、資料庫、儲存、埠都不同。

設定寫錯時它不會起來：api 和 worker 啟動時都會檢查三件事（三道保護），任何一件沒過就停：

1. 連的資料庫名稱要以 `_bench` 結尾。
2. 資料庫裡不能已經有論文，也不能有 email 不是 `@example.test` 的成員。
3. 不能設定 Anthropic 或 Cloudflare Workers AI 的金鑰（量測不花錢）。

下面的指令都在 repo 的根目錄執行。

## 開

```sh
deploy/bench.sh up
```

第一次會建映像，要幾分鐘。做完會印「量測環境起來了」，api 只開在本機的 18000 埠。

## 量

```sh
python3 deploy/bench_measure.py --out <放結果的資料夾>
```

每一項量 3 次，結果是一份 JSON 和一份 Markdown 表。量的 PDF 是執行時產生的，量完就刪。

## 關

```sh
deploy/bench.sh down
```

只停容器；量測資料庫和儲存裡的東西留著，下次 `up` 接著用。確認都停了：

```sh
docker compose --env-file /dev/null -p radar-bench -f compose.bench.yaml ps --all
```

（沒有任何一列就是都停了。）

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

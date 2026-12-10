#!/usr/bin/env bash
# 量測環境的開關（Story 6.3、ADR-0079）。在 Mac 上、repo 的任何位置都可以執行：
#
#   deploy/bench.sh up     # 起 radar-bench：db 與 RustFS → 建量測資料庫 radar_bench → 遷移 → 建 bucket → api、worker
#   deploy/bench.sh down   # 停掉 radar-bench 的容器（含 sampler）；volume（量測資料庫與物件）留著
#
# - 每一個 docker 指令都經下面的 bench_compose：一定帶 `-p radar-bench` 與 `-f compose.bench.yaml`，
#   `--env-file /dev/null`（不讀 repo 根目錄的 .env）。不碰開發環境（radar）或任何別的 Compose 專案
#   （tests/arch/test_bench_env.py 掃這支腳本）。
# - down 不刪 volume、不 prune。要刪量測資料庫與物件，照 docs/bench.md 手動做。
# - 等待都是有條件的：`up --wait` 等健康檢查（db 的 pg_isready、api 的 /readyz），不等固定秒數。
# - 量測本身用 deploy/bench_measure.py（另外跑）。
set -Eeuo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PROJECT=radar-bench
COMPOSE_FILE="$ROOT/compose.bench.yaml"
BENCH_DATABASE=radar_bench
STEP="開始之前"

on_error() {
  echo "量測環境：停在「$STEP」。" >&2
}
trap on_error ERR

# 只用這台 Mac 本機的 Docker：設了 DOCKER_HOST 或 DOCKER_CONTEXT（可能指到遠端或別台）就不做。
if [[ -n "${DOCKER_HOST:-}" || -n "${DOCKER_CONTEXT:-}" ]]; then
  echo "量測環境：有設定 DOCKER_HOST 或 DOCKER_CONTEXT，不做（只用本機的 Docker）。" >&2
  exit 1
fi

bench_compose() {
  docker compose --env-file /dev/null -p "$PROJECT" -f "$COMPOSE_FILE" "$@"
}

# 建 bucket（已經有就不動）：在量測的 api 映像裡用 boto3，帳密與端點來自 compose.bench.yaml 的
# environment（固定的本機測試值）。RustFS 剛起來還沒好時，botocore 的重試會等（有上限）。
CREATE_BUCKET_PY='
import os, sys
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
client = boto3.client(
    "s3",
    endpoint_url=os.environ["RADAR_OBJECT_STORE_ENDPOINT_URL"],
    region_name=os.environ["RADAR_OBJECT_STORE_REGION"],
    aws_access_key_id=os.environ["RADAR_OBJECT_STORE_ACCESS_KEY_ID"],
    aws_secret_access_key=os.environ["RADAR_OBJECT_STORE_SECRET_ACCESS_KEY"],
    config=Config(connect_timeout=2, retries={"max_attempts": 10, "mode": "standard"}),
)
bucket = os.environ["RADAR_OBJECT_STORE_BUCKET"]
try:
    client.create_bucket(Bucket=bucket)
    print("bucket 建好了")
except ClientError as exc:
    if exc.response.get("Error", {}).get("Code") not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
        sys.exit("建 bucket 失敗：" + type(exc).__name__)
    print("bucket 已經有了")
'

up() {
  [[ -f "$COMPOSE_FILE" ]] || { echo "找不到 $COMPOSE_FILE" >&2; exit 1; }

  # 用這個 clone 現在的程式建量測的映像（api、worker、sampler 同一份 Dockerfile）。
  STEP="建映像"
  bench_compose --profile measure build api worker sampler

  STEP="起 db 與 RustFS"
  bench_compose up --detach --wait db rustfs

  # deploy/db-init/10-roles.sql 寫死資料庫 radar，所以量測的 db 容器初始化時有一個空的 radar；
  # 量測用的 radar_bench 在這裡建（已經有就不動），擁有者 radar_owner，再建同一份擴充套件。
  STEP="建量測資料庫 $BENCH_DATABASE"
  bench_compose exec -T db psql --username postgres --dbname postgres --no-psqlrc \
    --set ON_ERROR_STOP=1 <<<"SELECT 'CREATE DATABASE $BENCH_DATABASE OWNER radar_owner'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '$BENCH_DATABASE') \gexec"
  bench_compose exec -T db psql --username postgres --dbname "$BENCH_DATABASE" --no-psqlrc \
    --set ON_ERROR_STOP=1 --file /docker-entrypoint-initdb.d/20-extensions.sql

  # 遷移：在量測的 api 映像裡、對量測資料庫（擁有者角色；量測的 db 用 trust，沒有密碼）。
  STEP="遷移量測資料庫"
  bench_compose run --rm --no-deps \
    -e "RADAR_MIGRATION_DATABASE_URL=postgresql://radar_owner@db:5432/$BENCH_DATABASE" \
    api radar migrate

  STEP="建 bucket"
  bench_compose run --rm --no-deps -T api python -I -c "$CREATE_BUCKET_PY"

  # api、worker 啟動時各自檢查三道保護，沒過就退出；--wait 會因此失敗。
  STEP="起 api 與 worker"
  bench_compose up --detach --wait api worker

  # worker 沒有健康檢查，--wait 只看得到「在跑」：在 api、worker 兩個容器裡各跑一次同一套三道保護。
  STEP="確認 api 與 worker 的三道保護"
  bench_compose exec -T api radar bench check
  bench_compose exec -T worker radar bench check
  echo "量測環境起來了：api 在 http://127.0.0.1:18000（只綁本機）。"
}

down() {
  STEP="停 radar-bench"
  # --profile measure：連量測時用的 sampler 一起停；--remove-orphans：清掉 compose 檔已經沒有的服務
  # 留下的容器。都不帶 -v：volume 留著。
  bench_compose --profile measure down --remove-orphans
  echo "量測環境停了（volume 留著；刪除方式見 docs/bench.md）。"
}

case "${1:-}" in
  up) up ;;
  down) down ;;
  *)
    echo "用法：deploy/bench.sh up|down" >&2
    exit 2
    ;;
esac

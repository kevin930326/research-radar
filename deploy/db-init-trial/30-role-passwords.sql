-- 試用主機的 db 容器第一次初始化時執行（docker-entrypoint-initdb.d），排在 deploy/db-init/ 的
-- 10-roles.sql、20-extensions.sql 後面，以超級使用者 postgres 身分（ADR-0070）。本機與 CI 不掛這個檔。
--
-- 給 radar_owner、radar_app 設密碼。密碼從 db 容器的環境變數讀（主機上權限 600 的 .env.db），
-- 用 psql 的 \getenv 讀進變數：不出現在任何指令列，也不寫進這個檔。
-- 任一個沒設、去掉前後空白後短於 32 個字元、或和另外兩個密碼（含超級使用者的 POSTGRES_PASSWORD）相同，
-- 就讓初始化失敗（容器起不來），不會留下沒密碼的角色。
\set ON_ERROR_STOP on
\set QUIET on

-- 這一個連線不把任何 SQL 寫進伺服器日誌：下面的查詢與 ALTER ROLE 帶著明文密碼，
-- 就算出錯，錯誤日誌也不附上出錯的那一句（只有超級使用者能設這三個值，只影響這個連線）。
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_min_duration_statement = -1;

\getenv owner_password RADAR_OWNER_PASSWORD
\getenv app_password RADAR_APP_PASSWORD
\getenv postgres_password POSTGRES_PASSWORD

-- 沒設的變數先補成空字串，下面的長度檢查才能一起擋掉。
\if :{?owner_password}
\else
\set owner_password ''
\endif
\if :{?app_password}
\else
\set app_password ''
\endif
\if :{?postgres_password}
\else
\set postgres_password ''
\endif

SELECT length(btrim(:'owner_password')) >= 32
   AND length(btrim(:'app_password')) >= 32
   AND length(btrim(:'postgres_password')) >= 32
   AND :'owner_password' <> :'app_password'
   AND :'owner_password' <> :'postgres_password'
   AND :'app_password' <> :'postgres_password' AS passwords_ok \gset
\if :passwords_ok
\else
DO $$ BEGIN RAISE EXCEPTION 'POSTGRES_PASSWORD、RADAR_OWNER_PASSWORD、RADAR_APP_PASSWORD 都要設、至少 32 個字元、而且三個都不一樣（見 deploy/trial.env.example）'; END $$;
\endif

-- 兩個一起成功或一起不設。
BEGIN;
ALTER ROLE radar_owner PASSWORD :'owner_password';
ALTER ROLE radar_app PASSWORD :'app_password';
COMMIT;

\unset owner_password
\unset app_password
\unset postgres_password

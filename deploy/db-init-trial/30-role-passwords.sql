-- 試用主機的 db 容器第一次初始化時執行（docker-entrypoint-initdb.d），排在 05-check-passwords.sh 與
-- deploy/db-init/ 的 10-roles.sql、20-extensions.sql 後面，以超級使用者 postgres 身分（ADR-0070）。
-- 本機與 CI 不掛這個檔。
--
-- 給 radar_owner、radar_app 設密碼。密碼從 db 容器的環境變數讀（主機上權限 600 的 .env.db），
-- 用 psql 的 \getenv 讀進變數：不出現在任何指令列，也不寫進這個檔。
-- 長度與互不相同已經由 05-check-passwords.sh 在 shell 裡檢查過（不把密碼送進 SQL）；這裡只送兩條
-- ALTER ROLE。超級使用者的密碼不會出現在任何 SQL。
\set ON_ERROR_STOP on
\set QUIET on

-- 這一個連線不把任何 SQL 寫進伺服器日誌：ALTER ROLE 帶著明文密碼，就算出錯、或被抽樣記錄，
-- 也不附上那一句（只有超級使用者能設這些值，只影響這個連線）。
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_min_duration_statement = -1;
SET log_min_duration_sample = -1;
SET log_transaction_sample_rate = 0;

\getenv owner_password RADAR_OWNER_PASSWORD
\getenv app_password RADAR_APP_PASSWORD

-- 05-check-passwords.sh 沒掛上時的最後一道：沒設就讓初始化失敗。
\if :{?owner_password}
\else
DO $$ BEGIN RAISE EXCEPTION 'RADAR_OWNER_PASSWORD 沒設（見 deploy/trial.env.example）'; END $$;
\endif
\if :{?app_password}
\else
DO $$ BEGIN RAISE EXCEPTION 'RADAR_APP_PASSWORD 沒設（見 deploy/trial.env.example）'; END $$;
\endif

-- 兩個一起成功或一起不設。
BEGIN;
ALTER ROLE radar_owner PASSWORD :'owner_password';
ALTER ROLE radar_app PASSWORD :'app_password';
COMMIT;

\unset owner_password
\unset app_password

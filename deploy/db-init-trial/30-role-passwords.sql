-- 試用主機的 db 容器第一次初始化時執行（docker-entrypoint-initdb.d），排在 deploy/db-init/ 的
-- 10-roles.sql、20-extensions.sql 後面，以超級使用者 postgres 身分（ADR-0070）。本機與 CI 不掛這個檔。
--
-- 給 radar_owner、radar_app 設密碼。密碼從 db 容器的環境變數讀（主機上權限 600 的 .env.db），
-- 用 psql 的 \getenv 讀進變數：不出現在任何指令列，也不寫進這個檔。
-- 任一個沒設、或短於 32 個字元，就讓初始化失敗（容器起不來），不會留下沒密碼的角色。
\set ON_ERROR_STOP on
\set QUIET on

\getenv owner_password RADAR_OWNER_PASSWORD
\getenv app_password RADAR_APP_PASSWORD

-- 沒設的變數先補成空字串，下面的長度檢查才能一起擋掉。
\if :{?owner_password}
\else
\set owner_password ''
\endif
\if :{?app_password}
\else
\set app_password ''
\endif

SELECT length(:'owner_password') >= 32 AND length(:'app_password') >= 32 AS passwords_ok \gset
\if :passwords_ok
\else
DO $$ BEGIN RAISE EXCEPTION 'RADAR_OWNER_PASSWORD 與 RADAR_APP_PASSWORD 都要設，而且至少 32 個字元（見 deploy/trial.env.example）'; END $$;
\endif

ALTER ROLE radar_owner PASSWORD :'owner_password';
ALTER ROLE radar_app PASSWORD :'app_password';

\unset owner_password
\unset app_password

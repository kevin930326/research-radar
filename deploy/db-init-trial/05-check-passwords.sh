#!/usr/bin/env bash
# 試用主機的 db 容器第一次初始化時最先執行（docker-entrypoint-initdb.d，排在 deploy/db-init/ 的
# 10-roles.sql 前面；ADR-0070）。本機與 CI 不掛這個檔。
#
# 在 shell 裡檢查三個密碼，不把任何密碼送進 SQL：任一個沒設、前後有空白、短於 32 個字元、或兩兩相同，
# 就讓初始化失敗（容器起不來），不會建出密碼不合格的角色。不印任何密碼。
# 映像對沒有執行權限的 .sh 用 source 載入、有執行權限的直接執行；兩種情況都用 exit 讓初始化失敗。

radar_passwords_ok() {
  local name value
  for name in POSTGRES_PASSWORD RADAR_OWNER_PASSWORD RADAR_APP_PASSWORD; do
    value=${!name:-}
    [[ ${#value} -ge 32 ]] || return 1
    # 開頭或結尾是空白就不收（多半是貼上時多帶的）。
    [[ "${value}" != [[:space:]]* && "${value}" != *[[:space:]] ]] || return 1
  done
  [[ "${POSTGRES_PASSWORD}" != "${RADAR_OWNER_PASSWORD}" ]] \
    && [[ "${POSTGRES_PASSWORD}" != "${RADAR_APP_PASSWORD}" ]] \
    && [[ "${RADAR_OWNER_PASSWORD}" != "${RADAR_APP_PASSWORD}" ]]
}

if ! radar_passwords_ok; then
  echo "POSTGRES_PASSWORD、RADAR_OWNER_PASSWORD、RADAR_APP_PASSWORD 都要設、前後不能有空白、至少 32 個字元、而且三個都不一樣（見 deploy/trial.env.example）" >&2
  exit 1
fi
unset -f radar_passwords_ok

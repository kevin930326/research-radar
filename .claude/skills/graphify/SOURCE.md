# 來源與授權

- 來源：PyPI 套件 `graphifyy` 0.9.126（官方 repo <https://github.com/Graphify-Labs/graphify>，branch `v8`）。`SKILL.md` 取自套件裡的 `graphify/skill.md`，`references/` 取自 `graphify/skills/claude/references/`。
- 授權：Apache-2.0（另附 MIT），見同資料夾的 `LICENSE`、`LICENSE-MIT`、`NOTICE`（從套件的 dist-info 複製）。
- 命令列工具裝在 Kevin 的電腦：`uv tool install graphifyy==0.9.126`（放在 `~/.local/bin/graphify`，不進 repo）。

## 只裝 skill，不裝 hook（Kevin 2026-12-04 選「分兩步走」）

- **沒有跑 `graphify install --project`**：它會在 `AGENTS.md` 加一段「一律先查圖」的說明。這裡改成手動複製 skill 檔。
- **沒有跑 `graphify claude install`、`graphify hook install`**：前者會在讀檔、搜尋前掛 hook，引導 Claude 先信圖；後者在 commit 時自動重建。先試用一兩週，有幫助再決定要不要加（只開提醒模式，不開 `--strict`）。
- **改了一處**：`SKILL.md` 開頭的 `description` 原本是「任何關於程式碼的問題都先查圖」，改成「只有 Kevin 明講要用 graphify 時才用，答案要回原始檔確認」。原因：圖會過時，而且過時的關係照樣標成「確定」。升級時記得再改一次。

## 怎麼用

- 重建程式碼的圖（在本機跑，不花額度，約 15 秒）：`GRAPHIFY_BACKEND=none GRAPHIFY_QUERY_LOG_DISABLE=1 graphify update . --force`
- 查圖：`graphify query "問題"`、`graphify path "A" "B"`、`graphify explain "X"`；或在 Claude Code 打 `/graphify`。
- 產出在 `graphify-out/`（已列入 `.gitignore`，不進 repo）。略過的資料夾寫在 repo 根目錄的 `.graphifyignore`。
- `GRAPHIFY_BACKEND=none`：不呼叫任何外部模型。`GRAPHIFY_QUERY_LOG_DISABLE=1`：不在 `~/.cache/graphify-queries.log` 記查詢。
- **文件的語意圖還沒建**：`/graphify` 會派很多子代理讀 `docs/`、`_bmad-output/`，額度花費大，要 Kevin 決定才跑。
- 不要對使用者上傳的 PDF、實驗室資料跑（`.gitignore` 已排除，graphify 會照 `.gitignore` 略過）。不要設 Gemini、Kimi 等外部金鑰讓它把文件送出去。

## 移除

- 刪掉 `.claude/skills/graphify/`、`graphify-out/`、`.graphifyignore`，再跑 `uv tool uninstall graphifyy`。

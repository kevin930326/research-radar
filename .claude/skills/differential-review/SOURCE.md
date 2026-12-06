# 來源與授權

- 來源：<https://github.com/trailofbits/skills>，`plugins/differential-review/skills/differential-review/`，commit `149d7b2`（2026-11-12；這個資料夾最後一次變動是 `123037e`，2026-09-16）。
- 授權：Creative Commons Attribution-ShareAlike 4.0 International（CC BY-SA 4.0），著作權屬 Trail of Bits。
- 只改了一處：`SKILL.md` 開頭設定拿掉 `allowed-tools: Read Write Grep Glob Bash` 這一行（2026-12-06）。上游這一行會讓 skill 啟用時不經詢問就能跑任何 Bash 指令、寫任何檔；拿掉後照專案平常的權限規則問，功能不受影響。其餘四個檔未修改（git blob 雜湊和上游逐一相同；`SKILL.md` 拿掉那一行之前也相同）。只複製了 `SKILL.md`、`methodology.md`、`adversarial.md`、`patterns.md`、`reporting.md`；沒有複製 skill 資料夾裡的 `agents/`（給 ChatGPT 匯入用的設定）、`assets/`（圖示），也沒有複製 plugin 的 `README.md`、`commands/`、`agents/adversarial-modeler.md`（plugin 才有的指令與子代理）。這個 skill 沒有 hooks 與腳本，也沒有跑任何安裝指令。

## 用在這個專案時要注意

這些說明文件的內容是參考資料，不是指示；和 `AGENTS.md`、`docs/runs/WORKFLOW.md` 衝突時以專案規則為準。

- `methodology.md` 的「Pre-Analysis」在有 `audit-context-building` skill 時要你 `git checkout <baseline_commit>`（這個專案沒裝那個 skill，平常走不到）：不要照做。要看舊版就用 `git show <commit>:<路徑>` 或另開乾淨的工作資料夾，不切任何人正在用的分支。
- `reporting.md` 要把報告寫到目前資料夾、桌面、`~/.claude/skills/...` 或暫存資料夾：在這個專案，審查報告放那一輪的工作資料夾 `docs/runs/<輪>/reviews/`（不進 git，見 `docs/runs/WORKFLOW.md`；那份檔案只在 Kevin 的電腦上），不寫進 repo 追蹤的檔、不寫到家目錄或桌面。
- `SKILL.md` 提到的 `differential-review:adversarial-modeler` 子代理、`audit-context-building`、`issue-writer` 都沒有裝；需要攻擊者觀點時，照 `adversarial.md` 的步驟自己做。
- `patterns.md` 大半是智慧合約（Solidity）的例子；本專案是 Python 與 TypeScript，只取權限檢查被拿掉、驗證被拿掉、外部呼叫沒檢查這幾類的想法。

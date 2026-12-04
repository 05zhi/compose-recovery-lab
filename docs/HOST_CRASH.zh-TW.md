# 整個環境強制終止驗收

**範圍聲明：** 這是在獨立 QEMU 客體上，由主機直接結束 QEMU 程序（QMP `quit`，等同瞬間斷電）：客體內的 Linux、Docker daemon 與執行器同時消失。它不等於實體斷電，不涵蓋檔案系統損毀、磁碟控制器或寫入順序問題，也不涵蓋未同步的檔案資料遺失（見下方「測試設計的限制」）。

2026-12-04 結果：6 個主要階段 × 2 個模板 × 2 次重複，共 24 個情境全部通過，沒有任何被中斷的 attempt 被標為 passed，結束時零殘留。

## 環境

- 客體：Debian 13.8（核心 6.12.118）、Docker 26.1.5、Go 1.24.4，2 vCPU／6 GiB，QEMU 9 搭配 WHPX，commit `a676db8`。映像沿用[乾淨環境紀錄](CLEAN_ENVIRONMENT.zh-TW.md)的官方來源。
- 偏離計畫：計畫原訂在 Ubuntu 客體執行。Ubuntu 客體在這段時間兩次發生 PID 1（systemd）segfault 並 kernel panic（開機後約 36 秒與約 1,937 秒；序列埠紀錄保留，原因未確定），為避免與故意中斷混淆而改用 Debian 客體。Ubuntu 的整個環境中斷未測。
- 腳本：`scripts/host_crash.py`。Windows Python 負責協調，客體內同一個檔案負責觀察與回收。用法見檔頭；需要新的 `--output`、`--summary` 與 `scripts/acceptance.py` 產生的 fixture 目錄。

## 流程

每個情境：在客體啟動 `crl run`，輪詢 SQLite 歷史直到目標階段為 `running`，凍結整個執行器程序群組（SIGSTOP）並 `os.sync()`，再由主機結束 QEMU。重新啟動後等待 Docker，確認 systemd 的 `InvocationID` 與中斷前不同，記錄重啟後殘留的 Docker 資源與狀態，執行 `crl recover`，核對舊 attempt 為 inconclusive／cleanup complete 且無殘留，最後在同一 logical run 重試，新 attempt 必須 passed 並清理完整。

## 結果

| 階段 | 重啟後殘留（容器／網路／volume） | 24 個情境 |
|---|---|---|
| preflight、staging、restoring | 0／0／0 | 全部通過 |
| starting、verifying、cleaning | 2／1／2 | 全部通過 |

- 所有 24 個情境：舊 attempt 為 inconclusive、cleanup complete，新 attempt passed，recover 後零殘留；回收後與全部結束後，依本工具標籤查詢容器、網路、volume 皆為零。
- `restoring` 的觀察點是該階段剛被記錄為 running 時，此時 DB 容器尚未建立，所以重啟後沒有資源；它不代表在 pg_restore 進行中中斷。要在更細的子階段中斷需另行擴充。
- 冒煙測試：第一次執行失敗，原因是測試自己的 `interruption.json` 在硬關機後遺失（未同步到磁碟），不是工具缺陷。補上 `os.sync()` 並清掉該次以標籤核對過的殘留資源後，第二次通過；失敗摘要保留。
- 腳本在任一情境失敗時會繼續跑完其餘情境並記錄每個結果；只有 VM 狀態未知（關機或重啟階段失敗）時才停止。

## 測試設計的限制

- 關機前的 `os.sync()` 讓測試證據與暫存資料在斷電後仍存在，所以「未同步髒頁遺失」不在測試內；執行器本身的 SQLite 提交與狀態寫入是否在真正斷電下完整，由 SQLite 的持久性保證，未獨立驗證。
- 單一客體、單一發行版、2 次重複；QEMU 結束程序不模擬磁碟或韌體層級故障。
- WHPX 客體穩定性有疑慮（Ubuntu 客體兩次無關 panic）。24 個結果沒有出現無關崩潰，但仍不能推論長期穩定。

證據（維護者保留，未發布）：客體 `/root/crl-host-crash-20261204`、`/root/crl-host-crash-smoke*`，主機 `~/crl-vm-evidence-20261204/crash`。

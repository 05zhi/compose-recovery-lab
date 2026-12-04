# 穩定性測試（100 次備份＋完整還原）

2026-12-05 結果：在 Debian 13 的 QEMU 客體上連續執行 100 輪（文件應用與庫存應用交替，各 50 輪），每輪先備份、備份成功再用真實 Chromium 完整還原。**99 輪備份與還原都通過；1 輪備份失敗（第 81 輪），該輪還原未啟動。** 沒有任何自動重試，失敗保留並繼續跑完 100 輪。每 10 輪與結束時，依本工具標籤查詢容器、volume、網路皆為零。

## 環境與方法

- 客體：Debian 13.8（核心 6.12.118）、Docker 26.1.5、2 vCPU／6 GiB、QEMU 9 搭配 WHPX，commit `a676db8`，沿用[乾淨環境紀錄](CLEAN_ENVIRONMENT.zh-TW.md)的映像。選 Debian 是因為 Ubuntu 客體在同一時期兩次發生與測試無關的 systemd panic（見該文件）。
- 腳本：`scripts/soak.py`，只能在專用驗證客體內執行（檢查 `/etc/crl-validation-vm`）。使用專屬 HOME 與 work 目錄；起始時若有本工具標籤的資源即拒絕開始。上限 8 小時、客體剩餘空間低於 2 GiB 即停止；本次沒有觸發。
- 通過條件：退出碼 0、verification passed、cleanup complete、無殘留資源；還原另需模板的瀏覽器檢查為 passed 且影片檔存在且非空。
- 先以 2 輪冒煙測試驗證腳本，再執行 100 輪（輸出目錄不同）。

## 結果

| 項目 | 數值 |
|---|---|
| 完成輪數 | 100／100（無因時間或磁碟停止） |
| 備份通過 | 99／100 |
| 還原通過 | 99／99（備份失敗的那輪未執行還原） |
| 失敗 | 第 81 輪 document-app 備份，見下 |
| 各檢查點（0、10…100 輪）殘留資源 | 容器 0、volume 0、網路 0，共 11 次 |
| Docker 映像用量 | 1.405 GB，11 個檢查點皆相同；容器與 volume 為 0 B |
| 客體根檔案系統剩餘 | 約 26,301 MiB → 26,270 MiB（100 輪共減少約 31 MiB，來自工作目錄） |

證據（在主機 `~/crl-vm-evidence-20261204/soak/`，不入庫）：`summary-100.json`、`run-100.log`、`failure-081-diagnostics.json`。

## 失敗：第 81 輪備份

- 現象：`seeding` 步驟約 7.2 秒後出錯，訊息為 `docker exec failed (diagnostic output suppressed)`；verification 為 inconclusive，cleanup complete，無殘留資源。
- 當時 DB 服務已報告 ready；Docker 日誌與核心訊息在該時間點沒有可辨識的錯誤。工具為保護內容刻意不留 exec 的輸出，所以無法從報告得知具體原因。
- 同一次測試中其他 49 輪 document-app 的 `seeding` 中位數約 3.5 秒、最大約 7.3 秒（客體時鐘，見下），失敗的那次耗時落在正常範圍的上緣，因此不能歸因於逾時。
- **與已知事件比對：** [BROWSER_INCIDENT](BROWSER_INCIDENT.zh-TW.md) 記錄的是 Chromium 子程序 SIGSEGV／SIGABRT；本次失敗發生在備份的 seeding（無瀏覽器），不屬於該事件。與 [乾淨環境紀錄](CLEAN_ENVIRONMENT.zh-TW.md)中 Debian 的清理逾時也不同（本次清理正常完成）。**原因未確定。**
- 本測試沒有重現它，也沒有針對性重跑，因此無法判斷是工具、Docker 或客體的偶發問題。

## 限制

- 100 輪的單次結果只能說「這一次 99／100」，不能外推為失敗率；一次失敗的信賴區間很寬。
- 單一客體、單一 Docker 版本（26.1.5）、單一 CPU 架構；非實體機。
- 客體時鐘在這個 WHPX 環境中不可靠（先前同一套件的耗時曾相差約 2 倍），文件中的秒數只作現象描述，不是效能或 RTO。全程約 20 分鐘是客體時鐘讀數，主機實際時間相近（00:55 啟動、約 01:15 完成）。
- 使用合成資料與固定網路條件；沒有並行執行、長時間閒置或重啟情境。

# 與現有工具的技術能力對照

這是**檢查層次**的對照，不是產品優劣評比或使用者研究。`pg_restore`、manifest 雜湊與 restic `check` 本來就不是為「還原後應用是否真的可用」而設計；這份文件只說明同一批故障備份在不同層次的檢查下看起來如何。

2026-12-05 結果：4 份合成文件備份 × 4 種做法 = 16 格，全部有實際執行結果；`scripts/compare_tools.py` 內建的預期斷言與結束時的零殘留檢查都通過。

## 環境與方法

- 客體：Debian 13.8 QEMU 客體、Docker 26.1.5，commit `a676db8` 的程式碼加上本次新增的腳本。與[乾淨環境紀錄](CLEAN_ENVIRONMENT.zh-TW.md)相同。
- PostgreSQL：`postgres@sha256:f3bd19c606e4…`（與 `docs/ENVIRONMENT.zh-TW.md` 固定的 digest 相同）。restic：官方 `restic/restic` 0.18.0，digest `sha256:4cf4a61ef9786f4de53e9de8c8f5c040f33830eb0a10bf3d614410ee2fcb6120`（在客體內拉取後取得）。
- 腳本：`scripts/compare_tools.py`，只能在專用驗證客體內執行。所有對照用容器都帶本次唯一標籤，並在移除前核對標籤；結束時依標籤與本工具標籤查詢容器、volume、網路皆為零。
- 四份備份（皆為合成文件模板 `document-app-v1`）：
  - **完整**：`crl backup` 的原始輸出。
  - **缺附件**：`crl backup --omit-attachment`（工具既有選項，產生合法但少一個附件的 bundle，manifest 與內容一致）。
  - **錯附件**：複製完整備份，把 `uploads.tar` 第一個附件內容換成不同文字，並**重新計算 manifest**，所以 manifest 與內容一致。
  - **空資料庫**：複製完整備份，在全新 PostgreSQL 容器還原後 `DELETE FROM documents`，重新 `pg_dump -Fc`，並重新計算 manifest。
- 重要：後三種都刻意讓 manifest 與檔案內容一致。這模擬「備份當下就已經是錯的」，這正是 manifest 與備份完整性檢查無法偵測的一類。若是備份被事後損毀或竄改，manifest 與 restic 會偵測到；本次沒有測這類情境。

## 結果

| 備份 | `crl run` | manifest 雜湊 | `pg_restore` 到新 PG 17 | restic `check --read-data` |
|---|---|---|---|---|
| 完整 | passed（4 項檢查通過，exit 0） | 通過 | exit 0，10 列 | 無錯誤（exit 0） |
| 缺附件 | **failed**（`database-files`、`login-search-download` 失敗，exit 1） | 通過 | exit 0，10 列 | 無錯誤（exit 0） |
| 錯附件 | **failed**（同上兩項失敗，exit 1） | 通過 | exit 0，10 列 | 無錯誤（exit 0） |
| 空資料庫 | **failed**（`sql-documents`、`database-files`、`login-search-download` 失敗，exit 1） | 通過 | exit 0，**0 列** | 無錯誤（exit 0） |

`crl run` 四次的清理都是 complete。`external-connectivity` 在四次都 passed。

## 每種做法檢查什麼、沒檢查什麼

- **`crl run`**：還原到隔離容器後驗證 SQL 資料、資料庫檔案與附件的對應，並用真實瀏覽器走登入、搜尋、下載。能抓到上面三種故障。沒檢查：備份檔在傳輸或儲存中是否被損毀（它依賴 bundle 自帶的 manifest 通過後才還原）；只涵蓋已實作的模板。
- **manifest 雜湊**：只確認檔案與 manifest 記載的大小、SHA-256 一致。三種故障的檔案都與 manifest 一致，所以全部通過。它回答「檔案有沒有變」，不回答「內容有沒有用」。
- **`pg_restore`**：確認資料庫傾印能被還原且沒有錯誤；本次也數了資料表列數。四份備份都 exit 0；空資料庫只有在額外看列數時才看得出 0 列，而「該有幾列」需要預期值。它不碰附件，也不知道應用層關係。
- **restic `check --read-data`**：確認 restic repo 的結構與所有資料區塊可讀且正確。四份備份都無錯誤，因為備份進 repo 的內容本身是完整的。它檢查的是「restic 存的東西沒壞」，不是「存進去的東西是對的」。

## 限制

- 每種情境只有一次執行，且是合成資料；結果說明檢查層次，不是偵測率。
- manifest 與 restic 在「備份後損毀」情境的表現沒有測，本表不能用來推論它們在那類情境的價值。
- restic 以 bundle 為資料來源是為了對照，不是 restic 的典型工作流程（沒有測 S3 或遠端 repo）。
- `pg_restore` 的列數檢查是本次腳本額外加的；單看 exit code 四份都是 0。

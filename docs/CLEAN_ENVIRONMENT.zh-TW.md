# 乾淨 WSL 環境驗收進度

2026-11-19 核對結果。目前受阻於 WSL 共用網路，完整驗收尚未完成。

## 已執行範圍

以 WSL 2.4.13 的 `--install --web-download --name --location --no-launch` 建立兩個全新發行版。systemd 已預設啟用，使用各發行版套件安裝 Go、Docker、Compose、Python、Git、GCC。Docker 僅經本機 Unix socket 存取。兩者都在映像數為零時開始，從公開 GitHub clone `d5283d3` 並完成 Go 建置。

| 環境 | 實際進度 |
|---|---|
| Ubuntu 24.04.5 amd64 | Go 1.22、Docker 29.1.3／API 1.52、Compose 2.40.3。冷快取映像準備成功，README 完整還原 passed、缺附件 failed，兩者 cleanup complete，history 可讀取。 |
| Debian 13.5 amd64 | Go 與工具安裝、空快取確認、clone、建置通過。Docker 26.1.5／API 1.45、Compose 2.26.1。兩次映像準備都在 PyPI 下載時 ReadTimeout，尚未進入演練。 |

這是在同一台實體機上的兩個新 WSL 發行版與冷映像條件下執行。獨立 VM 與另一位使用者的操作尚待驗證。

Ubuntu 的文件映像為 `sha256:7e8ed864dac6` 前綴，庫存映像為 `sha256:c9901063ee14` 前綴；完整 immutable ID 與建置日誌由維護者保留。PostgreSQL 與 Python 基底使用既有固定 digest。準備映像的實測耗時約 366 秒，完整還原約 53.35 秒，缺附件還原約 37.17 秒。這些數字來自本輪 README 演練。

## 首次結果與續跑

Ubuntu 完整入口共有 13 個套件。首次 M2 通過，M1 執行期間整個工作階段中斷，之後發現兩個退出的演練容器。執行 recover 後封存中斷的 M1 目錄，再使用 `--resume` 接續。

續跑的 M1 完整備份、完整還原、重複還原通過，隨後缺附件備份在 seeding 階段發生 service readiness timeout。報告為 inconclusive、cleanup complete。DB 與 app 均為 running，未記錄 OOM；應用診斷包含遮蔽後的 traceback，無法由這些資料判定例外內容。原始失敗及兩次 Debian 建置失敗均保留，未變更逾時設定。

## 阻礙與需要的決定

實測主 Ubuntu、乾淨 Ubuntu、乾淨 Debian 的 `/proc/1/ns/net` 都是 `net:[4026531840]`，三個 daemon 的預設 bridge 都宣告 `172.17.0.0/16`。這些發行版共用網路 namespace，並行的 Docker 網路與防火牆規則可能互相影響。就緒逾時與套件下載失敗的直接因果尚未取得封包或未遮蔽例外證據。

執行者先前將三個 daemon 視為可獨立並行，造成驗收環境互相干擾的風險。已停止新增測試，讓既有 CLI 完成清理。三個 daemon 按本工具 ownership label 查詢 containers、networks、volumes 均為零。

依計畫「任何操作可能影響主 Ubuntu 中其他專案」的停止條件，後續需要決定採用真正獨立的 VM，或先為新發行版建立隔離網路。24 次整個環境中斷測試必須等隔離方式確認後執行。兩個新發行版及各自的 daemon 保留，尚未移除或變更其網路設定。

100 次交替演練也已停止。兩次完整備份與還原通過，第三次備份完成後停止，所有五份實際操作報告 cleanup complete。此結果不足以完成穩定性驗收。

## 本機證據

原始產物為維護者保留的本機驗收產物（未發布）。Ubuntu 的步驟紀錄、原始與續跑日誌、suite-results、interrupted 目錄、shared-network-blocker，以及主 Ubuntu 的 soak session-interrupted 記錄可供後續追查。新腳本草稿留在忽略的 `tmp/`，尚未完成實際驗收。

## 2026-11-25：獨立 VM 接續

使用者選定獨立 VM 後，已使用既有 VirtualBox 7.0.10 建立兩個專用客體。兩者各有 6 GiB 記憶體、32 GiB 動態磁碟、獨立 Linux 核心與 NAT，SSH 僅經主機 loopback 轉接。SSH 與 cloud-init 已確認就緒，目前正在安裝驗收工具，尚未完成 VM 內的 Docker 驗收。

| 客體 | 映像來源與校驗 |
|---|---|
| Ubuntu 24.04 | 官方 noble cloud VMDK，SHA-256 `9a1e3959c9f4ad9d4752101fd4ff9a43191fb7d72e61fa20e033f9fd235ce794`，與官方 SHA256SUMS 相符。[來源](https://cloud-images.ubuntu.com/noble/current/) |
| Debian 13 | 官方 genericcloud amd64 tar.xz，SHA-512 `156ec11d792d5d051923f6a16eb9a25025a58f3f8e71ed1204f2862f40480cf8ee8e89cf5ea3633cc7e1fb04879473f876cafe8404a387e08546af659ac862c1`，與官方 SHA512SUMS 相符。[來源](https://cloud.debian.org/images/cloud/trixie/latest/) |

目前客體核心分別為 Ubuntu `6.8.0-147-generic` 與 Debian `6.12.117+deb13-cloud-amd64`。原先的 4 vCPU／預設計時設定在此 Windows Hyper-V 相容模式下無法穩定完成開機，改為單 vCPU。Debian 採 Hyper-V paravirtualization；Ubuntu 明確重現 IO-APIC timer kernel panic，改為 KVM paravirtualization、關閉客體 IO-APIC 並啟用 HPET 後完成開機。兩者使用 virtio 網卡，Debian genericcloud 在 Intel 模擬網卡時只有 loopback，改用 virtio 後取得 DHCP 位址。這些是客體硬體配置，演練容器的資源與逾時設定尚未更動。

VM 建立、首次開機與修正過程均保留本機紀錄。主機 Windows 的 Hyper-V 與 WSL 設定沿用既有狀態。

### BuildKit 建置修正與回歸

Debian 的 Docker 26.1.5／BuildKit 成功建立文件映像後，庫存模板的 `FROM sha256:<image ID>` 被解析成 `docker.io/library/sha256:<hash>`，並因遠端查詢失敗而中止。這是已確認的映像準備相容性問題。

`scripts/prepare-images.py` 現在先將文件映像加上以完整 image hash 命名的本機標籤，再傳給庫存 Dockerfile 的 BASE；兩模板的 lock 仍保存 immutable image ID。新增真實整合回歸，建置後確認標籤指向正確 image ID，並以兩個無網路、唯讀容器核對共用來源 SHA-256 與應用模組匯入。Debian BuildKit 與 Ubuntu 傳統 builder 均通過，探針只清理自己建立且標籤一致的容器。原始失敗及回歸結果為維護者保留的本機驗收產物（未發布）。

### 後續 VM 設定與中斷

Ubuntu 首次單核心備份成功，但 doctor 依既有條件要求至少 2 CPUs／2 GiB，預檢未通過。改為雙核心、IO-APIC 與 HPET 啟用後，預檢及 README 完整還原、缺附件流程符合預期。隨後 M2 執行期間出現 timer／RCU stall，客體紀錄包含數萬秒 soft lockup，套件因程序逾時失敗；已保留原始紀錄，未視為完整驗收通過。恢復時改用 Hyper-V paravirtualization 並回收中斷資源，後續結果待驗證。

## 2026-12-04：獨立 QEMU 客體的完整驗收（步驟 2–3 結果）

VirtualBox 客體在這台 Windows 主機上無法穩定運作（timer／RCU stall），之後改用 QEMU 9 搭配 WHPX 加速建立兩個獨立客體：各 2 vCPU、6 GiB、32 GiB qcow2、virtio 網卡、NAT，SSH 只經主機 loopback。核心各自獨立，不與主 Ubuntu 或其他 WSL 發行版共用網路 namespace，先前的共用網路阻礙因此解除。映像沿用上節的官方來源與校驗。這仍是同一台實體機上的客體，不是另一台機器，也不是另一位使用者。QEMU 工具解壓在 `C:\Andy\vms\crl-tools`，沒有修改 Windows 安全或 Hyper-V 設定。

| 客體 | 版本 | 結果 |
|---|---|---|
| Ubuntu 24.04.5（核心 6.8.0-147） | Go 1.22.2、Docker 29.1.3／API 1.52、Compose 2.40.3、Python 3.12.3、glibc 2.39 | 冷映像快取（初始 image 數為零）。在 `0ec43d4` 完整入口 13 個套件首次全部 exit 0。 |
| Debian 13.8（核心 6.12.118） | Go 1.24.4、Docker 26.1.5、Compose 2.26.1、Python 3.13.5、glibc 2.41 | 冷映像快取。在 `0ec43d4` 的成功還原失敗，修正後在 `a676db8` 完整入口 13 個套件通過，含一次續跑（見下）。 |

### Debian 發現的工具缺陷與修正

README 的完整還原在 `restoring` 階段失敗，報告為 inconclusive、cleanup complete。診斷輸出原本被刻意遮蔽；以相同旗標（唯讀 rootfs、`cap_drop ALL`、具名 volume）手動重現，得到 `getent unable to find entry "10001:10001" in passwd database`：Docker 26 的 `docker cp --archive` 會用容器的 passwd 解析 tar 的 uid／gid，查不到就拒絕；Docker 29 不會。備份文件已聲明原始 owner／ACL 不保留，因此還原改為不用 `--archive`，檔案以容器使用者（應用程式使用者 10001）寫入，手動確認內容與擁有者正確。修正 commit：`a676db8`。新增 `tests/integration/archive_copy.py`：以真實容器、與執行器相同的強化旗標，還原 owner 為不存在 uid 的 tar，核對檔案雜湊與應用程式身分，並檢查原始碼不再使用 `--archive`；Debian 與 Ubuntu 均通過。

### Debian 的清理逾時（原因未確定）

在 `a676db8` 的首次完整入口，前 10 個套件通過，`browser_failure` 的 ABRT 案例清理失敗：`cleaning` 階段六次 docker 呼叫全部 context deadline exceeded，postgres 容器沒有被移除。Docker 日誌有 `Container failed to exit within 10s of kill`，同時客體 iowait 偏高。事後手動 `docker kill` 對同一容器（已核對 run ID 標籤）立即生效，所以 daemon 之後恢復正常。這與 VM 磁碟或 daemon 暫時停滯相容，但沒有取得足以確診的證據，不宣稱已修復或唯一原因，也沒有調整逾時。依 run ID 以 `crl recover -attempt` 清除殘留，確認零殘留後以 `--resume` 續跑，失敗目錄與 `suite-failure.json` 保留；該套件與其後兩個套件續跑通過。因此 Debian 的結果是「一次失敗加續跑通過」，不是首次全綠。此事件顯示清理逾時（60 秒）在慢速客體上可能不足，尚需更多觀察。

### Ubuntu 在修正後重跑

工具程式碼因上述修正改變，Ubuntu 在 `a676db8` 重跑 Go build、vet、race、Python 單元、`archive_copy.py` 與完整入口 13 個套件，全部通過，結束時本工具標籤的容器、網路、volume 皆為零。這次不是冷映像（快取已建立）。

### 其他觀察與限制

- Ubuntu 客體在第二次開機時，PID 1 systemd 發生 segfault 並 kernel panic（序列埠紀錄保留），強制關閉該 QEMU 程序後重新開機即恢復，磁碟內的驗收證據完整。WHPX 上的客體穩定性仍有疑慮，這會影響後續長時間測試的可信度。
- 客體時鐘下的套件耗時在兩次 Ubuntu 執行間差異很大（例如 m2 約 14 秒對 29 秒），不可當作效能或 RTO 數字。
- 原始證據（維護者保留，未發布）：客體內 `/root/crl-clean-walkthrough-{ubuntu,debian}`、`/root/crl-acceptance-clean-{ubuntu,debian}`、`/root/crl-acceptance-clean-ubuntu-a676db8`，以及主機 `~/crl-vm-evidence-20261204`。

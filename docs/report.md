# 平行化與 GPU 加速的 Git Packfile 索引建立

> **Note.** This is our earlier internal write-up (in Chinese), kept for reference. Its numbers are from the
> review version. The final results are in the camera-ready paper and the top-level `README.md`; the raw logs
> are in `docs/rebuttal/logs/`.

> NTU-PP-MiniConf 2026 · Final Project 完整報告
>
> 暫定論文題目：*Parallelizing Git Pack Indexing without Weakening Its Guarantees: Speculative Boundary Discovery, GPU Delta Resolution, and GPU Collision-Detecting SHA-1*

## 摘要

`git clone` 下載完資料後，要執行 `git index-pack` 建立索引。對大型 repo，這一步要花好幾分鐘，而且其中最主要的部分只能用單一 CPU 核心循序執行。

本專題實作了 **pidx**，一個和 git 產生**逐 byte 相同**索引檔的平行版本。它有三個主要技術：

1. **推測式平行邊界搜尋**：把原本只能循序執行的第一階段平行化，同時保留 git 的所有檢查。
2. **GPU 逐層 delta 還原**：把第二階段的 delta 還原搬到 GPU 上，並在記憶體不足時分批處理。
3. **GPU 版的碰撞偵測 SHA-1（sha1dc）**：就我們所查是第一個，直接由 git 的原始碼機械式轉換而來。

在 32 核心 CPU 加一張 RTX A6000 上，和 git 2.56.1 相比：

| repo | git 2.56.1 | pidx（GPU） | 加速 |
|---|---:|---:|---:|
| Linux kernel（6.6 GB pack） | 191.1 s | 16.4 s | **11.6×** |
| llvm-project（4.1 GB pack） | 128.2 s | 18.1 s | **7.1×** |

只用 CPU 時也有 5.9–7.7 倍；比目前最快的實作 gitoxide 快 2.9–4.5 倍。

---

## 1. Introduction

### 1.1 從 `git clone` 說起

執行 `git clone https://github.com/torvalds/linux` 時，畫面上會依序出現：

```text
Cloning into 'linux'...
remote: Enumerating objects: 12036660, done.          ← (1) 伺服器整理要送的東西
remote: Counting objects: 100% ..., done.
remote: Compressing objects: 100% ..., done.          ← (2) 伺服器打包（packfile）
Receiving objects: 100% (12036660/12036660), 6.59 GiB  ← (3) 下載 + index-pack 第一階段
Resolving deltas: 100% (9764021/9764021), done.        ← (4) index-pack 第二階段
Updating files: 100% ..., done.                        ← (5) 把檔案寫到工作目錄
```

本專題加速的是 **(3) 和 (4)**，也就是 `git index-pack` 這個程式。下面先說明 git 怎麼存資料，再說明這兩步在做什麼。

### 1.2 Git 怎麼存資料：物件與 SHA-1

git 把所有東西存成**物件（object）**，有四種：

| 物件 | 內容 | 例子 |
|---|---|---|
| blob | 一個檔案某個版本的內容 | `main.c` 的某一版 |
| tree | 一個目錄：裡面有哪些檔名，各自指向哪個 blob 或 tree | 某個 commit 時的 `src/` |
| commit | 指向一個 tree，加上作者、時間、訊息、父 commit | 一次提交 |
| tag | 指向一個 commit 的標籤 | `v6.8` |

每個物件的「名字」是它內容的 **SHA-1 雜湊**（40 個十六進位字元）：

```text
物件名稱 = SHA-1( "blob 1234\0" + 檔案內容 )
            └── 型別 ── 大小 ┘
```

這樣設計的好處是內容一樣，名字就一樣；內容只要被改過一個 byte，名字就完全不同。所以 git 可以靠名字檢查資料有沒有損壞或被竄改。

**SHA-1 的安全問題與 sha1dc**：2017 年 Google 發表了 SHAttered 攻擊，造出兩個內容不同、SHA-1 卻相同的 PDF。為了防範，git 從 2.13 起改用 **sha1dc**（SHA-1 with collision detection）：

- 計算 SHA-1 的同時，檢查輸入是否帶有碰撞攻擊的特徵；
- 一旦發現就拒絕這份資料。

代價是 sha1dc 比一般 SHA-1 慢約 2.6 倍：我們量到 0.32–0.37 GB/s 對 0.84 GB/s。後面會看到，這正是整個問題的主要成本之一，而且**不能為了速度拿掉**，因為它是 git 抵擋惡意資料的防線。

### 1.3 Packfile：把上千萬個物件打包傳輸

Linux kernel 有 1,200 萬個物件。clone 時，伺服器不會一個一個傳，而是把全部物件壓縮打包成一個 **packfile**（`.pack`）一次送過來：

```text
┌──────────┬─────────────────────┬─────────────────────┬─────┬────────────────┐
│ "PACK"   │ 物件 1               │ 物件 2               │ ... │ 整個檔案的      │
│ 版本 2    │ ┌header┬─zlib 壓縮─┐│ ┌header┬─zlib 壓縮─┐│     │ SHA-1 校驗碼    │
│ 物件數 N  │ └──────┴──────────┘│ └──────┴──────────┘│     │ （20 byte）     │
└──────────┴─────────────────────┴─────────────────────┴─────┴────────────────┘
  12 byte          物件一個接一個緊密排列，沒有任何目錄或長度表
```

為了讓檔案更小，pack 用了兩層壓縮：

1. **zlib 壓縮**：每個物件的資料各自用 zlib（deflate）壓縮成一段獨立的壓縮串流。
2. **delta 壓縮**：同一個檔案的相鄰版本通常只差幾行，所以很多物件不存完整內容，只存「和另一個物件（base）差在哪裡」：

```text
base（某檔案的舊版，10,000 byte）
delta 物件 = [ 從 base 複製第 0–4999 byte ]
             [ 插入這 20 個新 byte "fix overflow bug..." ]
             [ 從 base 複製第 5000–9999 byte ]
還原結果 = 10,020 byte 的新版本
```

base 本身也可以是另一個 delta，所以會形成 **delta 鏈**，git 預設最長 50 層：

```text
v1（完整） ← v2（delta）← v3（delta）← ... ← v50（delta）
```

要還原 v50，必須先還原 v1、v2、…、v49。

delta 物件指向 base 的方式有兩種：
- **OFS_DELTA**：寫「base 在我前面多少 byte」。clone 時用這種。
- **REF_DELTA**：寫 base 的 SHA-1 名字。

這種壓縮非常有效：

| repo | 物件數 | 其中 delta | pack 大小 | 全部還原後 |
|---|---:|---:|---:|---:|
| Linux kernel | 1,200 萬 | 81% | 6.6 GB | 166 GB |
| llvm-project | 767 萬 | 81% | 4.1 GB | 173 GB |

### 1.4 `git index-pack` 要做什麼

收到 pack 後，git 必須能夠「給一個 SHA-1 名字，立刻找到那個物件在 pack 的哪裡」。這需要一份**索引檔 `.idx`**：

```text
.idx（version 2）
├── fanout 表：256 格，「名字第一個 byte ≤ i 的物件有幾個」（用來快速縮小搜尋範圍）
├── 所有物件的 SHA-1 名字（排序後）
├── 每個物件的 CRC32（對 pack 裡原始壓縮 byte 計算，repack 時用來驗證）
├── 每個物件在 pack 中的位置（32-bit；超過 2 GB 的另放 64-bit 表）
└── pack 的校驗碼，以及 .idx 本身的校驗碼
```

新版 git 另外還寫 **`.rev`**（reverse index），記錄「依 pack 內位置排序」的物件順序。

麻煩的是：**pack 裡根本沒有存物件的名字**。名字只能把每個物件**完整還原**後再算 SHA-1 才知道，delta 物件也不例外，必須先沿著 delta 鏈還原。`git index-pack` 分兩個階段完成這件事：

**第一階段（clone 時顯示為 "Receiving objects"）**：從頭到尾掃過 pack，對每個物件：

1. 解析 header，用 zlib 解壓到串流結尾（這樣才知道下一個物件從哪裡開始）；
2. 對原始 byte 算 CRC32；
3. 如果是完整物件，用 sha1dc 算出它的名字；
4. 把讀到的每個 byte 餵進整個 pack 的 sha1dc 校驗碼，最後和檔尾比對。

**第二階段（"Resolving deltas"）**：對每條 delta 鏈，從完整的 base 開始，逐一套用 delta 還原出每個物件，再用 sha1dc 算名字。

最後把所有名字排序，寫出 `.idx` 和 `.rev`。

### 1.5 原本的做法與瓶頸

**第一階段只能循序執行。** pack 裡沒有記錄每個物件壓縮後有多長，所以：

> 要知道物件 2 從哪裡開始，必須先把物件 1 完整解壓到串流結尾；要知道物件 3 從哪裡開始，必須先解壓完物件 2……

這是一條貫穿整個檔案的循序依賴。git 只能用一個核心做第一階段，第二階段才用多執行緒。

**實測（git 2.56.1，32 thread，Linux kernel）**：

| 階段 | 時間 | 能否平行 |
|---|---:|---|
| 第一階段 | 132.3 s | 否（單核心） |
| 第二階段 | 35.2 s | 是（32 thread） |
| 排序、寫檔與收尾 | 23.6 s | 部分 |
| **合計** | **191.1 s** | |

開到 32 thread，仍有 69% 的時間花在單核心的第一階段。git 從 1 thread 開到 32 thread，在 llvm-project 上只快 5.1 倍（640 s → 127 s）。

第一階段 133 s 的組成（Linux kernel，元件分別量測後估算）：

| 元件 | 時間 |
|---|---:|
| zlib 解壓與 header 解析 | ~72 s |
| 完整物件的 sha1dc（11.4 GB） | ~36 s |
| 整個 pack 的 sha1dc 校驗碼（6.6 GB） | ~21 s |
| CRC32 | ~6 s |

### 1.6 為什麼重要

`index-pack` 在以下情境都會執行，而且越大的 repo 越慢：

- 大型 repo 的 clone，尤其是 CI 每次重新 clone、從公司內網 mirror 或快取 clone；
- 用 bundle 檔建立 repo（`git clone --bundle-uri`、`git bundle unbundle`）；
- 程式碼託管平台在伺服器端接收 push（`receive-pack` 會呼叫 index-pack）；
- 重建損壞的索引。

**需要誠實說明的一點**：一般透過網路 clone 時，第一階段是邊下載邊做的。網路比第一階段的處理速度（Linux kernel 上約 400 Mbit/s）慢時，第一階段會被下載時間蓋過。所以本專題的效益主要在**pack 已在本機或網路很快**的情境（見 3.11 節的分析）。

### 1.7 相關研究

| 相關研究 | 做了什麼 | 和本專題的關係 |
|---|---|---|
| git | 第二階段多執行緒；第一階段循序 | 主要 baseline |
| SIMD sha1dc patch（Schindelin、Chacon，2026-09，尚未 merge） | 用 SIMD 或硬體指令加速 sha1dc 本身 | 正交，可以疊加；我們也把同一個 Rust crate 接進 pidx |
| gitoxide（Rust 版 git） | 第一階段只找邊界、不算雜湊，雜湊延到平行的第二階段；用 sirocco 加速解壓 | 最接近的前例，但第一階段仍是循序掃描 |
| Rapidgzip、pugz、Hadoop-BAM | 在壓縮檔中「猜起點、往後驗證」來平行解壓或切分 | 我們的邊界搜尋屬於同一類方法，不宣稱這部分是新意 |
| nvCOMP、cuDF、Gompresso 等 | GPU 上的 deflate 解壓 | 我們用 nvCOMP 當元件 |
| GPU SHA-1 | 有破解用的 GPU SHA-1，但沒有找到 GPU 版的碰撞偵測 sha1dc | 本專題的 GPU sha1dc 填補這個空缺 |

### 1.8 Contributions

1. **保留完整 git 語意的平行 index-pack（pidx）**：
   - 用推測式邊界搜尋把循序的第一階段平行化；
   - 一個物件也不少地做 sha1dc、CRC32、整包校驗碼、Adler-32 檢查；
   - 輸出的 `.idx` 和 `.rev` 和 git 逐 byte 相同。
2. **GPU 逐層 delta 還原**：在 GPU 記憶體放不下全部還原結果（Linux kernel 需要 166 GB）時，以整棵 delta 樹為單位分批。
3. **第一個 GPU 版 sha1dc**：由 git 的原始碼機械式轉換，和 CPU 版結果完全一致，並能偵測 SHAttered 碰撞。我們發現它在 GPU 上和一般 SHA-1 幾乎一樣快，碰撞偵測在 GPU 上幾乎沒有額外成本。
4. **完整的效能分析**：
   - 三個真實 repo，與 git、兩組 SIMD sha1dc patch、gitoxide 比較；
   - strong 與 weak scaling、各階段拆解、ablation、敏感度分析；
   - 量化 Amdahl 下限：整包校驗碼是唯一真正循序的部分。

---

## 2. Methodology

### 2.1 整體架構

```text
                         ┌──────────────── 整包 sha1dc 校驗碼（1 個專用 thread，從頭到尾）──────────────┐
                         │                                                                          │
 .pack ──mmap──► 第一階段：平行邊界搜尋 ──► 銜接 ──► 建 delta 樹 ──► 第二階段：delta 還原 ──► 排序 ──► .idx / .rev
                 （T 個 thread，每塊同時做         （CSR 子節點表）    ├─ CPU：task 平行（小 pack）
                  解壓、CRC32、sha1dc）                              └─ GPU：分批 + 逐層 kernel + GPU sha1dc
```

| 階段 | 平行化方式 | 分解單位 | 同步點 |
|---|---|---|---|
| 第一階段 | 資料平行（推測式） | pack 的 byte 區間（chunk） | 所有 chunk 走完後銜接 |
| 整包校驗碼 | 和其他階段重疊（pipeline） | 整個檔案（無法分割） | 寫檔前 join |
| 建 delta 樹 | 資料平行 | 物件 | atomic 計數 |
| 第二階段（CPU） | task 平行 | delta 子樹 | task 之間 taskwait |
| 第二階段（GPU） | 逐層資料平行 | 同一深度的 delta | 每層一個 kernel（層與層之間是 barrier） |
| 排序與寫檔 | 資料平行 | fanout 的 256 個桶 | — |

### 2.2 第一階段：推測式平行邊界搜尋

**問題**：不知道每個物件從哪裡開始，就沒辦法把工作分給多個 thread。

**分解**：把 pack 切成 C 塊（C = 16 × thread 數），以 OpenMP dynamic schedule 分給 thread。

**同步（找起點）**：除了第一塊，每塊都不知道自己的第一個物件在哪。thread 從塊的開頭逐 byte 往後試，找到第一個「從這裡開始，**接下來 3 個物件都能完整解開**」的位置，就當作起點。

錯的位置幾乎一定會失敗，因為 git 的格式本身提供了很強的檢查，我們只是利用這些性質：

- 物件 header 的型別和長度編碼要合法；
- zlib header 要通過 FCHECK 檢查碼，且 FDICT=0；
- 每個 zlib 串流的 window 從空的開始，指向串流開頭之前的 back-reference 會立刻報錯；
- 解壓後的長度要和 header 記錄的完全相同；
- zlib 結尾的 Adler-32 要正確；
- OFS_DELTA 的 base 位置要落在 pack 內、自己之前。

**每塊的工作**：找到起點後，thread 一路往後處理到超過塊尾，對每個物件做完 git 第一階段的**全部**工作：

1. zlib 解壓（串流式，1 MiB 緩衝，大檔不需整個放進記憶體）；
2. 原始 byte 的 CRC32；
3. 完整物件的 sha1dc；
4. 對 delta 物件，從解壓出的前幾個 byte 讀出「還原後大小」，供 GPU 分批使用。

**銜接（正確性保證）**：所有塊走完後，依序檢查「第 k 塊的起點」是否等於「第 k−1 塊走出去的位置」。

- 相符：直接接上。
- 不符：可能是第 k 塊猜錯，或第 k−1 塊走過了頭。從第 k−1 塊的出口**循序補走**，直到遇上第 k 塊走過的某個位置。

因為最後的物件鏈一定是從檔頭一個接一個接出來的，**即使猜錯，結果也必然正確**，只是補走會花一點時間。實測 Linux kernel 512 塊中只有 0–1 塊需要補走，llvm-project 是 2 塊。

**挑戰一：負載不平衡。** 不同區段的物件大小和壓縮率差異很大。
- 解法：切成 16 倍於 thread 數的小塊，並用 dynamic schedule。
- 效果：Linux kernel 上，最慢一塊從 5.5 s 降到 0.5 s（見 3.10 節）。

**挑戰二：單一巨大物件。** 一個 1 GB 的 blob 只能由一個 thread 處理，而且 SHA-1 本身無法平行。

- **解法**：大於 16 MB 的物件改用兩個 thread 組成的 pipeline：
  - 一個 thread 解壓到 8 個 4 MB 的緩衝區；
  - 另一個 thread 同時算 sha1dc，兩者以 mutex 和 condition variable 同步；
  - 超過 64 MB 時，CRC32 分 8 段平行計算，再用 `crc32_combine` 合併。
- **效果**：處理時間降到「這個物件的 sha1dc 本身」的下限。
- **試探的提早接受**：試探時若某物件已解出 4 MB 以上的合法輸出，就直接接受，避免把大物件解兩次。

### 2.3 整包校驗碼：唯一真正循序的部分

整個 pack 的 sha1dc 是對 6.6 GB 做一次 SHA-1，本質上無法平行。我們讓**一個專用 thread** 從程式一開始就獨立計算，和其他所有工作重疊，最後在寫檔前 join 並比對檔尾。

它決定了整個程式的 **Amdahl 下限**：

| sha1dc 實作 | Linux kernel 的整包校驗碼 |
|---|---:|
| git 的 C 版 | 約 19 s |
| Rust `sha1dc` crate（SIMD，`--sha1=dc-rs`） | 約 10.5 s |

### 2.4 建立 delta 樹

第一階段結束後，每個 OFS_DELTA 物件的 base 位置已知。

- 用二分搜尋找到 base 的編號；
- 用 atomic 計數建立 CSR 格式的子節點表；
- 計算每個物件的深度（GPU 分批要用）。

**REF_DELTA**（base 以名字指定）的處理：
- 建一張依 base 名字排序的表；
- 某物件的名字算出來後，再查表找出它的 REF 子節點。

所以 base 本身是 delta 的情況也能處理。

### 2.5 第二階段（CPU）：task 平行的 delta 樹還原

- 每個有子節點的完整物件是一棵樹的根，各開一個 OpenMP task。
- task 內：解壓 base，對每個子節點「解壓 delta → 套用 → 算 sha1dc」。
- 子節點本身還有子節點時，再開新的 task；葉節點就地處理。
- 父節點的緩衝區要等所有子 task 結束（`taskwait`）才釋放，所以同時存在的只有「正在處理的路徑」，記憶體用量小（Linux kernel 峰值 8.4 GB）。

這種做法沒有全域同步點，負載由 OpenMP 的 work stealing 自動平衡，是小 pack 和純 CPU 時的預設路徑。

### 2.6 第二階段（GPU）：分批的逐層 delta 還原

#### 2.6.1 為什麼要逐層、為什麼要分批

GPU 需要大量同時可做的獨立工作。delta 樹中，**同一深度的 delta 彼此獨立**：它們的 base 都在上一層，已經還原好了。所以我們逐層處理：

| 深度 | Linux kernel 的物件數 |
|---|---:|
| 0（完整物件） | 227 萬 |
| 1 | 202 萬 |
| 2 | 199 萬 |
| … | … |
| 50（最深） | 763 |

每一層是一個 kernel，層與層之間的 kernel 邊界就是同步點。

但 Linux kernel 全部還原後有 166 GB，遠大於 GPU 的 48 GB。所以：

- **分解**：以**整棵 delta 樹**為單位分批。不同的樹之間完全沒有依賴，每批各自從第 0 層做到最深。
- **分批方式**：先算出每棵樹需要的記憶體（壓縮資料 + delta 指令 + 全部還原結果），再依 pack 順序貪婪地把樹裝進批次，直到超過預算。預算自動設為「可用 GPU 記憶體 − 8 GB」，約 43 GB，Linux kernel 因此分成 5 批。
- 規劃本身也平行化：依深度分組後逐層計算 root 與需求（atomic 累加），再用 per-thread histogram 依 (批次, 深度) 分桶。

#### 2.6.2 資料搬移（CPU ↔ GPU communication）

每批的流程：

```text
CPU                                   PCIe                    GPU
1. 把這批需要的壓縮資料從 pack 收集到    ──H2D（每批約 1 GB）──►  2. nvCOMP 批次解壓：
   pinned ring（2 × 256 MB，收集與                                  根 → 還原區；delta 指令 → 指令區
   傳輸交替進行）                                                3. 第 1 層 kernel、第 2 層 kernel …（逐層套用 delta）
                                                                4. GPU sha1dc：每個物件一個 thread
6. 寫入物件名稱                        ◄──D2H（每物件 20 byte）── 5. 名稱與碰撞旗標
   大於 2 MB 的物件：傳回 CPU 算 sha1dc ◄──D2H（約 1–10 GB）──
```

設計重點：

- **只傳壓縮資料進 GPU**：Linux kernel 只傳 5.0 GB，llvm-project 只傳 3.3 GB。166 GB 的還原結果**完全不傳回 CPU**，只傳回每個物件 20 byte 的名字。這是 GPU 能勝出的關鍵。
- **nvCOMP 的安全性**：nvCOMP 遇到無效輸入是 undefined behavior。但每個 zlib 串流在第一階段已經被 CPU 的 zlib 完整解過、驗過 Adler-32，GPU 只會拿到**已驗證的合法資料**。
- **CUDA context 的建立**和第一階段重疊（約 0.2 s）。pinned 記憶體在分批規劃時由另一個 thread 配置，不拖慢第一階段。

#### 2.6.3 逐層套用 delta 的 kernel

delta 指令是一串「複製 base 的某段」或「插入這幾個 byte」的操作。指令必須依序解碼（每條指令的長度不固定），但複製本身可以平行。

- **小 delta（還原後 < 8 KB）：一個 warp 處理一個 delta。**
  - lane 0 解碼一條指令，用 `__shfl_sync` 廣播給其他 31 個 lane；
  - 32 個 lane 一起複製；來源與目的 8-byte 對齊時改用 8-byte 搬移。
- **大 delta（≥ 8 KB）：一個 256-thread block 處理一個 delta。**
  - thread 0 解碼，經由 shared memory 和 `__syncthreads` 廣播；
  - 複製時依對齊情況選 16-byte 向量、4-byte，或「對齊寫入 + funnel-shift 讀取」的 4-byte 複製。
- **負載平衡**：每層的 delta 依還原後大小由大到小排序，大的先排程，所以同一層裡「整個 block」和「warp」兩個 kernel 依序啟動。
- **錯誤偵測**：越界、大小不符、無效指令都會設定錯誤旗標，host 端檢查後以錯誤結束。

#### 2.6.4 GPU 版 sha1dc

sha1dc 有約 2,400 行，包含 32 個 disturbance vector 表、unavoidable bit condition 檢查、碰撞時的重新壓縮。手動移植容易出錯，所以我們寫了 `gen_sha1dc_dev.py`，**機械式地**把 git 原始碼裡的 `sha1dc/sha1.c` 和 `ubc_check.c` 轉成 CUDA device code。演算法一行都不改，只做這些調整：

- 所有函式加上 `__device__`；
- disturbance vector 表放進 `__constant__` 記憶體；
- `abort()` 換成 `__trap()`；
- 關閉非對齊存取（GPU 會出錯）；
- 全部放進 `namespace gdc`，避免和 CPU 版衝突。

將來 git 更新 sha1dc，重新產生即可。

**混合策略**：GPU 上每個物件由一個 thread 計算，單一 thread 只有約 27 MB/s，但幾萬個 thread 同時跑，整體可達 65 GB/s。大物件會拖住整批，所以**大於 2 MB 的物件**傳回 CPU，用多核心 sha1dc 計算；其餘全部在 GPU 上完成。Linux kernel 只有 0.8 GB 需要傳回。

GPU 偵測到碰撞時設定旗標，程式以「SHA-1 collision attack detected」結束，行為和 CPU 版相同。

#### 2.6.5 何時用 GPU

小 pack 上，CUDA 初始化、分批規劃等固定成本（約 1–1.5 s）大於收益，所以小於 1 GB 的 pack 自動改用 CPU 路徑（`--gpu-min`）。

另一個選項 `--cpudc` 讓 sha1dc 全部在 CPU 上算。此時 CPU 是瓶頸，程式會改用兩個 device 工作區和兩個 CUDA stream：
- 第 b 批在 GPU 上運算時，CPU 同時把第 b−1 批的結果傳回並計算 sha1dc；
- 兩者以 CUDA event 同步。

### 2.7 輸出：排序與寫檔

- 依名字的第一個 byte 分成 256 桶（也就是 fanout 表），每桶平行排序。排序的是連續的 (名字, 編號) 記錄，比間接比較快。
- `.idx` 的各欄位平行填寫：超過 2 GB 的位置需要依序編號，先以 block 計數，再做 prefix sum。
- `.rev` 也平行填寫。
- 最後算兩個檔案的校驗碼並寫出。

### 2.8 正確性與錯誤處理

- **逐 byte 驗證**：所有測資、所有模式的 `.idx` 和 `.rev` 都和 git 2.56.1 逐 byte 比對（3.4 節）。
- **損壞的 pack**：資料翻轉、Adler-32 錯誤、header 錯誤、檔尾錯誤、截斷，全部以錯誤結束（exit 128），不寫出任何檔案。
- **內部一致性檢查**：
  - 銜接後檢查物件鏈連續；
  - 物件數和 pack header 一致；
  - 所有 delta 都被還原；
  - 名字沒有重複。

  開發期間有一次 GPU 批次排程錯誤，就是被「名字重複」檢查擋下來的，沒有寫出錯誤的索引。
- 完整的正確性測試也找出一個邊界情況：完全沒有 delta 的 pack（weak scaling 的前幾個切片只有 commit 和 tree）在 GPU 路徑上會因為「0 個批次」而當掉。已修正並重新驗證。
- 兩個手工建構的邊界情況 pack（`bench/mkspecial.py`）抓到另外兩個錯誤，都已修正：
  - **銜接補走越過整塊錯誤的走訪**（`stitch.pack`）：舊版會保留其中的假物件，把正常的 pack 誤判為損壞。現在沒遇上的那塊整塊捨棄。
  - **重複物件**（`dup.pack`，git 2.50 起在沒有 `--strict` 時接受）：舊版會把 REF_DELTA 子物件還原兩次。現在只由名字第一次出現的物件展開子物件，`.idx` 中同名條目依 pack 順序排列。
- **不支援的輸入會明確報錯**：thin pack（base 不在 pack 內）會像 git 一樣回報「unresolved deltas」。

### 2.9 挑戰與解法總覽

| 挑戰 | 解法 |
|---|---|
| 第一階段的循序依賴（不知道物件邊界） | 推測式起點 + 3 物件驗證 + 循序補走的銜接 |
| 負載不平衡（物件大小差異大） | 16× 過度切分 + dynamic schedule |
| 單一巨大物件 | 解壓與雜湊兩個 thread 的 pipeline；CRC32 分段合併 |
| 無法平行的整包校驗碼 | 專用 thread，和所有工作重疊；可換更快的 sha1dc 實作 |
| delta 鏈的依賴 | CPU：task 遞迴；GPU：依深度逐層，同層獨立 |
| 還原結果（166 GB）遠大於 GPU 記憶體（48 GB） | 以整棵樹為單位分批，預算自動設定 |
| PCIe 頻寬 | 只傳壓縮資料進去、只傳 20 byte 名字出來；pinned ring 讓收集與傳輸交替 |
| sha1dc 只能在 CPU 上算 | 由上游原始碼機械產生 GPU 版；大物件交給 CPU |
| delta 大小差異大（GPU 分歧） | 大小排序；小的 warp、大的 block |
| nvCOMP 對無效輸入是 undefined behavior | 只餵第一階段已驗證過的串流 |
| 小 pack 上 GPU 固定成本 | 小於 1 GB 自動改用 CPU |

---

## 3. Experiments

### 3.1 實驗環境

| 項目 | 規格 |
|---|---|
| CPU | 2 × Intel Xeon Gold 6226R（每顆 16 核，2.9 GHz，最高 3.9 GHz），共 **32 實體核心 / 64 邏輯核心**；AVX-512，無 SHA-NI；L3 2 × 22 MB |
| 記憶體 | 503 GB |
| GPU | NVIDIA RTX A6000（Ampere，sm_86），48 GB，**PCIe 3.0 x16** |
| 作業系統 | Ubuntu 22.04.3，NVIDIA driver 535.129 |
| 編譯器 | gcc 11.4（`-O3 -march=native -fopenmp`）；nvcc 12.2（`-O3 -arch=sm_86`）；Rust 1.100（`sha1dc` crate 0.1.5，`-C target-cpu=native`） |
| 函式庫 | zlib 1.2.11、OpenSSL 3.0.2、nvCOMP 6.0、git 2.56.1 的 sha1dc 原始碼 |

**量測方式**：
- pack 事先讀進 page cache，量的是計算時間，不含磁碟讀取。
- 主要結果每組跑 3 次取中位數，其他跑 1 次。
- 各階段時間由程式內建的計時器量測（CPU 用 `clock_gettime`，GPU 用 CUDA event）。git 的各階段時間由其進度輸出的時間戳切出。
- 實驗機器是共用機器，背景 load 約 4–6。

**第二個平台（只用 CPU，3.12 節）**：Apple M1（4 個效能核心＋4 個節能核心，16 GB 記憶體），macOS 26.5.2。Apple clang＋Homebrew libomp（`-O3 -mcpu=apple-m1`），zlib、OpenSSL 3。沒有 GPU。pidx 以 C 和 Rust 兩種 sha1dc 建置（Rust 1.100，Homebrew），並和 gitoxide 0.62（`max-pure`）比較。git 2.56.1 在本機以同樣三種設定建置：原版 sha1dc、Chacon 的 SIMD/ARMv8 sha1dc patch、`OPENSSL_SHA1`（無碰撞偵測）。

### 3.2 資料集

| 資料集 | pack 大小 | 物件數 | delta 比例 | 還原後總量 | 最大物件 | 最大 delta 深度 | 用途 |
|---|---:|---:|---:|---:|---:|---:|---|
| **git/git** | 327 MB | 425,012 | 76% | 8.4 GB | 1.1 MB | 50 | 小型 repo |
| **Linux kernel** | 6.59 GB | 12,036,660 | 81% | 166 GB | 24 MB | 50 | 大型 repo（主要測資） |
| **llvm-project** | 4.05 GB | 7,672,362 | 81% | 173 GB | 25.8 MB | 50 | 大型 repo，物件較大 |
| depth 10 / 50 / 250 | 119 / 108 / 106 MB | 425,012 | 77% | 8.4 GB | 1.1 MB | 10 / 50 / 250 | delta 深度敏感度（git/git 以 `--window=250` 重新打包） |
| big blob | 631 MB | 425,017 | 76% | — | **1.0 GB** | 50 | 單一巨大物件（git/git ＋ 1.0 GB、600 MB、300 MB 三個 tar 檔） |
| REF_DELTA | 332 MB | 425,012 | 76% | 8.4 GB | 1.1 MB | 50 | 以名字指定 base 的 pack（`pack-objects` 不帶 `--delta-base-offset`） |
| corrupt × 8 | 327 MB | — | — | — | — | — | 錯誤偵測 |
| weak 1–32 | 206 MB × T | 34 萬–1,204 萬 | 0–81% | 0–161.5 GB | 最大 24 MB | 50 | weak scaling（Linux kernel 的巢狀前綴切片，3.8 節） |

三個真實 repo 都是 2026-11-23 至 25 從 GitHub clone 的 bare repo。

### 3.3 Baselines

| Baseline | 說明 |
|---|---|
| **git 2.56.1** | 自行從原始碼 build（預設 sha1dc）。`git index-pack --threads=32 --rev-index`，在 repo 外執行（不做已存在物件的碰撞比對，所有工具相同） |
| git + Schindelin patch | 以 Rust `sha1dc` crate 取代 C 版 sha1dc（GitGitGadget #2240，尚未 merge） |
| git + Chacon patch | SIMD 的 unavoidable bit condition 檢查與 SHA-NI（本機無 SHA-NI，只有 SIMD 部分生效） |
| **gitoxide** | `gix free pack index create`，2026-11-24 版本，含 sirocco 與 Rust sha1dc，32 thread。注意它會把 pack 複製到輸出目錄，且不寫 `.rev` |
| git，`OPENSSL_SHA1` 版 | 沒有碰撞偵測，**只用於分析** sha1dc 的成本，不是公平的比較對象 |

pidx 的設定：

| 名稱 | 第二階段 | sha1dc 實作 |
|---|---|---|
| pidx（C） | CPU | git 的 C 版 |
| pidx（Rust） | CPU | Rust crate |
| pidx-GPU（C） | GPU | GPU 版 + CPU 部分用 C 版 |
| pidx-GPU（Rust） | GPU | GPU 版 + CPU 部分用 Rust crate |
| pidx（plain） / pidx-GPU（plain） | CPU / GPU | 一般 SHA-1，無碰撞偵測，參考用 |

### 3.4 正確性

| 測試 | 結果 |
|---|---|
| 15 個 pack（3 個真實 repo、3 種 delta 深度、big blob、REF_DELTA、5 個 weak scaling 切片、2 個手工邊界情況 pack）× 8 種設定（CPU tree、CPU level、GPU 強制開啟、C 或 Rust 或 GPU sha1dc、一般 SHA-1），每次執行前刪除輸出 | **120 / 120 組的 `.idx` 和 `.rev` 和 git 逐 byte 相同** |
| 8 種損壞的 pack × 8 種設定 | **64 / 64 組以 exit 128 結束，沒有留下輸出檔** |
| GPU sha1dc 單元測試：2 萬個隨機 buffer（0–70 KB）、長度 0–299 的所有情況 | 和 git 的 C 版 sha1dc 雜湊值與碰撞旗標完全一致 |
| GPU sha1dc 對 git 的碰撞測試檔 `t/t0013/shattered-1.pdf` | **正確偵測出碰撞** |

### 3.5 端到端加速（32 thread，3 次取中位數）

| 工具 | Linux kernel | 加速 | llvm-project | 加速 | git/git | 加速 |
|---|---:|---:|---:|---:|---:|---:|
| git 2.56.1 | 191.1 s | 1.0× | 128.2 s | 1.0× | 7.49 s | 1.0× |
| git + Chacon patch | 177.1 s | 1.08× | 117.2 s | 1.09× | 6.90 s | 1.09× |
| git + Schindelin patch | 168.2 s | 1.14× | 111.8 s | 1.15× | 6.51 s | 1.15× |
| gitoxide | 74.2 s | 2.6× | 52.6 s | 2.4× | 3.70 s | 2.0× |
| pidx（C） | 30.5 s | 6.3× | 29.2 s | 4.4× | 1.55 s | 4.8× |
| pidx（Rust） | 24.9 s | 7.7× | 21.7 s | 5.9× | 1.07 s | 7.0× |
| pidx-GPU（C） | 21.1 s | 9.0× | 18.9 s | 6.8× | 自動用 CPU | — |
| **pidx-GPU（Rust）** | **16.4 s** | **11.6×** | **18.1 s** | **7.1×** | **1.06 s**（自動用 CPU） | **7.1×** |
| *pidx-GPU（plain），參考* | *15.8 s* | *12.1×* | *15.3 s* | *8.4×* | — | — |

- 在相同 sha1dc 語意下，**pidx-GPU（Rust）比 gitoxide 快 4.5 倍（Linux kernel）、2.9 倍（llvm-project）**。
- 和使用同一個 Rust sha1dc 的 git + Schindelin patch 相比，pidx（Rust，純 CPU）快 6.8 倍（Linux kernel）、5.2 倍（llvm-project）。這說明平行化的效果和加速 sha1dc 本身是兩回事，可以疊加。
- GPU 對最佳 CPU 版（同樣的 Rust sha1dc）的加速：Linux kernel 1.52 倍（24.9 → 16.4 s），llvm-project 1.20 倍（21.7 → 18.1 s）。
- 三次量測的差異都在 4% 以內（例如 pidx-GPU（Rust），Linux kernel：16.38、16.44、16.86 s）。

### 3.6 Profiling：時間花在哪裡

**git 2.56.1 本身**：

| repo | thread | 第一階段（循序） | 第二階段 | 其他 | 總時間 |
|---|---:|---:|---:|---:|---:|
| git/git | 1 | 5.44 s | 27.23 s | 0.7 s | 33.4 s |
| git/git | 32 | 5.39 s | 1.36 s | 0.7 s | 7.5 s |
| llvm-project | 1 | 81.9 s | 544.3 s | 14.2 s | 640.4 s |
| llvm-project | 32 | 81.6 s | 30.9 s | 15.7 s | 128.2 s |
| Linux kernel | 32 | 132.3 s | 35.2 s | 23.6 s | 191.1 s |

**sha1dc 的成本**（git 原版和 `OPENSSL_SHA1` 版相減）：

| 範圍 | 原版 | 無碰撞偵測版 | sha1dc 的成本 |
|---|---:|---:|---:|
| git/git，1 thread，整體 | 33.4 s | 17.1 s | 16.3 s（49%） |
| Linux kernel，32 thread，第一階段 | 132.3 s | 99.1 s | 33 s |

**pidx-GPU（Rust），Linux kernel，總時間 16.44 s**（三次中的中位數那一次）：

| 階段 | 時間 | 說明 |
|---|---:|---|
| mmap | 0.36 s | |
| 第一階段 | 3.76 s | 512 塊，最慢一塊 0.52 s；各塊時間合計 117.8 s（平行度約 31） |
| 銜接 | 0.51 s | 1 次補走 |
| 建 delta 樹 | 0.58 s | |
| 第二階段（GPU） | 9.77 s | 拆解見下表 |
| 排序 | 0.51 s | |
| 寫檔 | 0.94 s | |
| 整包 sha1dc（同時進行） | 10.50 s | 被其他工作完全蓋過 |

第二階段（GPU）的拆解：

| 項目 | 時間 | 說明 |
|---|---:|---|
| 分批規劃 | 0.84 s | 5 批 |
| 收集與上傳 | 0.74 + 0.66 s | 共傳 5.0 GB |
| GPU 解壓（nvCOMP） | 1.15 s | |
| GPU 套用 delta | 1.79 s | 輸出 161.5 GB，約 90 GB/s |
| GPU sha1dc | 3.04 s | 約 154 GB，約 50 GB/s |
| 大物件的傳回與 CPU sha1dc | 0.26 s | 0.8 GB |
| 其他（同步與收尾） | 1.31 s | |

**pidx-GPU（Rust），llvm-project，18.1 s**：

| 項目 | 時間 |
|---|---:|
| 第一階段 | 2.48 s |
| 第二階段 | 13.6 s |
| 　GPU 解壓 | 1.79 s |
| 　GPU 套用 delta | 3.77 s |
| 　GPU sha1dc | 3.27 s |
| 　大物件（10.3 GB）的傳回與 CPU sha1dc | 2.0 s |

llvm-project 的物件較大（還原後平均 28 KB，Linux kernel 是 16 KB），大於 2 MB 的物件多，因此 GPU 的相對優勢較小。

### 3.7 Strong scaling（固定問題大小，增加 thread）

**llvm-project，sha1dc：**

| thread | git | git 加速 | pidx（Rust） | pidx 加速 | pidx 效率 |
|---:|---:|---:|---:|---:|---:|
| 1 | 640.4 s | 1.0× | 406.4 s | 1.0× | 100% |
| 8 | 168.0 s | 3.8× | 59.5 s | 6.8× | 85% |
| 16 | — | — | 32.3 s | 12.6× | 79% |
| 32 | 126.6 s | 5.1× | 22.1 s | **18.4×** | 57% |

**git/git，pidx（C）：**

| thread | 1 | 2 | 4 | 8 | 16 | 32 | 64（SMT） |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 時間 | 29.8 s | 15.1 s | 7.71 s | 3.98 s | 2.13 s | 1.55 s | 1.58 s |
| 加速 | 1.0× | 2.0× | 3.9× | 7.5× | 14.0× | **19.2×** | 18.9× |

**Linux kernel，pidx（C），各階段：**

| thread | 第一階段 | 第二階段 | 總時間 | 加速 |
|---:|---:|---:|---:|---:|
| 1 | 105.6 s | 482.6 s | 597.3 s | 1.0× |
| 2 | 53.3 s | 244.8 s | 304.3 s | 1.96× |
| 4 | 27.0 s | 124.6 s | 155.7 s | 3.84× |
| 8 | 13.6 s | 64.2 s | 81.4 s | 7.34× |
| 16 | 6.8 s | 33.5 s | 44.0 s | 13.6× |
| 32 | 4.2 s | 24.6 s | 31.9 s | **18.7×** |

觀察：

- **第一階段近乎線性**：1 → 32 thread 快 25 倍。試探的額外成本很小：每次試探通常在檢查 header 時就失敗，Linux kernel 上 512 塊共試了 690 萬個位置。
- **第二階段在 16 → 32 thread 時效率下降**（33.5 → 24.6 s，只快 1.4 倍）。原因：sha1dc 是運算密集的工作，32 thread 時和整包校驗碼的 thread 共用核心；兩顆 CPU 之間的記憶體頻寬也開始飽和。
- **SMT（64 thread）沒有幫助**：git/git 1.55 → 1.58 s。超執行緒共用同一個核心的運算單元，對 sha1dc 無益。
- git 的 scaling 被第一階段卡住：llvm-project 上第一階段固定 81 s，開再多 thread 也最多快 5.1 倍。Linux kernel 上 git 從 8 到 64 thread 只從 231.8 s 降到 193.3 s，第一階段固定在 133 s。

### 3.8 Weak scaling（每個 thread 固定約 206 MB 的 pack）

**資料**：用 `git pack-objects --max-pack-size` 把 Linux kernel 依 git 的寫入順序切出「前 206 × T MB」的 pack。我們保留含有最新 commit 的那一段，所以這些 pack 是同一個物件流的巢狀前綴；T = 32 直接用完整的 6.6 GB pack。這 5 個切片的 `.idx` 和 `.rev` 也都和 git 逐 byte 相同。

| T | pack 大小 | 物件數 | 其中 delta | 還原的資料量 |
|---:|---:|---:|---:|---:|
| 1 | 216 MB | 337,194 | 0 | — |
| 2 | 432 MB | 724,920 | 0 | — |
| 4 | 864 MB | 1,436,488 | 0 | — |
| 8 | 1.73 GB | 2,427,986 | 578,842 | 12.8 GB |
| 16 | 3.46 GB | 4,123,124 | 2,135,075 | 62.1 GB |
| 32 | 6.59 GB | 12,036,660 | 9,764,021 | 161.5 GB |

git 的 pack 順序是先放 commit 和 tree（都是完整物件），後面才是帶 delta 的 blob。所以**第一階段的工作量和 pack 大小成正比**（每個 byte 都要解壓、算 CRC32 與 sha1dc），**第二階段的工作量卻不是**：前 864 MB 完全沒有 delta，之後的切片裡 delta 和還原量增加得比 pack 大小快得多。因此兩個階段分開評估。

**第一階段（工作量 ∝ pack 大小）：**

| T | 1 | 2 | 4 | 8 | 16 | 32 |
|---:|---:|---:|---:|---:|---:|---:|
| pidx（Rust）第一階段 | 3.77 s | 3.84 s | 3.03 s | 3.67 s | 3.72 s | 3.91 s |
| pidx（C）第一階段 | 4.00 s | 4.14 s | 3.27 s | 3.97 s | 3.96 s | 4.06 s |

每個 thread 的工作量固定時，第一階段的時間從 1 到 32 thread 幾乎不變（3.0–4.1 s），**weak scaling 效率約 100%**。T = 4 較快，是因為該切片的物件內容較好壓縮（膨脹比 1.56，其他約 1.8–2.7）。這說明推測式邊界搜尋的額外成本（試探與銜接）不會隨 thread 數增加。

**第二階段（以還原的資料量正規化）：** 用「每個 thread 每秒還原並算完 sha1dc 的資料量」衡量。

| T | 還原量 | pidx（Rust）第二階段 | 每 thread 吞吐量 | pidx（C）第二階段 | 每 thread 吞吐量 |
|---:|---:|---:|---:|---:|---:|
| 8 | 12.8 GB | 3.60 s | 0.44 GB/s | 5.02 s | 0.32 GB/s |
| 16 | 62.1 GB | 9.15 s | 0.42 GB/s | 12.76 s | 0.30 GB/s |
| 32 | 161.5 GB | 18.43 s | 0.27 GB/s | 23.83 s | 0.21 GB/s |

8 → 16 thread 時每 thread 的吞吐量幾乎不變（效率約 95%）；到 32 thread 降到約 62–66%。這和 strong scaling 在 16 → 32 thread 的效率下降一致：

- 32 thread 時佔滿所有實體核心，還要和整包校驗碼的 thread 共用；
- 全核心運作時的 turbo 頻率較低；
- 兩顆 CPU 之間的記憶體頻寬開始飽和。

**端到端總時間**（第一階段＋第二階段＋其他，供參考）：

| T | 1 | 2 | 4 | 8 | 16 | 32 |
|---:|---:|---:|---:|---:|---:|---:|
| pidx（Rust） | 3.91 s | 4.11 s | 3.48 s | 7.99 s | 13.87 s | 25.34 s |
| pidx（C） | 4.15 s | 4.38 s | 3.72 s | 9.69 s | 17.71 s | 31.07 s |

總時間在 T ≥ 8 後上升，原因是第二階段的工作量增加得比 T 快（還原量 12.8 → 161.5 GB，是 12.6 倍，而 T 只多 4 倍），並不代表 scaling 變差。

### 3.9 GPU 分析

**GPU sha1dc 的吞吐量（A6000）：**

| buffer 大小 | GPU 吞吐量 |
|---:|---:|
| 1 KB | 65.0 GB/s |
| 16 KB | 68.0 GB/s |
| 128 KB | 64.7 GB/s |
| 1 MB | 37.8 GB/s（每個 thread 工作量大，平行度降低） |
| 單一 thread | 約 27 MB/s |
| CPU 單核（C 版） | 0.37 GB/s，32 核約 10–12 GB/s |

**sha1dc 放在哪裡算（Linux kernel，pidx-GPU，C 版 sha1dc）：**

| 設定 | 第二階段 | 總時間 |
|---|---:|---:|
| sha1dc 全在 CPU（`--cpudc`，155 GB 傳回 CPU） | 24.8 s | 31.9 s |
| **sha1dc 在 GPU（混合，0.8 GB 傳回）** | **10.0 s** | **20.5 s** |
| 一般 SHA-1 在 GPU（無碰撞偵測） | 9.6 s | 15.8 s |

GPU 上，sha1dc kernel 和一般 SHA-1 kernel 的時間相同（都是 3.07 s）。對 GPU 來說，碰撞偵測多出的運算被記憶體存取和分歧所蓋過，**幾乎是免費的**。在 CPU 上則是約 1.4–2 倍的差距。

### 3.10 Ablation

**(a) 第一階段的切塊數**（Linux kernel，pidx（C），32 thread）：

| 每 thread 切幾塊 | 第一階段 | 最慢一塊 |
|---:|---:|---:|
| 1 | 5.98 s | 5.98 s |
| 4 | 4.29 s | 2.01 s |
| **16（採用）** | **4.10 s** | **0.54 s** |
| 64 | 4.11 s | 0.37 s |

**(b) 大物件 pipeline**（big blob pack，32 thread）：

| 設定 | 第一階段 | 總時間 |
|---|---:|---:|
| 沒有 pipeline | 5.7 s | 6.9 s |
| pipeline（解壓與 sha1dc 重疊） | 2.9 s | 4.0 s |
| pipeline + Rust sha1dc | 2.0 s | 2.9 s |

**(c) 大 delta 改用整個 block 套用**（GPU 套用 delta 的時間）：

| block 門檻 | 只用 warp | 256 KB | 64 KB | 16 KB | **8 KB（採用）** | 4 KB |
|---|---:|---:|---:|---:|---:|---:|
| llvm-project | 7.06 s | 4.48 s | 3.96 s | 3.80 s | **3.78 s** | 3.75 s |
| Linux kernel | 2.64 s | 2.34 s | 2.00 s | 1.82 s | **1.79 s** | 1.78 s |

**(d) 交給 CPU 的大物件門檻**（GPU sha1dc 混合）：

| 門檻 | Linux kernel | llvm-project |
|---:|---:|---:|
| **2 MB（採用）** | **17.1 s** | **17.9 s** |
| 8 MB | 18.6 s | 18.2 s |
| 32 MB（全在 GPU） | 19.8 s | 19.5 s |

GPU 上單一 thread 算大物件太慢，會拖住整批。

**(e) GPU 記憶體預算與批次數**（Linux kernel，一般 SHA-1）：

| 預算 | 批次數 | 總時間 |
|---:|---:|---:|
| 12 GB | 15 | 17.6 s |
| 24 GB | 8 | 16.5 s |
| 36 GB | 5 | 16.0 s |

批次越多，每層的平行度越低、kernel 啟動越多。用兩個工作區重疊（兩倍批次數）時，在 GPU 是瓶頸的情況下反而變慢：18.2 s 對 20.0 s。

**(f) CPU 第二階段：task 平行 vs. 逐層**（Linux kernel）：

| 做法 | sha1dc | 一般 SHA-1 | 峰值記憶體 |
|---|---:|---:|---:|
| **task 平行（採用）** | **30.4 s** | **21.1 s** | **8.4 GB** |
| 逐層 | 36.4 s | 26.6 s | 32.8 GB |

在 CPU 上，逐層做法本身就比較慢、記憶體多 4 倍。GPU 採用逐層是為了取得大量平行度，代價由這個實驗量化。

**(g) sha1dc 實作**：

| 項目 | C 版 | Rust crate |
|---|---:|---:|
| git/git 整包校驗碼（單一串流） | 0.90 s | 0.53 s（1.7×） |
| Linux kernel，pidx 總時間 | 30.5 s | 24.9 s |

### 3.11 敏感度分析

**delta 深度**（git/git 重新打包，32 thread）：

| 最大深度 | git | pidx（Rust，CPU） | pidx-GPU（Rust，強制用 GPU） |
|---:|---:|---:|---:|
| 10 | 4.26 s | 0.81 s | 1.15 s |
| 50 | 4.15 s | 0.87 s | 1.29 s |
| 250 | 4.35 s | 0.97 s | 1.49 s |

- CPU 的 task 平行幾乎不受深度影響。
- GPU 的逐層做法隨深度變慢：層數增加、每層變窄，更多 kernel 啟動、更低的平行度。

**單一巨大物件**（big blob pack）：

| | git | pidx（C） | pidx（Rust） |
|---|---:|---:|---:|
| 總時間 | 19.1 s | 4.05 s | 2.97 s（6.4×） |

此時第一階段被 1 GB 物件的 sha1dc（約 2–3 s）決定，這是單一物件的理論下限。

**網路情境（分析）**：clone 時，git 的第一階段可以和下載重疊；pidx 必須等 pack 下載完才能開始。設下載時間為 D（Linux kernel）：

| 工具 | 總時間 |
|---|---|
| git | max(D, 132 s) ＋ 約 59 s |
| pidx-GPU | D ＋ 16 s |

| 情境 | 結果 |
|---|---|
| pack 已在本機（D = 0） | 11.6 倍 |
| D ≈ 132 s（約 400 Mbit/s） | 148 s 對 191 s，差距最大 |
| 網路很慢（D ≫ 132 s） | pidx 仍快約 43 s，但相對加速趨近 1 |


### 3.12 第二個平台：Apple M1（只用 CPU，8 thread，3 次取中位數）

2026-11-30 在筆電閒置時重測，加入 pidx-Rust 和 gitoxide（第一次測時本機還沒有 Rust 工具鏈）。

| 工具 | Linux kernel | 加速 | llvm-project | 加速 | git/git | 加速 |
|---|---:|---:|---:|---:|---:|---:|
| git 2.56.1 | 173.9 s | 1.0× | 141.2 s | 1.0× | 7.78 s | 1.0× |
| git + Chacon patch（ARMv8 SHA-1 指令） | 102.7 s | 1.69× | 76.5 s | 1.85× | 4.50 s | 1.73× |
| *git，`OPENSSL_SHA1`（無碰撞偵測），參考* | *88.5 s* | *1.96×* | *61.4 s* | *2.30×* | *3.79 s* | *2.05×* |
| gitoxide 0.62（`max-pure`，Rust sha1dc） | 75.0 s | 2.32× | 55.0 s | 2.57× | 3.13 s | 2.49× |
| pidx（C sha1dc） | 101.3 s | 1.72× | 98.3 s | 1.44× | 4.74 s | 1.64× |
| **pidx（Rust sha1dc）** | **40.2 s** | **4.33×** | **36.5 s** | **3.87×** | **1.89 s** | **4.12×** |
| *pidx（plain），參考* | *30.4 s* | *5.73×* | *26.1 s* | *5.40×* | *1.42 s* | *5.49×* |

三個 repo 的 `.idx` 和 `.rev` 都和 git 逐 byte 相同（C sha1dc、一般 SHA-1、Rust sha1dc 各一組）。

**pidx 各階段（Linux kernel，8 thread）**：

| | 第一階段 | 第二階段 | 整包校驗碼（獨立 thread） | 總時間 |
|---|---:|---:|---:|---:|
| git | 73.4 s | 91.1 s | — | 173.9 s |
| pidx（C） | 12.8 s | 82.3 s | 26.3 s | 101.3 s |
| pidx（Rust） | 8.7 s | 29.0 s | 7.8 s | 40.2 s |
| pidx（plain） | 7.7 s | 20.1 s | 5.2 s | 30.4 s |

**strong scaling**（相對同一程式的 1 thread）：

| thread | 1 | 2 | 4 | 8 |
|---:|---:|---:|---:|---:|
| pidx（C），git/git | 21.0 s | 10.3 s（2.04×） | 6.16 s（3.41×） | 4.72 s（4.45×） |
| pidx（Rust），llvm-project | 149.2 s | 77.5 s（1.93×） | 48.9 s（3.05×） | 35.4 s（4.22×） |
| git，llvm-project | 424.8 s | — | 166.4 s（2.55×） | 140.3 s（3.03×） |

觀察：

- **第一階段的平行化在 M1 上同樣有效**：Linux kernel 上從 73.4 s 降到 12.8 s（C）或 8.7 s（Rust）。
- **C 版 pidx 的瓶頸是 sha1dc 本身**。git 的 C 版 sha1dc 在 M1 上沒有 SIMD 加速，pidx（C）第二階段要 82 s；換成 Rust 版 sha1dc 只要 29 s，接近不做碰撞偵測的 20 s。
- **換 Rust sha1dc 後 pidx 就領先所有工具**：Linux kernel 上比 git 快 4.3 倍、比 gitoxide 快 1.9 倍、比用 ARMv8 SHA-1 指令的 Chacon patch 快 2.6 倍。只用 C sha1dc 時，pidx 在 llvm-project 上比 Chacon patch 慢（98.3 s 對 76.5 s），也比 gitoxide 慢。
- 1 → 4 thread 時接近線性，4 → 8 thread 只再快 1.3–1.4 倍：後 4 個是節能核心。Linux kernel（6.6 GB pack）在 16 GB 記憶體上會用到 swap，該組數據可能略為偏慢。
- 重測時 macOS 的 load average 仍在 3–18 之間（大多來自 WindowServer、防毒軟體和 Claude app 本身），各組三次的最大最小差距在中位數的 6% 以內。
- 這和 A6000 伺服器（無 SHA-NI、AVX-512、32 核心）的結論一致：平行化加上快的 sha1dc 實作缺一不可。只換其中一個時，在 M1 上 sha1dc 的實作是主要瓶頸（見 4.3 節第 3 點）。

---

## 4. Conclusion

### 4.1 Findings

1. **index-pack 的「循序」第一階段可以完全平行化，而且不必犧牲任何檢查。**
   - 推測式邊界搜尋加上銜接時的循序補走，保證結果一定正確。
   - git 的格式本身讓錯誤的起點幾乎一定立刻失敗，實際上幾乎不需要補走。
   - 第一階段從 81–133 s 降到 2.5–3.8 s。
   - strong scaling：1 → 32 thread 快 25 倍。weak scaling：每 thread 固定 206 MB 時，1 到 32 thread 的時間幾乎不變，效率約 100%。
2. **在完整的 sha1dc 語意下，pidx 比 git 快 7.1–11.6 倍，比 gitoxide 快 2.9–4.5 倍。** 純 CPU 版也有 5.9–7.7 倍。
3. **sha1dc 是最主要的成本，GPU 改變了這個結論。**
   - 在 CPU 上，sha1dc 讓 git 慢約一倍。
   - 移植到 GPU 後，sha1dc 和一般 SHA-1 幾乎同價。
   - 這代表「為了速度關掉碰撞偵測」在 GPU 上不再是需要的取捨。
4. **平行化和加速 sha1dc 是正交的。**
   - SIMD sha1dc patch 只讓 git 快 1.08–1.15 倍，因為 git 被循序的第一階段卡住。
   - 同一個 Rust sha1dc 放進 pidx 後，總時間再降 18–31%。
5. **GPU 的優勢有清楚的適用範圍。**
   - 大 pack（1 GB 以上）時勝過最佳 CPU 版 1.20–1.52 倍。
   - 小 pack、很深的 delta 鏈、物件很大時，優勢縮小或消失。
6. **第二階段在 32 thread 時效率約 60–65%**：strong 和 weak scaling 都顯示，16 → 32 thread 時每 thread 吞吐量下降。原因是運算密集的 sha1dc 佔滿所有實體核心、全核心 turbo 頻率較低，以及跨 socket 的記憶體頻寬。
7. **剩下的 Amdahl 下限是整包校驗碼**：和其他工作同時執行時，C 版約 26 s，Rust 版約 10.5–14 s（Linux kernel）。目前已和其他工作完全重疊；要再大幅加速，必須讓它更快。
8. **在沒有 GPU、但有硬體 SHA-1 的平台上，瓶頸是 sha1dc 的實作。** Apple M1 上 pidx（C）只比 git 快 1.4–1.7 倍，而用 ARMv8 指令的 sha1dc patch 讓 git 自己就快 1.7–1.9 倍。平行化的收益仍在（第一階段 5.7 倍），但總時間受 C 版 sha1dc 限制；換成 Rust 版 sha1dc 後，pidx 比 git 快 3.9–4.3 倍，也比 gitoxide 快 1.5–1.9 倍。

### 4.2 Limitations

- **GPU 結果只來自一台機器**（共用機器），只有一種 x86 CPU（無 SHA-NI）和一張 GPU（A6000，PCIe 3.0）。第二個平台（Apple M1）只測了 CPU 路徑。M1 的結果（3.12 節）已顯示：有硬體 SHA-1 時，sha1dc 的實作會成為主要瓶頸，CPU 和 GPU 的相對優劣可能改變。
- **不支援的情境**：
  - thin pack（`git fetch` 產生的、base 在本機 repo 裡的 pack，需要 `--fix-thin`）；
  - `--stdin` 邊下載邊處理；
  - 在既有 repo 內執行時對已存在物件的碰撞比對。
- **網路 clone 時效益有限**：pidx 需要完整的 pack 才能開始。網路慢時，相對加速趨近 1。
- **GPU 的固定成本**：CUDA 初始化、規劃、配置約 1–1.5 s，小 pack 自動改用 CPU。
- **GPU sha1dc 的驗證範圍**：碰撞偵測只用 SHAttered 檔案在單元測試中驗證過。git 物件的 header 會讓碰撞區塊錯位，無法輕易造出「pack 內含碰撞」的測資。
- **gitoxide 比較的公平性**：它會額外複製 pack、且不寫 `.rev`，時間略有高估。

### 4.3 Future Work

1. **thin pack 與 `--stdin`**：
   - thin pack 透過 git 的物件資料庫補足 base；
   - `--stdin` 可以邊下載邊做第一階段的推測式搜尋，只在已收到的範圍內找起點。
2. **GPU 上的第一階段**：用 GPU 平行驗證大量候選起點，再以 pointer jumping 串出物件鏈。這需要能安全失敗的 GPU inflate。
3. **硬體 SHA-1 版的 sha1dc**：在有 SHA-NI 或 ARMv8 SHA-1 指令的 CPU 上，用硬體指令實作 sha1dc（如 Chacon 的 patch），同時加速第一階段、CPU 第二階段和整包校驗碼。M1 的結果（3.12 節）顯示這是該平台上最大的剩餘收益。
4. **單一巨大物件的串流內平行**：用 Rapidgzip 式的 deflate block 猜測平行解壓。不過 sha1dc 仍是循序的，效益上限是解壓的部分。
5. **整合進 git**：把平行第一階段和 GPU 第二階段做成 `index-pack` 的選項，並在不同硬體（SHA-NI、PCIe 4/5、H100）上評估。

---

## 附錄：程式與重現

程式結構與建置方式見 repository 根目錄的 `README.md`。

| 實驗 | 腳本 |
|---|---|
| 建置 baseline 與所有測資 | `bench/setup.sh` |
| 3.4 正確性 | `bench/correctness.sh` |
| 3.5 端到端比較 | `bench/compare.sh` |
| 3.6 git 的剖析 | `bench/compare.sh`（含 `OPENSSL_SHA1` 版） |
| 3.7、3.8 strong 與 weak scaling | `bench/scaling.sh` |
| 3.9 GPU sha1dc 單元測試 | `make test-sha1dc && build/sha1dc_test <git 原始碼>/t/t0013/shattered-1.pdf` |
| 3.10、3.11 ablation 與敏感度 | `bench/ablation.sh` |
| 3.12 Apple M1 | `bench/macos.sh` |
| 所有圖 | `docs/figures/make_figures.py --a6000 <三個 log 的目錄> --m1 <macos.log>`（每個畫出的數字另存於 `figures_data.txt`） |

彙整 log：`bench/parse_bench.py <log> --median`。

# AddedPP

AddedPP, X (Twitter) hesaplari icin coklu is parcacikli (async) bir otomasyon aracidir.
Temel akis:

1. `UserByScreenName` ile hesabi dogrular (GraphQL endpoint).
2. `upload_media` klasorunden uygun bir resmi rastgele secer.
3. Medya yukleme akisini calistirir:
   - `INIT`
   - `APPEND` (chunk bazli)
   - `FINALIZE`
4. `account/update_profile_image.json` ile profil fotografini gunceller.

Herhangi bir adimda hata olursa hesap **failed** sayilir (hard-fail).

---

## 1) Gereksinimler

- Python 3.10+ (onerilen 3.11+)
- Windows / Linux / macOS (PowerShell ornekleri Windows icin)
- Gecerli `auth_token` + `ct0` cookie verileri
- Calisan proxy

Projede kullanilan paketler `requirements.txt` icindedir:

```txt
--pre
rnet
requests
beautifulsoup4
pycryptodome
gallery-dl
```

Kurulum:

```powershell
cd AddedPP
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -U pip
pip install -r requirements.txt
```

---

## 2) Klasor Yapisi

```txt
AddedPP/
  main.py
  config.json
  DataUsers.txt
  failed.txt
  locked.txt
  out.txt                 # legacy; aktif akista kullanilmiyor
  requirements.txt
  upload_media/
    ... (resimler, alt klasorler serbest)
```

---

## 3) Calistirma

```powershell
cd AddedPP
python main.py
```

Program baslangicta:

- config'i okur
- `DataUsers.txt` satirlarini parse eder
- parse ozetini loglar (`Parsed / Skipped / Total non-empty`)
- `upload_media` altindaki uygun gorselleri yukler
- thread sayisi kadar paralel islem baslatir

---

## 4) `config.json` Ayarlari

Ornek:

```json
{
  "threads": 50,
  "proxy": "host:port:user-session-random:pass",
  "user_agent": "Mozilla/5.0 ...",
  "request_timeout": 30,
  "txid_timeout": 20
}
```

Alanlar:

- `threads`: Ayni anda calisacak hesap sayisi.
- `proxy`: `ip:port:user:pass` veya tam URL.
- `user_agent`: Isteklerde kullanilan UA.
- `request_timeout`: HTTP timeout (sn).
- `txid_timeout`: Transaction ID provider timeout (sn).

### Proxy `random` placeholder destegi

Eger `proxy` degeri icinde `random` kelimesi geciyorsa (buyuk/kucuk harf fark etmez),
her worker/account calismasinda bu ifade otomatik rastgele token ile degistirilir.

- karakter seti: `a-zA-Z0-9`
- uzunluk: `12`
- ayni proxy stringinde birden fazla `random` varsa ayni token ile replace edilir

Ornek:

```txt
novada-zone-resi-session-random-sessTime-10
```

calisma aninda su sekle doner:

```txt
novada-zone-resi-session-aB3k9LmP0Qx2-sessTime-10
```

---

## 5) `DataUsers.txt` Formatlari

Program her satiri `:` ile boler ve ilk 3 alani sabit kabul eder:

- `username`
- `password`
- `email`

Kalan `rest` alanlari regex ile taranir:

- `auth_token` regex: `^[0-9a-fA-F]{40}$`
- `ct0` regex: `^[0-9a-fA-F]{64,}$`
- `TOTP` regex (opsiyonel): `^[A-Z2-7]{8,}$`

Desteklenen yaygin satir tipleri:

1. `username:password:email:auth_token:ct0`
2. `username:password:email:mailpass:auth_token:ct0`
3. `username:password:email:...:ct0:auth_token:TOTP`

Notlar:

- `TOTP` varsa hesap nesnesine alinır, yoksa bos kalir.
- `mailpass` parser tarafinda tutulur ama ana akista aktif kullanilmaz.
- `auth_token` veya `ct0` yoksa satir skip edilir.
- skip sebepleri loglanir.

---

## 6) Medya Secimi Kurallari (`upload_media`)

Program `upload_media` klasorunu **recursive** tarar (alt klasorler dahil).

Sadece su dosyalar dahil edilir:

- dosya tipinin `image/*` olmasi (mimetypes ile)
- dosya boyutunun `<= 2 MiB` olmasi
- bos dosya olmamasi

Her hesap icin bu uygun havuzdan `random.choice(...)` ile bir resim secilir.

---

## 7) Is Akisi (Tek Hesap)

1. Session olusturulur (`TLSClient`, async).
2. Proxy uygulanir.
3. `auth_token` + `ct0` cookie olarak session'a yazilir.
4. `UserByScreenName` cagrisi yapilir.
5. Medya akisi:
   - `INIT` (`upload.x.com/i/media/upload.json`)
   - `APPEND` (base64 media chunk, `segment_index`)
   - `FINALIZE`
6. Profil resmi guncelleme:
   - `POST https://api.x.com/1.1/account/update_profile_image.json`
   - form field `media_id=<finalized_media_id>`

Her adimda:

- HTTP status kontrol edilir
- API `errors` alanlari kontrol edilir
- lock/326 senaryosu kontrol edilir

Herhangi bir fail -> hesap `failed.txt` ye yazilir.

---

## 8) Cikti Dosyalari

### `failed.txt`

Basarisiz hesaplar buraya yazilir.
Format:

```txt
username:password:email:ct0:auth_token[:TOTP]
```

`TOTP` varsa satirin sonuna eklenir.

### `locked.txt`

Lock (or. code 326 / temporarily locked) yakalanan hesaplar:

```txt
username:password:email:ct0:auth_token
```

### `out.txt`

Gecmis akistan kalan dosyadir; mevcut profile-image akisinda aktif kullanilmaz.

---

## 9) Downloader Scripti (`upload_media/download_auto_media.py`)

Script, `gallery-dl` ile otomatik gorsel indirmeye yardimci olur.

Ornek:

```powershell
python upload_media/download_auto_media.py "https://unsplash.com/s/photos/crypto"
```

Onemli davranis:

- `--out` relative ise, **calistiginiz cwd'ye gore degil** script klasorune gore cozulur.
- Yani scripti nereden calistirsaniz da cikti beklenen klasore iner.

---

## 10) Sık Karsilasilan Hatalar

### A) `Image size must be <= 2.0 MiB`

Sebep: profil image endpoint limiti.
Cozum: `upload_media` icine 2 MiB alti gorseller koyun (program buyukleri zaten skip eder).

### B) `No accounts found. Exiting.`

Sebep: parse edilen gecerli hesap kalmamis.
Cozum: `DataUsers.txt` satirlarinda `auth_token` + `ct0` regex uyumunu kontrol edin.

### C) `Media klasoru bulunamadi`

Sebep: `AddedPP/upload_media` yok.
Cozum: klasoru olusturun ve image koyun.

### D) `processing_state=pending/in_progress`

Su an `FINALIZE` sonrasi STATUS polling uygulanmiyor.
Bu durumda hesap fail olur (hard-fail policy).

---

## 11) Performans / Stabilite Onerileri

- `threads` degerini proxy kalitenize gore kademeli arttirin.
- Ilk testte `threads: 1` ile baslayin.
- Gereksiz buyuk medyalari klasorde tutmayin (zaten skip loglarini sisirir).
- Proxy tarafinda `random` placeholder kullaniyorsaniz formati dogru yazin.

---

## 12) Guvenlik Notu

Bu proje hassas hesap verileri (`password`, `auth_token`, `ct0`) ile calisir.

- `DataUsers.txt` ve log dosyalarini guvenli saklayin.
- Yetkisiz ortamlarda calistirmayin.
- Sadece yetkili oldugunuz hesaplarda kullanin.

---

## 13) Hızlı Kontrol Listesi

- [ ] `pip install -r requirements.txt`
- [ ] `config.json` dolduruldu
- [ ] `DataUsers.txt` formati dogru
- [ ] `upload_media` icinde image dosyalari var (<=2 MiB)
- [ ] `python main.py` calisti
- [ ] Logda parse ozeti ve adim loglari gorundu

---

Sorun yasarsaniz logdan su satirlari paylasmaniz debug'u hizlandirir:

- `parse summary`
- ilk `lookup fail` veya `media-* fail` satiri
- ilgili `response | info` icerigi

---

# AddedPP (English)

AddedPP is a multi-threaded (async) automation tool for X (Twitter) accounts.
Current main flow:

1. Verifies account context with `UserByScreenName` (GraphQL endpoint).
2. Randomly picks a valid image from the `upload_media` folder.
3. Runs media upload flow:
   - `INIT`
   - `APPEND` (chunk-based)
   - `FINALIZE`
4. Updates profile image via `account/update_profile_image.json`.

If any step fails, the account is treated as **failed** (hard-fail policy).

---

## 1) Requirements

- Python 3.10+ (3.11+ recommended)
- Windows / Linux / macOS (PowerShell examples are Windows-oriented)
- Valid `auth_token` + `ct0` cookie values
- Working proxy

Used packages (from `requirements.txt`):

```txt
--pre
rnet
requests
beautifulsoup4
pycryptodome
gallery-dl
```

Install:

```powershell
cd AddedPP
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -U pip
pip install -r requirements.txt
```

---

## 2) Folder Structure

```txt
AddedPP/
  main.py
  config.json
  DataUsers.txt
  failed.txt
  locked.txt
  out.txt                 # legacy; not used by current active flow
  requirements.txt
  upload_media/
    ... (images; nested subfolders are supported)
```

---

## 3) Run

```powershell
cd AddedPP
python main.py
```

At startup, the program:

- loads config
- parses `DataUsers.txt`
- logs parse summary (`Parsed / Skipped / Total non-empty`)
- loads eligible images from `upload_media`
- starts processing accounts with configured concurrency

---

## 4) `config.json` Settings

Example:

```json
{
  "threads": 50,
  "proxy": "host:port:user-session-random:pass",
  "user_agent": "Mozilla/5.0 ...",
  "request_timeout": 30,
  "txid_timeout": 20
}
```

Fields:

- `threads`: number of parallel account workers.
- `proxy`: `ip:port:user:pass` or full URL.
- `user_agent`: request user-agent.
- `request_timeout`: HTTP timeout in seconds.
- `txid_timeout`: Transaction ID provider timeout in seconds.

### Proxy `random` placeholder support

If `proxy` contains `random` (case-insensitive), it is replaced automatically with a random token for each worker/account execution.

- character set: `a-zA-Z0-9`
- token length: `12`
- if multiple `random` occurrences exist in the same string, they are replaced using the same generated token

Example:

```txt
novada-zone-resi-session-random-sessTime-10
```

becomes at runtime:

```txt
novada-zone-resi-session-aB3k9LmP0Qx2-sessTime-10
```

---

## 5) `DataUsers.txt` Formats

Each line is split by `:` and first 3 fields are fixed:

- `username`
- `password`
- `email`

Remaining `rest` fields are scanned by regex:

- `auth_token` regex: `^[0-9a-fA-F]{40}$`
- `ct0` regex: `^[0-9a-fA-F]{64,}$`
- `TOTP` regex (optional): `^[A-Z2-7]{8,}$`

Common supported line styles:

1. `username:password:email:auth_token:ct0`
2. `username:password:email:mailpass:auth_token:ct0`
3. `username:password:email:...:ct0:auth_token:TOTP`

Notes:

- If `TOTP` exists, it is captured; otherwise it stays empty.
- `mailpass` is parsed and stored, but not used in the active flow.
- If `auth_token` or `ct0` is missing, line is skipped.
- Skip reasons are logged.

---

## 6) Media Selection Rules (`upload_media`)

The program scans `upload_media` **recursively** (nested folders included).

Only files that match all conditions are included:

- MIME type starts with `image/`
- file size is `<= 2 MiB`
- file is not empty

For each account, one image is selected with `random.choice(...)` from this eligible pool.

---

## 7) Per-Account Workflow

1. Create async TLS session (`TLSClient`).
2. Apply proxy.
3. Set `auth_token` + `ct0` cookies into session.
4. Run `UserByScreenName`.
5. Media flow:
   - `INIT` (`upload.x.com/i/media/upload.json`)
   - `APPEND` (base64 media chunks with `segment_index`)
   - `FINALIZE`
6. Profile image update:
   - `POST https://api.x.com/1.1/account/update_profile_image.json`
   - form field `media_id=<finalized_media_id>`

Each step includes:

- HTTP status checks
- API `errors` parsing/checking
- lock-state checks (e.g., code 326 / temporarily locked)

Any failure -> account is written to `failed.txt`.

---

## 8) Output Files

### `failed.txt`

Failed accounts are written here.
Format:

```txt
username:password:email:ct0:auth_token[:TOTP]
```

If TOTP exists, it is appended at the end.

### `locked.txt`

Accounts detected as locked are written here:

```txt
username:password:email:ct0:auth_token
```

### `out.txt`

Legacy output file; not used in the current profile-image flow.

---

## 9) Downloader Script (`upload_media/download_auto_media.py`)

Helps download images automatically using `gallery-dl`.

Example:

```powershell
python upload_media/download_auto_media.py "https://unsplash.com/s/photos/crypto"
```

Important behavior:

- If `--out` is relative, it is resolved relative to the script folder, not current working directory.
- So output remains predictable no matter where you run the command from.

---

## 10) Common Errors

### A) `Image size must be <= 2.0 MiB`

Cause: profile image endpoint limit.
Fix: keep images under 2 MiB in `upload_media` (larger files are skipped automatically).

### B) `No accounts found. Exiting.`

Cause: no valid parseable account lines remain.
Fix: verify `DataUsers.txt` and ensure `auth_token` + `ct0` match regex rules.

### C) `Media klasoru bulunamadi`

Cause: missing `AddedPP/upload_media`.
Fix: create the folder and place images inside.

### D) `processing_state=pending/in_progress`

Currently there is no STATUS polling after `FINALIZE`.
With current hard-fail policy, this state is treated as fail.

---

## 11) Performance / Stability Tips

- Increase `threads` gradually according to proxy quality.
- Start with `threads: 1` for first validation runs.
- Remove oversized/unusable media files to reduce noisy skip logs.
- If using proxy `random` placeholders, verify proxy format carefully.

---

## 12) Security Notes

This project processes sensitive account data (`password`, `auth_token`, `ct0`).

- Store `DataUsers.txt` and logs securely.
- Do not run in untrusted environments.
- Use only on accounts you are authorized to manage.

---

## 13) Quick Checklist

- [ ] `pip install -r requirements.txt`
- [ ] `config.json` configured
- [ ] `DataUsers.txt` format validated
- [ ] `upload_media` contains valid images (`<= 2 MiB`)
- [ ] `python main.py` runs successfully
- [ ] parse summary and step-by-step logs are visible

---

For faster debugging, share these log lines:

- `parse summary`
- first `lookup fail` or `media-* fail` line
- related `response | info` content

---

# AddedPP（中文）

AddedPP 是一个面向 X（Twitter）账号的多线程（async）自动化工具。当前主流程如下：

1. 通过 `UserByScreenName`（GraphQL）校验账号上下文。  
2. 从 `upload_media` 目录随机选择一张合规图片。  
3. 执行媒体上传流程：`INIT -> APPEND -> FINALIZE`。  
4. 调用 `account/update_profile_image.json` 更新头像。  

任一步骤失败，账号会按 **hard-fail** 计入失败。

---

## 1) 环境要求

- Python 3.10+（推荐 3.11+）
- Windows / Linux / macOS
- 有效的 `auth_token` 与 `ct0`
- 可用代理

依赖见 `requirements.txt`：

```txt
--pre
rnet
requests
beautifulsoup4
pycryptodome
gallery-dl
```

安装示例：

```powershell
cd AddedPP
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -U pip
pip install -r requirements.txt
```

---

## 2) 目录结构

```txt
AddedPP/
  main.py
  config.json
  DataUsers.txt
  failed.txt
  locked.txt
  out.txt                 # 历史遗留，当前主流程不使用
  requirements.txt
  upload_media/           # 支持子目录递归
```

---

## 3) 运行方式

```powershell
cd AddedPP
python main.py
```

启动后会：

- 读取配置
- 解析 `DataUsers.txt`
- 输出解析统计（Parsed / Skipped / Total non-empty）
- 递归加载可用图片
- 按 `threads` 并发处理账号

---

## 4) `config.json` 说明

示例：

```json
{
  "threads": 50,
  "proxy": "host:port:user-session-random:pass",
  "user_agent": "Mozilla/5.0 ...",
  "request_timeout": 30,
  "txid_timeout": 20
}
```

字段含义：

- `threads`：并发账号数
- `proxy`：`ip:port:user:pass` 或完整 URL
- `user_agent`：请求 UA
- `request_timeout`：HTTP 超时（秒）
- `txid_timeout`：Transaction ID 生成超时（秒）

### 代理 `random` 占位符

如果 `proxy` 字符串里包含 `random`（不区分大小写），每个 worker/account 执行时会自动替换为随机 token：

- 字符集：`a-zA-Z0-9`
- 长度：`12`

---

## 5) `DataUsers.txt` 格式

每行按 `:` 分割，前 3 项固定：

- `username`
- `password`
- `email`

其余字段用正则识别：

- `auth_token`：`^[0-9a-fA-F]{40}$`
- `ct0`：`^[0-9a-fA-F]{64,}$`
- `TOTP`（可选）：`^[A-Z2-7]{8,}$`

常见格式：

1. `username:password:email:auth_token:ct0`
2. `username:password:email:mailpass:auth_token:ct0`
3. `username:password:email:...:ct0:auth_token:TOTP`

说明：

- `TOTP` 有则保存，无则为空
- `mailpass` 目前仅解析保存，不参与主流程
- 缺少 `auth_token` 或 `ct0` 的行会被 skip 并记录原因

---

## 6) 图片筛选规则（`upload_media`）

程序会递归扫描 `upload_media`（含子目录），仅保留：

- MIME 类型为 `image/*`
- 文件大小 `<= 2 MiB`
- 非空文件

每个账号从可用池中随机选择一张图片。

---

## 7) 单账号处理流程

1. 创建 async TLS session  
2. 应用代理  
3. 写入 `auth_token` + `ct0` cookies  
4. 调用 `UserByScreenName`  
5. 媒体上传：`INIT -> APPEND -> FINALIZE`  
6. 调用 `update_profile_image` 完成头像更新  

每一步都做：

- HTTP 状态码检查
- API `errors` 字段检查
- 锁号检查（如 code 326）

任一步失败 -> 写入 `failed.txt`。

---

## 8) 输出文件

### `failed.txt`

失败账号格式：

```txt
username:password:email:ct0:auth_token[:TOTP]
```

### `locked.txt`

锁号账号格式：

```txt
username:password:email:ct0:auth_token
```

### `out.txt`

历史文件，当前流程不使用。

---

## 9) 常见报错

### A) `Image size must be <= 2.0 MiB`

头像接口限制导致。请使用 2MiB 以内图片（大图会自动跳过）。

### B) `No accounts found. Exiting.`

可解析账号为 0。请检查 `DataUsers.txt` 与正则匹配情况。

### C) `Media klasoru bulunamadi`

缺少 `AddedPP/upload_media` 目录。

### D) `processing_state=pending/in_progress`

当前未实现 `FINALIZE` 后的 STATUS 轮询，此状态按失败处理（hard-fail）。

---

## 10) 安全建议

该项目处理敏感信息（`password`、`auth_token`、`ct0`）：

- 妥善保护 `DataUsers.txt` 与日志文件
- 不要在不可信环境运行
- 仅用于你有权限管理的账号

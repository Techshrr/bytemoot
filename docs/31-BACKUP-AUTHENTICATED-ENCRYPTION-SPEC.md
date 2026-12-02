# 31 · 备份认证加密规范（BMENC1 / AES-256-GCM AEAD）

**状态：强制实施并作为 P6 正式生产部署前置安全门禁。** 本文补充 [06](06-DEPLOYMENT-AND-OPERATIONS.md) 与 [29](29-DOCKER-DELIVERY-AND-OPERATIONS.md)，定义 ByteMoot 逻辑备份、媒体打包备份、PITR 基础备份及 WAL 归档的认证加密格式、密钥保管与历史兼容策略。

---

## 1. 现有成熟格式评估与选型说明

在确定 `BMENC1` 前，对以下成熟加密方案进行了评估：

| 方案 | 流式大文件 | AEAD 认证 | 依赖与运维成本 | 评估结论 |
|---|---|---|---|---|
| `age` / `rage` | 支持 | ChaCha20-Poly1305 | 需在所有宿主机与容器额外安装并维护外部二进制，超出 ByteMoot 锁定 Python 依赖链 | 不引入额外外部二进制 |
| `gpg` / OpenSSL CMS | 支持 | 取决于配置 | 密钥环/证书管理复杂、历史配置陷阱多、需额外运维依赖 | 不采用 |
| `cryptography.fernet` | **不支持**（整文件载入内存） | AES-128-CBC + HMAC-SHA256 | 无法处理 GB 级 PostgreSQL + 媒体备份 | 不适用 |
| Google Tink Streaming AEAD | 支持 | AES-256-GCM-HKDF | 需引入庞大 C++/Bazel 原生扩展，违背最小依赖原则 | 不引入重型依赖 |
| **BMENC1（基于 `cryptography.AESGCM` 分块流式 AEAD）** | **支持（1 MiB 恒定内存）** | **AES-256-GCM 完整 128-bit 标签** | **零新增第三方包**（直接声明项目已锁定的 `cryptography==50.0.2`） | **采用** |

`BMENC1` 严格调用 `cryptography.hazmat.primitives.ciphers.aead.AESGCM` 与 `PBKDF2HMAC(SHA256)`，不自行实现任何底层密码原语，结构遵循成熟的流式分块 AEAD 模式（与 Tink / age 分块认证思路一致）。

---

## 2. `BMENC1` 二进制格式规范

### 2.1 文件头（`header_bytes`）

固定头 **46 字节**（网络字节序 Big-Endian：`>6sBBI16s12sIH`）紧接可变长 UTF-8 JSON 元数据：

| 偏移 | 长度 | 类型 | 字段 | 强制校验规则 |
|---:|---:|---|---|---|
| 0 | 6 | bytes | `magic` | 必须为 `BMENC1`；若为 `Salted__` 则显式报旧 CBC 格式错误并**禁止自动降级** |
| 6 | 1 | uint8 | `version` | 必须为 `0x01` |
| 7 | 1 | uint8 | `kdf_id` | 必须为 `0x01`（PBKDF2-HMAC-SHA256） |
| 8 | 4 | uint32 | `iterations` | 默认 `600,000`；解密强制限制 `[600_000, 5_000_000]`（防降级与 CPU DoS） |
| 12 | 16 | bytes | `salt` | 每次加密由 `os.urandom(16)` 生成；禁止全零 |
| 28 | 12 | bytes | `base_nonce` | 每次加密由 `os.urandom(12)` 生成；禁止全零 |
| 40 | 4 | uint32 | `chunk_size` | 默认 `1,048,576`（1 MiB）；解密强制限制 `[4_096, 16_777_216]`（防内存 DoS） |
| 44 | 2 | uint16 | `meta_len` | `1 <= meta_len <= 4096`（禁止空元数据） |
| 46 | `meta_len` | UTF-8 JSON | `meta_bytes` | 规范 JSON 对象：必填 `backup_id`（UUIDv4）、`backup_kind`（`full`/`pitr`/`wal`）、`created_at_utc`（ISO-8601 UTC，禁止异常未来时间）、`project`；WAL 归档必填 `wal_name`；可选 `image` |

完整 `header_bytes = fixed_header || meta_bytes` 作为每块 GCM AAD 的前缀受到密码学认证。

### 2.2 密钥派生、Nonce 与分块帧结构

- **密钥派生**：`key = PBKDF2-HMAC-SHA256(passphrase, salt, iterations, dklen=32)`。口令仅允许通过文件（`--passphrase-file`）读取，剥离末尾 `\r\n` 后长度不得少于 16 字节，严禁通过命令行参数传入。
- **分块计数与单密钥数据量上限**：
  - 计数器上限：`0 <= chunk_index < 2^32 - 1`，从算术层面杜绝 32 位溢出与 Nonce 回绕；
  - **单密钥明文硬上限（64 GiB）**：尽管 32 位分块计数器在 1 MiB 块下可编址更大体积，但参考 NIST SP 800-38D 对单把 AES-GCM 密钥下总块加密调用次数与 GHASH 多消息认证安全裕量的保守工程约束，每份独立 Salt 派生密钥的单文件明文硬上限限定为 **64 GiB（约 $2^{32}$ 个 128-bit AES blocks）**；该值系保守工程安全裕量而非普适理论阈值。若未来单体备份超过 64 GiB，必须拆分为多份归档以各自使用全新随机 Salt 派生独立密钥。
- **唯一 Nonce**：`nonce_i = base_nonce XOR (0x00000000 || uint64_be(chunk_index))`。同一密钥下每块 Nonce 严格唯一；不同备份拥有独立随机 `salt` 与 `base_nonce`。
- **分块 AAD**：`AAD_i = header_bytes || uint64_be(chunk_index) || uint8(flag)`，其中 `flag ∈ {0x00 (CONTINUATION), 0x01 (FINAL)}`。
- **分块线格式**：`uint8(flag) || uint32_be(ct_len) || ciphertext_with_16B_tag`，其中强制 `16 <= ct_len <= chunk_size + 16`，完整保留 **128-bit GCM 认证标签**，不允许截短。
- **向后兼容声明（RC.3 → RC.4）**：`BMENC1` v1 二进制线格式与既有 RC.3 加密归档完全兼容（RC.3 全量/PITR 归档已完整包含必填 4 字段），可在不降级的前提下直接通过 RC.4 `backup-crypto.py` / `restore.sh` 认证恢复；针对超过常规新鲜度窗口的历史合法归档，须显式传入 `--historical-restore`（豁免年龄上限但仍强制全块 AEAD、非未来时间与项目/类型身份认证）。

### 2.3 空文件、整块边界、结束块与 EOF 规则

- **空文件（0 字节）**：输出恰好 1 个块（`chunk_index=0`，`flag=0x01`，明文 `b""`，`ct_len=16` 仅含认证标签）。
- **整块边界（如 `N * chunk_size`）**：通过前瞻读判断 EOF，最后一块满块直接标记 `flag=0x01`，不产生多余空尾块。
- **非结束空块禁止**：`flag=0x00` 且解密后明文长度为 0 时直接报错拒绝。
- **截断与尾部注入防护**：流结束未遇到 `flag=0x01` 报截断错误；遇到 `flag=0x01` 后若仍存在任意字节立即报尾部注入错误。

---

## 3. 安全不变量与防篡改边界

1. **先完整认证解密，再解包/恢复**：`deploy/backup-crypto.py decrypt` 仅将明文写入目标目录下 `0600` 权限临时文件，并注册 `SIGINT`/`SIGTERM` 与异常清理处理器；**仅当全部块的 128-bit GCM 标签、`flag=0x01`、精确 EOF 及元数据身份校验全部通过后**才原子 `os.replace` 发布。任意错误（含磁盘满 `ENOSPC` 或进程中断）均删除临时文件且不产生可用明文。
2. **解包前 tar 安全校验**：`deploy/backup-crypto.py safe-extract` 在写出任何文件前全量扫描 tar 成员，拒绝绝对路径、`..` 路径穿越、所有符号链接/硬链接、设备文件/FIFO 及超限条目。
3. **无密钥校验定位**：外层 `.sha256` 与归档内 `SHA256SUMS` 仅用于快速发现传输/落盘损坏与文件清点，**绝不作为防恶意篡改或来源认证的替代机制**；即使攻击者同时替换远端 `.tar.gz.enc` 与 `.sha256`，缺乏离线口令仍无法伪造 `AES-256-GCM` 标签。
4. **防旧备份冒充与跨项目重放**：`backup_id`、`project`、`backup_kind`、`created_at_utc` 受 AEAD 头部认证；`restore.sh` 支持 `--expect-source-project`、`--expect-kind`、`--expect-backup-id` 与 `--max-backup-age-hours`，并交叉核对 AEAD 头部与归档内 `backup-metadata.json`。

---

## 4. 备份密钥独立保管与恢复方案

1. **独立性原则**：备份加密口令（建议 `>= 32` 字节高熵随机值，如 `secrets.token_urlsafe(40)`）**必须独立于源服务器及异地备份存储桶**保存：
   - 源服务器仅在 `/etc/bytemoot/backup-secrets/backup_passphrase`（目录 `0700 root:root`，文件 `0600 root:root`）存放用于自动备份；
   - **禁止**将口令存入 Git 仓库、Docker 镜像、`.env`、CI secrets/artifacts 或同一 R2 备份桶；
   - 所有者须在至少两处离线/独立密码管理器或硬件安全介质中保留口令副本及当前密钥版本号。
2. **轮换策略**：定期或在运维人员变动、主机泄露后轮换备份口令；历史保留期内的备份可凭离线归档的对应时期口令验证/恢复。

---

## 5. 历史 RC.1 / RC.2 旧版 CBC 备份兼容与禁止自动降级策略

- **默认停止生成 CBC 备份**：自本规范实施起，`deploy/backup.sh`、`deploy/pitr-backup.sh`、`deploy/wal-archive.sh` 全部仅生成 `BMENC1` AEAD 备份，`deploy/offsite-backup.py` 拒绝上传旧 `Salted__` CBC 文件。
- **严禁自动降级**：`deploy/backup-crypto.py` 与 `deploy/restore.sh` 遇到 `Salted__` 头部立即中止并报错，绝不静默回退到 OpenSSL CBC。
- **显式离线兼容（仅限历史 RC.1 / RC.2 测试归档且须所有者明确授权）**：
  > **警告**：旧版 OpenSSL `AES-256-CBC` 归档**不具备 AEAD 认证加密保障**，仅可用于经所有者独立确认来源可信的历史测试归档离线迁移，禁止用于生产常规恢复路径。
  ```bash
  # 仅在隔离离线环境中、经所有者授权后手动转换为 BMENC1：
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
    -pass file:/secure/old_passphrase -in legacy.tar.gz.enc -out /secure/tmp/legacy.tar.gz
  python3 deploy/backup-crypto.py encrypt \
    --input /secure/tmp/legacy.tar.gz --output migrated.tar.gz.enc \
    --passphrase-file /secure/new_passphrase --project bytemoot-staging --backup-kind full
  shred -u /secure/tmp/legacy.tar.gz
  ```

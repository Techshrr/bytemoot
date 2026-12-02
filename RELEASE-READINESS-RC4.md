# ByteMoot `v1.0.0-rc.4` 发布就绪度评估报告（`RELEASE-READINESS-RC4`）

- **评估对象**：分支 `fix/rc4-audit-remediation`（Draft PR [#7](https://github.com/Techshrr/bytemoot/pull/7)，代码验证基线 Commit `f6ad216`，基于冻结基线 `v1.0.0-rc.3` @ `b386ceb96bf53dd16e0bc8bb5d9deafd286eca9c`）
- **评估日期**：`2026-12-02`
- **当前候选结论**：

> ## **HOLD — 已通过全部自动化代码/安全/CI/三引擎 E2E 门禁；等待独立 Diff 审计与实机/第三方复测，当前【不宣称】P6 正式生产上线就绪**
>
> **判定依据**：
> 1. RC.3 独立审计的全部 **6 项上线阻断项（`F-01`–`F-06`）**、**12 项上线前修复项（`F-07`–`F-09`, `F-11`–`F-19`）**、**5 项关联项（`F-20`, `F-23`–`F-26`）** 及 2 项限定子项（`F-10`、`F-22`）均已完成最小聚焦修复，并在 PR #7 的真实 PostgreSQL 18 + Redis 7.4 + Chromium/Firefox/WebKit GitHub Actions CI 中全部绿灯通过（**4/4 Jobs PASS，252 passed / 4 skipped，0 可修复漏洞，0 密钥泄露**）。
> 2. 然而，因既有两台临时测试 VPS 已由所有者销毁，且本分支尚未合入 `main`、尚未构建发布 `v1.0.0-rc.4` 不可变 GHCR 镜像，**5 项实机/跨机/第三方联调用例（`OPS-001`、`OPS-005`、`OPS-006`、`OPS-012`、`STORE-002`）与 2 项可选大规模压测（`OPS-007`、`SRCH-001`）尚未在 RC.4 代码上重新实测**。按严格诚实原则，绝不沿用 RC.3 的实机 PASS 结论，也不得提前宣称具备 P6 直接生产上线条件。

---

## 一、RC.4 发布门禁状态总览（对比 RC.3）

| 门禁类别 | RC.3 状态 | RC.4 分支现状 | 实证与未决事项 |
|---|---|---|---|
| **G1. S0 注册策略与认证安全** | PASS（附缺口） | **PASS（CI 已验）** | `f6ad216` Run `46958671410`：补齐 100 路 OAuth 同码与策略切换并发、`SEC-003`、`AUTH-022..025/029`、路由表零 allauth 端点断言。 |
| **G2. 应用抗 DoS 与多维限流** | FAIL（阻断） | **PASS（CI 已验）** | `F-02`/`F-03`/`F-04`/`F-16` 全部修复并由真实 Redis 7.4 验证（IPv6 `/64` + 账号/邮箱多维桶、`reset_password` 零行锁争用、代理配置强校验）。 |
| **G3. 业务闭环与会话安全** | FAIL | **PASS（CI 已验）** | `F-07`/`F-14`/`F-15`/`F-17`/`F-24`/`F-25` 全部修复并通过 252 项 pytest（含搜索 SQL 回归上限与 `close_own_account` 登出修复）。 |
| **G4. `BMENC1` 认证加密** | CONDITIONAL PASS | **PASS（CI + 本地已验）** | `F-11`/`F-23` 全部修复，新增 17 组加密/边界/WAL 绑定/64 GiB 界/CLI 测试全绿，且保持对 RC.3 既有 `BMENC1` 归档完全向后兼容。 |
| **G5. 生产持续灾备与 PITR** | FAIL（阻断） | **CONDITIONAL（代码/CI PASS，实机 BLOCKED）** | `compose.pitr.yaml`（`archive_timeout=180` + 非 root `wal-archiver`）、`scheduled-backup.sh`、`backup.rules.yaml`、`restore.sh --restore-media-to-r2` 与 `upgrade.sh` 已落地并通过 CI 隔离恢复（`6.86s`）/PITR（`0.36s`）/`promtool`/单测；**需在新测试主机实测真实跨机 R2 恢复与低流量连续 WAL RPO（`OPS-005`/`OPS-006`/`OPS-012`）**。 |
| **G6. 不可变发布与供应链安全** | FAIL（阻断） | **CONDITIONAL（PR CI PASS，发版流待打 Tag 实测）** | `uv`/`postgres`/`redis`/`nginx` 已全锁定 `@sha256`；清理基础镜像冗余 `pip`/`setuptools`/`ensurepip` 后 Trivy `os,library` Python 库 0 HIGH/0 CRITICAL、OS 0 可修复 HIGH；`gitleaks dir+git` 0 leaks；`release-image.yml` 已加 `main` 祖先与 CI 绿灯强门禁（待合并并打 `v1.0.0-rc.4` 时实测）。 |
| **G7. 公开 URL 与规范一致性** | FAIL（阻断） | **PASS（CI 已验）** | `F-05` 严格按方案 A 恢复 `/nodes`、`/go/<slug>`、`/t/<id>`、`/u/<id>` 与权限感知 301 重定向；`F-20` 补齐 4 索引 + 默认值 + ADR-022/023/024，25 表 / 207 字段校验全绿。 |
| **G8. 测试证据链与浏览器回归** | FAIL | **PASS（自动化 CI） / BLOCKED（实机联调）** | 入库 3 引擎 Playwright E2E（Run `46958671410` Chromium/Firefox/WebKit 全绿，暗黑对比度 `8.3:1`、Skip-link、全局登出、320px 零溢出、JS/无 JS 全通）；`TEST-REGISTER.csv` 如实更新为 **69 PASS / 5 BLOCKED / 2 NOT_RUN / 0 FAIL**。 |

---

## 二、未验证 / 受限项汇总（禁止隐瞒）

| 类别 | 对应测试 ID | 当前状态 | 原因与解除条件 |
|---|---|---|---|
| 真实公网 HTTPS / Cookie / Cloudflare 反代链 / Google OIDC & GitHub OAuth / SMTPS 联调 | `OPS-001` | **`BLOCKED`** | 旧 Staging VPS 已销毁；需在新临时测试主机部署 `v1.0.0-rc.4` 后执行完整公网与第三方回调实测。 |
| 真实新主机连续 WAL 归档（`compose.pitr.yaml` `archive_timeout=180`）与低流量 RPO + 跨机 R2 PITR 实测 | `OPS-005` | **`BLOCKED`** | 需在真实主机持续观察低流量写入经 `wal-archiver` 加密入 R2 的完整端到端 RPO（验证 ≤ 300s），并在第二台空机恢复验证。 |
| 不可变 GHCR 镜像升级、`upgrade.sh` 强加密前备、迁移快照校验与回滚实测 | `OPS-006` | **`BLOCKED`** | 需合入 `main` 并触发 `release-image.yml` 生成 `v1.0.0-rc.4` 不可变摘要后，在真实主机执行升级与 `--rollback` 复测。 |
| 独立空 VPS 跨机灾难恢复（含主库 + R2 媒体重建 `--restore-media-to-r2` + 定时全量备份 + `prune` 校验） | `OPS-012`, `STORE-002` | **`BLOCKED`** | 旧 VPS #1/#2 已销毁；需新准备两台临时测试 VPS 与独立测试 R2 桶执行端到端跨机灾备与真实 RTO/RPO 测量。 |
| 10k / 100k 主题 Opt-in 性能压测（`BYTEMOOT_COMMUNITY_BENCH=1`、`BYTEMOOT_SEARCH_BENCH=1`） | `OPS-007`, `SRCH-001` | **`NOT_RUN`** | 常规 CI 已通过 SQL 查询数上限回归测试；大规模压测在后续实机或独立大内存 CI 跑批中复核。 |
| `release-image.yml` 实际触发发版验证 | `F-06` 实跑 | **`NOT_RUN`** | 严格遵守授权边界：本阶段不合入 `main`、不打 `v1.0.0-rc.4` Tag、不推 GHCR。 |

---

## 三、下一阶段推进路径与实机复测资源清单

### 第一步：独立 Diff 审计与 `v1.0.0-rc.4` 不可变发版（待所有者审阅批准）
1. 审阅 PR [#7](https://github.com/Techshrr/bytemoot/pull/7) 的完整 Diff 及 [AUDIT-REMEDIATION-RC4.md](AUDIT-REMEDIATION-RC4.md)。
2. 确认无异议后由所有者批准合并至 `main`，打 `v1.0.0-rc.4` Tag 并触发 `.github/workflows/release-image.yml`，验证新的 `main` 祖先校验、CI 绿灯校验、`gitleaks git`、Trivy `os,library` 与不可变 `@sha256` 产出。

### 第二步：实机与第三方服务复测所需最小资源清单（P6 上线前必过）

| 资源项 | 用途与最小规格建议 | 安全要求 |
|---|---|---|
| **临时测试 VPS #1（源站）** | Ubuntu 24.04 LTS（2 vCPU / 4 GiB RAM / 40 GiB SSD），用于验证 `install.sh`、`upgrade.sh`、`compose.pitr.yaml` 持续 WAL 归档（`archive_timeout=180`）、`bytemoot-backup.timer` 定时任务、Cloudflare 真实代理链与 OAuth/SMTPS/R2 | 全新临时 SSH 密钥；仅开放 22/443（443 收敛至 Cloudflare 边缘 CIDR）；验收完成后销毁 |
| **临时测试 VPS #2（干净灾备机）** | Ubuntu 24.04 LTS（2 vCPU / 4 GiB RAM / 40 GiB SSD），用于验证空机 `restore.sh`（含 `--restore-media-to-r2`）与跨机 AEAD PITR 端到端 RTO/RPO | 独立主机，不复用 VPS #1 任何本地卷或缓存；验收完成后销毁 |
| **测试子域名 + Cloudflare Proxy（Full Strict + Origin Cert）** | 验证真实 `CF-Connecting-IP` -> Nginx `cloudflare-real-ip.conf` -> `DJANGO_TRUSTED_CLIENT_IP_PROXIES` 限流隔离、HTTPS 安全头与 ADR-009 公开 URL | 使用独立 staging 子域名，绝不指向已销毁旧 IP |
| **全新测试用外部服务凭据** | 独立 staging Google OIDC、GitHub OAuth App、SMTPS 测试账号、Cloudflare R2 主媒体测试桶 + 跨账号异地加密备份桶（独立 Access Key）、全新测试 `backup_passphrase` 与只读 GHCR PAT | 严格与正式生产凭据物理隔离；P6 正式上线前全部轮换/作废；绝不入 Git/日志/报告 |
| **独立离线密钥保管介质（P6 生产前）** | 在 P6 正式上线前，为生产 `backup_passphrase` 与跨账号 R2 恢复凭据建立独立于源站及备份桶的离线密码库/硬件备份方案，并确认 R2 桶控制台无误删生命周期规则 | 遵循 `docs/31` 与 `AGENTS.md` 红线 |

### 第三步：正式生产上线（P6 — 须所有者再次书面授权）
仅当上述 5 项 `BLOCKED` 实机复测在 `v1.0.0-rc.4` 上全部转为实证 `PASS`、所有测试凭据轮换/清理完毕、且仓库所有者明确签字批准后，方可进入 P6 正式生产部署。

# ByteMoot `v1.0.0-rc.4` 发布就绪度评估报告（`RELEASE-READINESS-RC4`）

- **评估对象**：分支 `feat/ui-vercel-geek`（Draft PR [#8](https://github.com/Techshrr/bytemoot/pull/8)，基于 `fix/rc4-audit-remediation` Draft PR [#7](https://github.com/Techshrr/bytemoot/pull/7)；代码与双机实测基线 Commit `c8995d3`，原始冻结基线 `v1.0.0-rc.3` @ `b386ceb96bf53dd16e0bc8bb5d9deafd286eca9c`）
- **评估日期**：`2026-12-06`
- **当前候选结论**：

> ## **HOLD — 自动化 CI 与双机核心灾备/低流量 RPO/R2 媒体重建已实测 `PASS`；仅余 2 项受第三方条件阻断项（`OPS-001` 域名 OAuth/SMTPS、`OPS-006` 公开 GHCR 与 `v1.0.0-rc.4` Tag 升级回滚），待补齐后方可签字进入 P6**
>
> **判定依据**：
> 1. 审计修复（`F-01`–`F-26`）+ Vercel `DESIGN.md` 极客社区 UI（阶段一/二/三 + 零授权纯系统原生字体 + ADR-025）已通过 PR #8 最新 CI（Runs `47678271755`、`47678271775`、`47678271751`，含三引擎 Playwright E2E 与 18 张截图）。
> 2. 在两台全新临时 Ubuntu 24.04.5 主机（源站 `202.182.108.7` + 干净灾备机 `45.76.194.175`）与 Cloudflare R2（`bytemoot-backups`）上已完成 **`OPS-005`（真实低流量 WAL RPO=`89s`、跨机 AEAD PITR RTO=`34s`）**、**`OPS-012`（`scheduled-backup.sh` 9s PASS、篡改/重放负测拒止、空机 DR RTO=`23s`）**、**`STORE-002`（删对象检出与 R2 重建字节 100% 一致）** 与 **`OPS-011`（跨机伪造 `X-Forwarded-For` 第 31 次精确 `429`）**，并在实战中定位修复了 3 个真实运维脚本缺陷（`a30ae2d`、`d7057a6`、`c8995d3`）。
> 3. **诚实剩余边界**：`quality/TEST-REGISTER.csv` 当前为 **72 PASS / 2 BLOCKED / 2 NOT_RUN / 0 FAIL**——`OPS-001` 仍待绑定公网测试域名以触发真实 Google/GitHub OAuth 回调与 SMTPS；`OPS-006` 因 GHCR Package 当前为 Private（VPS #2 匿名拉取 `unauthorized`）且 `v1.0.0-rc.4` Tag 尚未打标而待复测；本轮测试媒体与备份临时共用 `bytemoot-backups` 桶，P6 正式上线必须保持媒体桶与备份桶跨账号物理分离。

---

## 一、RC.4 发布门禁状态总览（对比 RC.3）

| 门禁类别 | RC.3 状态 | RC.4 分支现状 | 实证与未决事项 |
|---|---|---|---|
| **G1. S0 注册策略与认证安全** | PASS（附缺口） | **PASS（CI 已验）** | `f6ad216` Run `46958671410`：补齐 100 路 OAuth 同码与策略切换并发、`SEC-003`、`AUTH-022..025/029`、路由表零 allauth 端点断言。 |
| **G2. 应用抗 DoS 与多维限流** | FAIL（阻断） | **PASS（CI 已验）** | `F-02`/`F-03`/`F-04`/`F-16` 全部修复并由真实 Redis 7.4 验证（IPv6 `/64` + 账号/邮箱多维桶、`reset_password` 零行锁争用、代理配置强校验）。 |
| **G3. 业务闭环与会话安全** | FAIL | **PASS（CI 已验）** | `F-07`/`F-14`/`F-15`/`F-17`/`F-24`/`F-25` 全部修复并通过 252 项 pytest（含搜索 SQL 回归上限与 `close_own_account` 登出修复）。 |
| **G4. `BMENC1` 认证加密** | CONDITIONAL PASS | **PASS（CI + 本地已验）** | `F-11`/`F-23` 全部修复，新增 17 组加密/边界/WAL 绑定/64 GiB 界/CLI 测试全绿，且保持对 RC.3 既有 `BMENC1` 归档完全向后兼容。 |
| **G5. 生产持续灾备与 PITR** | FAIL（阻断） | **PASS（双机实机已验）** | `202.182.108.7 -> 45.76.194.175` 实测低流量真实持续 WAL RPO=`89s`（<=300s，零手动切换）、`scheduled-backup.sh` 9s 通过、`BMENC1` 篡改/重放负测拒止、跨机 AEAD PITR RTO=`34s`（`LIVE-PITR-KEEP=1`, `LIVE-PITR-MISTAKE=0`）、空机全量+R2 重建 DR RTO=`23s`；并已修复 `a30ae2d`/`d7057a6`/`c8995d3` 三处实机脚本 Bug。 |
| **G6. 不可变发布与供应链安全** | FAIL（阻断） | **CONDITIONAL（PR CI PASS，GHCR `OPS-006` 待公开/打 Tag 实测）** | `uv`/`postgres`/`redis`/`nginx` 已全锁定 `@sha256`；清理基础镜像冗余 `pip`/`setuptools`/`ensurepip` 后 Trivy `os,library` 0 HIGH/0 CRITICAL；`gitleaks` 0 leaks；待合入 `main`、将 GHCR Package 改为 Public 或配只读 PAT、打 `v1.0.0-rc.4` Tag 时执行 `OPS-006` 真实镜像升级/回滚。 |
| **G7. 公开 URL 与规范一致性** | FAIL（阻断） | **PASS（CI + 实机已验）** | `F-05` 严格按方案 A 恢复 `/nodes`、`/go/<slug>`、`/t/<id>`、`/u/<id>` 与权限感知 301 重定向；`F-20` + `ADR-025`（25 表 / 209 字段）全绿；已在 `202.182.108.7` 实机验证 200/301/404 与安全头。 |
| **G8. 测试证据链与浏览器回归** | FAIL | **PASS（CI + 双机实测 72/76）** | 入库 3 引擎 Playwright E2E + 18 张最新视觉截图全绿；`TEST-REGISTER.csv` 如实更新为 **72 PASS / 2 BLOCKED / 2 NOT_RUN / 0 FAIL**。 |

---

## 二、未验证 / 受限项汇总（禁止隐瞒）

| 类别 | 对应测试 ID | 当前状态 | 原因与解除条件 |
|---|---|---|---|
| 真实公网域名 + Cloudflare 边缘链 + Google OIDC / GitHub OAuth 真实回调 + SMTPS 真发信 | `OPS-001` | **`BLOCKED`（自签 HTTPS/安全头/Cookie/XFF 限流已 PASS）** | `202.182.108.7` 上 HTTPS/安全头/Cookie/301/404 与跨机伪造 `X-Forwarded-For` 第 31 次精确 `429` 已实测 PASS；余下需绑定公网测试域名与第三方 OAuth/SMTPS 凭据即可全过。 |
| 不可变 GHCR 镜像 `upgrade.sh` 升级、迁移快照校验与 `--rollback` 实测 | `OPS-006` | **`BLOCKED`** | GHCR Package 当前为 Private（VPS #2 匿名拉取报 `unauthorized`）且未打 `v1.0.0-rc.4` Tag；公开 Package（或提供 `read:packages` PAT）并在合入 `main` 打 Tag 后一键验证（本次空机恢复演练暂用同提交本地编译 `bytemoot:rc4-ui` 镜像）。 |
| R2 媒体桶与异地备份桶跨账号物理隔离 | `STORE-002` 附注 | **`PASS（附条件披露）** | 本轮临时测试因仅持 `bytemoot-backups` 访问密钥，媒体与备份暂共用 `bytemoot-backups` 桶（前缀与路径隔离，删单对象后 `copy_media_objects --apply` 字节 100% 重建）；P6 正式上线前必须在 Cloudflare R2 建立跨账号独立媒体桶与备份桶。 |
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

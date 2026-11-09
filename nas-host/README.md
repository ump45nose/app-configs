# NAS Host Settings (`nas`)

## 1. 当前现行配置与运维说明（2026-11 重装迁移后）

主机名已统一为 `nas`（局域网 IP `192.168.31.201`，Tailscale `nas.tail0292a9.ts.net`）。

### 目录与服务布局
- `/etc/compose/<group>/compose.yaml`：正式 Docker Compose 组定义（14 组，55 个容器）。
- `/var/lib/compose/<service>`：容器持久化状态与数据目录。
- `/srv/Library` 与 `/srv/Adult`：由 `data-arrays.service` 调用 `/usr/local/sbin/nas-data-arrays.sh`（本目录 `nas-data-arrays.sh`）组装 `md127` / `md0` 并激活 LVM 卷组挂载。
- `/usr/local/libexec/nas-container-boot.py`（本目录 `nas-container-boot.py`）与 `/etc/nas-recovery/container-order.txt`（本目录 `container-order.txt`）：由 `nas-container-boot.service` 在数据盘挂载后按序启动并核验 55 个容器就绪状态；日常巡检同时配合 `/home/yuwk/Developer/Repos/Personal/nas-cron-jobs/nas-container-boot/container-boot.py --check`。
- `/usr/local/libexec/nas-access-policy.py`（本目录 `nas-access-policy.py`）：由 `nas-access-policy.service` 维护 `nftables` 局域网与 Tailscale 访问控制。
- `/etc/systemd/system/cockpit.socket.d/listen.conf`：开启 `FreeBind=yes`，避免开机阶段局域网/Tailscale IP 尚未就绪时 `cockpit.socket` 绑定失败。
- `/etc/docker/daemon.json`：开启 `live-restore: true` 与全局默认 `json-file` 日志轮转（`max-size: 20m`, `max-file: 3`），各组 `compose.yaml` 同步声明显式日志上限与内存上限（`mem_limit`）。
- Watchtower（`/etc/compose/infra/env/watchtower.env`）：采用白名单模式（`WATCHTOWER_LABEL_ENABLE=true`），仅更新显式标注 `com.centurylinklabs.watchtower.enable=true` 的无状态容器，保护数据库、Immich 与本地构建镜像。

### 本地构建与恢复版镜像来源登记（禁止未核对前清理基础镜像）

| 容器 / 服务 | 当前镜像 Tag | 镜像 ID 摘要 | 所属 Compose 组 | 源码仓库 / 构建来源说明 |
|---|---|---|---|---|
| `postgresql` | `local/postgres:15-vectorchord` | `sha256:799a2195591a` | `infra` | 基于官方 `postgres:15`（需保留该基础镜像），注入 `vchord.so`、`vector.so`、`vectors.so` 扩展 |
| `minio` | `local/minio:RELEASE.2025-09-06T17-38-46Z` | `sha256:2c0fea3c11a6` | `infra` | 官方 MinIO 指定版本本地重打标签保存 |
| `subboost-app-1` | `local/subboost:2.8.1-phone-stash-v1` | `sha256:2e187540637a` | `infra` | `/home/yuwk/Developer/Repos/Personal/app-configs/subboost/Dockerfile`（`build.sh`） |
| `usage-monitor-mcp-app-1` | `local/usage-monitor-mcp:oauth-reliability-0.1.8` | `sha256:f64c0cf52d16` | `mcp` | `/home/yuwk/Developer/Repos/Personal/nook/personal-data/usage/Dockerfile`（经 `mcp-platform` 构建） |
| `mcp-platform-email-mcp-1` | `local/email-mcp:oauth-reliability-0.1.8` | `sha256:f87c9f0194d1` | `mcp` | `/home/yuwk/Developer/Repos/Personal/mcp-platform/integrations/email-mcp/mcp.app.yaml` |
| `mcp-platform-media-download-gateway-1` | `local/mcp-platform-media-download-gateway:oauth-reliability-0.1.8` | `sha256:2dd96e1fa14f` | `mcp` | `/home/yuwk/Developer/Repos/Personal/mcp-platform/integrations/media-download-mcp/Dockerfile` |
| `token-monitor-hub` | `local/token-monitor-hub:recovery-c83ac3c6` | `sha256:b1a0a11b49a1` | `mcp` | `/home/yuwk/Developer/Repos/Personal/token-monitor`（配合 `app-configs/token-monitor`） |
| `personal-records` | `local/personal-records:oauth-reliability-0.1.8` | `sha256:0e68a33d0f02` | `mcp` | `/home/yuwk/Developer/Repos/Personal/nook/personal-data/records/mcp.app.yaml` |
| `personal-crm` | `local/personal-crm:recovery-0.3.0-platform-0.1.8` | `sha256:23e02bbeeb5a` | `personal-crm` | `/home/yuwk/Developer/Repos/Personal/nook/personal-data/crm/Dockerfile` |
| `hub-api` | `local/hub-api:14c08ad` | `sha256:93f9446c920a` | `hub` | `/home/yuwk/Developer/Repos/Personal/nook/services/hub-api/Dockerfile` |
| `bot-gateway` | `local/bot-gateway:group-picker-20261108` | `sha256:c279fda731d6` | `automation` | `/home/yuwk/Developer/Repos/Personal/bot-gateway/Dockerfile` |
| `favsync-favsync-api-1` | `local/favsync:bot-gateway-20261105` | `sha256:fce8ec00dcec` | `automation` | `/home/yuwk/Developer/Repos/Personal/favsync/Dockerfile` |
| `emby-theme-worker` | `local/emby-theme-worker:0.3.0` | `sha256:7b1d27e2e743` | `media` | `/home/yuwk/Developer/Repos/Personal/media-automation/apps/emby-theme-worker/Dockerfile` |
| `media-automation-media-search-1` | `local/media-search:recovery-0.1.2-server-login` | `sha256:8d1a2ba54868` | `media` | `/home/yuwk/Developer/Repos/Personal/media-automation/apps/media-search/Dockerfile` |
| `face-baseline` | `local/face-baseline:1.4.1` | `sha256:0eb504b57186` | `utilities` | `/home/yuwk/Developer/Repos/Personal/face-baseline/Dockerfile` |
| `ilab-conjure` | `local/ilab-conjure:1.1.0-recovery` | `sha256:632cf6f95f05` | `ai` | 本地恢复版 Python WebUI 镜像（运行数据在 `/var/lib/compose/ilab-conjure/data`） |
| `mcphub` | `samanhappy/mcphub:restore` | `sha256:79ae0a646f1c` | `mcphub` | 基于上游 `samanhappy/mcphub` 的恢复保留镜像 |

---

## 2. 迁移前历史记录归档（仅供参考，勿作为现行操作依据）

`99-tailscale-forwarding.conf` is installed as
`/etc/sysctl.d/99-tailscale-forwarding.conf`. It makes the existing Tailscale
subnet router's forwarding settings persistent. The existing native IPv6
disable policy and the advertised `192.168.31.0/24` route remain in place.

The NAS has no UPS. On 2026-10-13, the unused NUT server and monitor were
disabled and `/etc/nut/nut.conf` was changed from `MODE=netserver` to
`MODE=none`. Device definitions, identities and credentials were retained.
Configuring a UPS later requires selecting its actual device or network
server, setting the appropriate mode and enabling the corresponding units.

Private repair backups are kept in
`/home/yuwk/.local/state/incident-diagnostics/2026-10-13/repairs`.

`shellcrash-journal.conf` is installed as
`/etc/systemd/system/shellcrash.service.d/20-journal.conf`. ShellCrash emits
warnings to the existing bounded persistent journal rather than discarding
stdout. Its local YAML keeps `log-level: warning`; request-by-request traffic
logging is not enabled. The existing root service identity, resolver,
proxy selection and routing are retained.

Docker's resolver forwards to the host ShellCrash listener first, then the
existing two public resolvers. No resolver loop was found. The historical
1024-query backlog has not recurred after reboot; its original request source
is still unknown. Enabling warning logs exposed current failures forwarding
UDP queries to `1.1.1.1:53` and `8.8.8.8:53` through the selected VLESS node.
`shellcrash-dns.cfg` switches those two external DNS upstreams to the same
providers' HTTPS endpoints. Domestic/bootstrap resolvers, DNS routing and
the existing ECS parameters remain unchanged. Merge only `dns_fallback` into
the private ShellCrash config, regenerate or reload the effective config,
and keep node credentials out of this repository. No Docker daemon or
unrelated container restart is needed.

DNS-over-HTTPS and its proxy routing are described in the
[Mihomo DNS documentation](https://wiki.metacubex.one/config/dns/).

Forwarding settings follow the
[Tailscale subnet-router documentation](https://tailscale.com/docs/features/subnet-routers#enable-ip-forwarding).

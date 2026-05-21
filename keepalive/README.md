# Oracle VPS Keepalive

一个适用于 Oracle ARM64 VPS 的轻量 Docker 保活容器。当前默认值按 **2 核 / 12GiB 内存** 的 Oracle ARM 实例配置。

它通过多个独立 worker 周期性产生低强度活动：

- CPU worker: 按配置的占空比执行 `md5` 计算。
- Memory worker: 按配置分配内存，并触碰内存页，让 RSS 接近目标值。
- Network worker: 定时执行轻量 HTTP 请求，不依赖登录、不模拟视频播放。
- Download worker: 可选启用，按配置下载指定大小的数据并丢弃，不写入磁盘。

默认配置：

- CPU 上限: `0.4` 核，约等于 2 核机器总 CPU 的 20%。
- CPU worker 目标: `40%` 单线程占空比，约等于 `0.4` 核。
- 内存上限: `3072m`，给目标内存留出运行余量。
- 内存目标: `2458MiB`，约等于 12GiB 的 20%。
- 网络请求间隔: `7200` 秒，带 `300` 秒随机抖动。
- 下载 worker 默认关闭，需要你配置下载地址、单次下载量和限速。
- Docker 日志轮转: 单文件 `10m`，保留 `3` 个文件。

## 快速启动

```bash
docker compose up -d --build
```

查看日志：

```bash
docker compose logs --tail 50 oracle-keepalive
```

查看资源占用：

```bash
docker stats --no-stream oracle-keepalive
```

停止并清理容器：

```bash
docker compose down
```

## 配置

可以复制示例配置后再启动：

```bash
cp .env.example .env
docker compose up -d --build
```

常用变量：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `KEEPALIVE_CPUS` | `0.4` | Docker CPU 上限。2 核机器上 `0.4` 约等于总 CPU 的 20%。 |
| `KEEPALIVE_MEMORY_LIMIT` | `3072m` | Docker 内存上限，给 `2458MiB` 目标值留出余量。 |
| `KEEPALIVE_LOG_MAX_SIZE` | `10m` | Docker stdout 日志单文件最大大小。 |
| `KEEPALIVE_LOG_MAX_FILE` | `3` | Docker stdout 日志保留文件数。 |
| `CPU_TARGET_PERCENT` | `40` | CPU worker 的单线程忙碌占空比，`40` 约等于 `0.4` 核。 |
| `CPU_PERIOD_SECONDS` | `1` | CPU worker 的计算周期。 |
| `MEMORY_TARGET_PERCENT` | `20` | 未设置 `MEMORY_TARGET_MB` 时，按容器内存上限计算目标内存。 |
| `MEMORY_TARGET_MB` | `2458` | 显式内存目标，单位 MiB；大于 0 时优先于百分比。 |
| `MEMORY_FALLBACK_LIMIT_MB` | `3072` | 无法读取 cgroup 内存限制时使用的回退上限。 |
| `MEMORY_REFRESH_SECONDS` | `30` | 内存页刷新间隔。 |
| `NETWORK_INTERVAL_SECONDS` | `7200` | 网络请求基础间隔。 |
| `NETWORK_JITTER_SECONDS` | `300` | 网络请求随机抖动范围，避免固定时间点请求。 |
| `NETWORK_TIMEOUT_SECONDS` | `15` | 单次 HTTP 请求超时。 |
| `NETWORK_METHOD` | `GET` | HTTP 方法，支持 `GET` 或 `HEAD`。 |
| `NETWORK_URLS` | Cloudflare/gstatic 轻量地址 | 逗号分隔的请求地址列表。 |
| `DOWNLOAD_ENABLED` | `false` | 是否启用下载 worker。 |
| `DOWNLOAD_URLS` | 空 | 逗号分隔的下载地址列表，建议使用自己的对象存储或被允许的测试地址。 |
| `DOWNLOAD_INTERVAL_SECONDS` | `7200` | 下载任务基础间隔。 |
| `DOWNLOAD_JITTER_SECONDS` | `300` | 下载任务随机抖动范围。 |
| `DOWNLOAD_BYTES_MB` | `0` | 单次最多下载多少 MiB，`0` 表示不下载。 |
| `DOWNLOAD_RATE_LIMIT_MBPS` | `0` | 下载限速，单位 Mbps，`0` 表示不限速。 |
| `DOWNLOAD_TIMEOUT_SECONDS` | `300` | 单次下载超时。 |
| `LOG_INTERVAL_SECONDS` | `60` | 状态日志输出间隔。 |
| `LOG_LEVEL` | `INFO` | 日志级别。 |

## ARM64 构建

在 Oracle ARM64 VPS 上直接运行：

```bash
docker compose build
```

如果需要显式指定平台：

```bash
docker buildx build --platform linux/arm64 -t oracle-keepalive:local .
```

## docker run 可选用法

不使用 compose 时，可以直接运行：

```bash
docker buildx build --platform linux/arm64 -t oracle-keepalive:local .

docker run -d \
  --name oracle-keepalive \
  --restart unless-stopped \
  --cpus=0.4 \
  --memory=3072m \
  -e CPU_TARGET_PERCENT=40 \
  -e MEMORY_TARGET_MB=2458 \
  -e NETWORK_INTERVAL_SECONDS=7200 \
  -e DOWNLOAD_ENABLED=false \
  oracle-keepalive:local
```

## CPU 和内存限制说明

Docker 的 `cpus` 和 `mem_limit` 是上限，不会让容器自动占满这些资源。实际占用由容器内程序决定。

本项目同时提供两层控制：

- Docker 层：`KEEPALIVE_CPUS` 和 `KEEPALIVE_MEMORY_LIMIT` 负责设置硬上限。
- Docker 层日志：`KEEPALIVE_LOG_MAX_SIZE` 和 `KEEPALIVE_LOG_MAX_FILE` 负责轮转 stdout 日志。
- 程序层：`CPU_TARGET_PERCENT` 和 `MEMORY_TARGET_MB` / `MEMORY_TARGET_PERCENT` 负责产生目标强度的活动。

对于 2 核 / 12GiB 的机器：

- 20% 总 CPU 约等于 `0.4` 核，所以默认设置 `KEEPALIVE_CPUS=0.4`。
- CPU worker 是单线程，占空比 `40%` 约等于 `0.4` 核，所以默认设置 `CPU_TARGET_PERCENT=40`。
- 20% 内存约等于 `2458MiB`，所以默认设置 `MEMORY_TARGET_MB=2458`。
- `KEEPALIVE_MEMORY_LIMIT=3072m` 只是容器内存上限，用来给 Python 运行时和系统开销留余量。
- `KEEPALIVE_LOG_MAX_SIZE=10m` 和 `KEEPALIVE_LOG_MAX_FILE=3` 可以防止长期运行时 Docker 日志无限增长。

## 下载带宽配置

轻量 HTTP 请求只能证明网络可用，不能显著提高带宽利用率。如果需要产生更明显的下行流量，可以启用下载 worker。

下载 worker 不会保存文件。它从 `DOWNLOAD_URLS` 里随机选择一个地址，读取最多 `DOWNLOAD_BYTES_MB` MiB 数据后丢弃，并按 `DOWNLOAD_RATE_LIMIT_MBPS` 做限速。

示例：

```env
DOWNLOAD_ENABLED=true
DOWNLOAD_URLS=https://your-object-storage.example.com/test-1024m.bin
DOWNLOAD_INTERVAL_SECONDS=7200
DOWNLOAD_JITTER_SECONDS=300
DOWNLOAD_BYTES_MB=1024
DOWNLOAD_RATE_LIMIT_MBPS=50
DOWNLOAD_TIMEOUT_SECONDS=600
```

粗略换算：

- 每次下载量 MiB = `DOWNLOAD_BYTES_MB`。
- 平均下行 Mbps 约等于 `DOWNLOAD_BYTES_MB * 8.39 / DOWNLOAD_INTERVAL_SECONDS`。
- 如果你把 `DOWNLOAD_RATE_LIMIT_MBPS` 设置得很低，单次下载会被拉长；如果设置为 `0`，会尽量跑满实际可用下行。

不要默认把下载 worker 设成高带宽持续运行。以 2Gbps 网络为例，20% 是 400Mbps，持续跑一天约等于 4TB 以上流量，容易造成成本、风控或服务端压力问题。更合理的做法是先在 OCI 指标里观察真实网络利用率，再逐步调整下载量和频率。

## 注意事项

- 请确认资源占用策略符合云厂商规则和你自己的使用场景。
- 默认网络请求保持轻量，不包含账号、Cookie、代理、YouTube 自动播放或绕过风控逻辑。
- 下载 worker 应使用你有权使用的下载地址，不要长期高频消耗公共测速或第三方站点带宽。
- 如果你改成其他配置，优先调整 `.env`，不要直接改 `docker-compose.yml`。
- 如果你觉得日志还是多，可以把 `LOG_LEVEL` 调到 `WARNING`，或者把 `LOG_INTERVAL_SECONDS` 调大。

## 验证命令

```bash
docker compose config
docker compose build
docker compose up -d
docker compose logs --tail 50 oracle-keepalive
docker stats --no-stream oracle-keepalive
docker compose down
```

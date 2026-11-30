# Rollout 记录与人工审阅

GPU 作业结束前由 `review.report` 根据 scheduler 的终态、receipt、原始 stream、Actor 秒数和保存的工作区写出 `results/report.json`。正常完成、Actor 失败及用满时限的任务保留各自状态。每次尝试的用量优先读取 Claude Code 最终 usage，超时时按消息 ID 汇总已观测的增量。Actor 秒数与整个 worker 运行时间可在每次 attempt 中分别查看。

从仓库根目录执行以下命令可单独导出既有结果。也可使用统一入口的 `review` 命令读取站点配置。截图在 CPU 容器中运行，可使用站点的 Docker 或 Podman 二进制。Podman 的本地存储目录可由 `--podman-dir` 传入。未预载镜像时传 `--image-archive` 指向镜像归档。

```bash
python3.11 -m review.export --results /path/to/results --inputs /path/to/prepared \
  --model Qwen3.8-27B --output /path/to/review \
  --capture --image localhost/vision2web-sandbox:arm64
```

| 输出 | 内容 |
| --- | --- |
| `review-by-task/<id>.html` | 可直接用 Chromium 打开的离线文件，支持逐文件和整题 ZIP 下载 |
| `review-evidence/<id>/<attempt>/activity.json` | 带原始行号的工具调用、返回错误、能力说明读取、脚本调用、辅助命令与外网证据 |
| `report.json`、`statistics.json`、`activity.json` | 导出任务的运行状态、时间、token、工具计数与逐题证据 |
| `review-captures/<id>/` | 审阅容器启动记录、三视口 Chromium 整页图、浏览器诊断与部署来源 |

「三视口对照」左边显示冻结题图，右边显示保存后的工作区重新部署所得的截图。审阅程序在离线容器内启动 `start.sh`，分别记录后台服务和持续占用前台的启动脚本。启动失败而有静态入口时会另起文件服务器并显示“静态预览”，同时保存原启动错误。三种视口依次为 1920×1080、1024×768、375×812。截图高度为完整文档高度。Actor 自己在执行中保存的图像可在「产物图片」查看。

「执行轨迹」包括主会话、子会话和原始流式 JSONL。整题 ZIP 包含 `input/` 的冻结输入、`workspace/` 的生成站点、各次 `attempts/` 的 stream、native trace、receipt、临时文件与文件历史，以及 `review/` 的统计和截图。保存的符号链接只记录链接本身。

WebUniverse 作业使用 Podman 时，旁路记录器会在容器的网络命名空间内记录 DNS 与 80/443 端口的连接元数据。审阅中分列工具记录里的 URL/搜索请求、DNS 查询和公网 TCP 握手，并在可定位首条 Actor 事件时标明预安装阶段的观测。HTTPS 路径与工具返回来自轨迹。每次尝试的 `external-network.log` 和 `listening_observed` 可用于核对观测是否实际启动。容器刚启动时与监听器附着之间存在短暂空窗。

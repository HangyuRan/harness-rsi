# 本次整理的验证记录

验证日期为 2026-11-30。所有检查在 CPU 节点完成。下面区分真实组件执行、本地替身及本次交付的验证边界。

| 检查 | 证据 |
|---|---|
| Prompt、Schema 和任务顺序 | 与已有实跑 Prompt、上游官方 L1 Prompt、原始 Contract Schema 和 128 题 ID 文件做逐字节比较。前两批分别与 preliminary Round 1、Round 2 名单一致，全部 9 批无重叠。 |
| 真实数据映射 | 统一 `prepare --batch 1` 从现有 `rsi-base.tar` 成功准备首批 8 题。官方 L1 的 saskatoon 也通过准备入口，含 desktop、tablet、mobile、resources 和原 workflow。 |
| Actor 环境 | 在实际镜像中，对同一题分别运行无 H 和挂载 preliminary Bootstrap H 的 preflight。耗时 5.493 秒和 3.914 秒，均使用默认 Python，Pillow 13.0.0、NumPy 2.4.6。 |
| Task Clock | 实际 Claude Code 连接本地脚本化 SSE 响应。首请求带用户级运行说明，Read 读出时钟，Bash 执行余时计算。20 秒预算下 Actor 计时 20.098 秒，测试容器随后移除。 |
| 调度和作业保留 | 使用本地进程替身验证 11 个任务按 4 个槽位轮转、依赖错误保留作业与指定重试、子进程退出后主进程等待修复、作业报告成功后释放。模拟的 sbatch 在等待结束前写入 Job ID，退出码传递到控制器。 |
| Bootstrap 隔离及 H 验证 | 八个本地合成任务经现有 staging 打包。独立容器中验证 Codex CLI 0.172.0、空 HOME、专用 CODEX_HOME 和只读输入。实际 `bootstrap-validate` 和独立验证入口均在 Actor 镜像中通过 preflight 和 fixture 脚本。标准 tier 的转发协议通过本地 HTTP 替身验证。修改已验证的 H 后，旧验证记录无法放行新 H。 |
| L1 评测组件 | 通过只读检查和本地固定分数样例验证官方分析器与显式名单汇总。合成三题中一题得 75、一题有目录但无交付、一题没有工作区，原生分析集包含两个任务，固定名单汇总为 25/100。 |
| 离线审阅 | 在真实 Podman 容器部署本地 fixture，用 Chromium 生成三视口页面截图。第二个 Chromium 通过 file:// 打开 HTML，浏览视口、轨迹、网络页签并下载 ZIP。另一个 fixture 故意以 19 退出，报告保留退出原因并正确标记静态预览。历史第二轮抽取一题，Token 汇总及 200 个工具调用与旧报告一致。 |
| 统一入口 | 执行配置加载、各入口命令预览、任务顺序、阶段门槛、凭据分流和命令快照的测试。正式序列在 Round 1 失败、缺少终态报告或最终 H 缺少匹配验证时不能进入后续阶段。 |

GPU 运行、正式 Qwen rollout、外部裁判请求和正式 Proposer 推理均留待审阅后运行。节点镜像归档是重现实验环境的首选。仓库提供了镜像构建源、实测版本清单及两个 Python 环境的版本参考。从新的 Debian 或软件包源重新构建可能得到不同的未固定间接依赖。

从仓库根目录可重复执行下列轻量检查。组件的 Task Clock 集成测试需要实际镜像，使用方法见 [Actor 文档](actor/README.md)。

```bash
./rsi config
./rsi --dry-run sequence
python3.11 -m unittest discover -s tests
python3.11 -m unittest discover -s actor/local_qwen38/portable_l1/tests -p test_scheduler.py
```

## 正式实验前的三项回归验证

2026-11-30，在两个全新的 CPU Podman 容器中使用实际 Actor 镜像，挂载同一份含两个脚本的合成 H。两个 fixture 均经真实 dependency preflight，均以 0 退出。用合成的 Proposer 完成收据调用正式入口使用的 `verified_library`，结果如下。

| 实际执行的脚本 | 已验证 / 应验证 | Round 2 判定 |
|---|---:|---|
| 读取 Task Clock 的 `inspect-clock/scripts/probe.py` | 1 / 2 | 阻止，`untested_scripts` 列出 `materialize-output/scripts/transform.py` |
| 读取 Task Clock，并运行 `transform.py`，将输出与期望文件逐字节比较 | 2 / 2 | 放行，两个脚本分别关联本次成功验证记录 |

两个 fixture 都在容器内读取了 `/workspace/.runtime/task_clock.json`。时钟在 preflight 结束后分别 0.090 秒和 0.042 秒启动。两次读取均早于截止时间，`deadline_timestamp - start_timestamp` 都等于 `time_budget_seconds` 的 20 秒。另一项本地 shell 测试验证长于 fixture 预算的命令在公布的截止时间被终止。

覆盖率测试还验证了同一版本 H 可以合并多次成功 fixture 的证据。旧版本的记录、单纯读取或导入脚本、子进程执行失败后被 shell 忽略，以及最终失败的 fixture 均不贡献成功覆盖。纯文档 Capability 只需通过依赖预检。

重试测试使用真实 Claude Code 适配器和本地容器命令替身，强制终止 Worker 进程组。进程退出码为 -9，未产生最终计时文件。宿主时钟记录的 Actor 区间上界为 0.219 秒，Worker 总耗时为 0.946 秒，10 秒预算的下一次尝试获得 9 秒。另测 supervisor 恢复时已消耗 7199.25 / 7200 秒，自动和人工重试均未启动 Worker。启动前中断、旧记录中可识别的预检耗时，以及存活 Worker 持锁期间阻止重复派发，均通过回归。

三个测试目录共 19 项通过（控制器与时钟 7 项、Proposer 验证 4 项、Actor 调度及评测汇总 8 项）。从仓库根目录使用以下命令复查，最后一条使用已安装 benchmark 依赖的 Python。

```bash
python3.11 -m unittest discover -s tests
python3.11 -m unittest discover -s proposer/tests
"${BENCHMARK_PYTHON}" -m unittest discover -s actor/local_qwen38/portable_l1/tests
```

## Evolution 工作区与版本交接

2026-12-01，控制器与时钟测试 10 项、Proposer 与经验打包测试 10 项通过。测试使用本地小样例，覆盖不同规模的批次、E1/E2 历史经验累积、相对索引、复用归档、当前 H 来自本轮 Actor 快照，以及缺失记录或错误版本被拒绝。

Runner 测试检查了准备模式无须凭据、可编辑 H 与输入相互独立、冻结 Prompt 和配置在启动时复用，以及 ValidationBridge 在 Evolution 模式下将完整输入和指定 H 交给验证容器。最终产物检查拒绝旧版本的执行记录和缺少脚本覆盖的 H。正式八题 Bootstrap 输入也通过了现有索引读取入口。

另在站点的 `localhost/vision2web-sandbox:arm64` 镜像内运行了一次 Evolution CPU fixture。预检与 fixture 的退出码均为 0。fixture 取得 60 秒 Task Clock，分别读取新经验与历史经验并计算出期望值 14 和 9，两处写入均返回 EROFS。验证目标为可编辑 H 中的脚本，两个样例的实际执行都有覆盖记录，未测脚本为 0。登录节点当时对部分 Lustre 路径的 statfs 请求无响应，这个合成测试采用节点本地的输入、相同源码和验证工具，省略了可选的共享 pip 下载缓存。

```bash
python3.11 -m unittest discover -s tests
python3.11 -m unittest discover -s proposer/tests
./rsi evolve --round 2 --dry-run
```

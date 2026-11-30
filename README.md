# Harness RSI

这个仓库把已运行过的 Vision2Web L1、WebUniverse-Env、Claude Code Actor 和独立 Codex Bootstrap Proposer 接到同一个入口。正式流程依次运行无 H 的 Round 1、根据该轮真实经验初始化 H0、挂载 H0 的 Round 2。两轮各 8 题。第二轮结束后导出两轮的逐题审阅文件。

```bash
./rsi config
./rsi --dry-run sequence
```

`config` 显示实际生效的协议和部署路径。`--dry-run` 只打印将调用的组件。所有入口都可从任意工作目录启动，公共选项 `--config`、`--site`、`--dry-run` 写在子命令前。完整文件清单见 [TREE.txt](TREE.txt)。

## 源码导览

| 目录或文件 | 职责 |
|---|---|
| [pipeline.py](pipeline.py)、[rsi](rsi) | 选择配置与任务，保存每次运行输入、命令和结果位置，等待 Slurm，按实验顺序交接 H0 |
| [configs/](configs/) | 研究协议、站点路径模板、100 道官方 L1 任务的完整名单 |
| [data/](data/) | 冻结的 128 题和顺序、官方三视口 workflow、WebUniverse 与官方 L1 数据准备 |
| [actor/vision2web/](actor/vision2web/) | 官方任务 Prompt、数据对象、推理及部署评测引擎、视觉裁判、原生分数分析 |
| [actor/local_qwen38/level1/](actor/local_qwen38/level1/) | 队列、分配及重试、已有 L1 名单、历史评测包装 |
| [actor/local_qwen38/portable_l1/](actor/local_qwen38/portable_l1/) | Dockerfile、依赖、vLLM、Slurm、单题容器、preflight、用户级说明和工作区采集 |
| [harness/](harness/) | Capability Contract Schema、用实际 Actor 镜像准备 H 并执行指定接口样例 |
| [proposer/](proposer/) | Bootstrap Prompt、原始经验打包、单独的 Codex 容器和 session、验证请求及结果归档 |
| [review/](review/) | 原始工具记录、能力与网络活动、用量、退出原因、部署截图、单题离线 HTML 与内嵌 ZIP |
| [tests/](tests/) | 不提交作业的统一入口回归测试。组件测试也随相应源码提供 |

## 配置与环境

研究参数以 [configs/experiment.json](configs/experiment.json) 为准。站点配置指定外部资源、Slurm 和运行输出。启动器优先取 `--site` 指定的文件，其次取研究配置旁的 `site.local.json`，最后取研究配置中的 `site`。两份配置中的相对路径各自相对于其所属 JSON 文件。当前工作区已配好 `configs/site.local.json`。新站点可从模板开始。

```bash
cp configs/site.example.json configs/site.local.json
./rsi --config configs/experiment.json config
```

编辑该站点文件中的 `paths`、`container` 和 `slurm`。输出目录须可由登录节点和计算节点共同读写。Podman 的 CPU 镜像存储使用节点本地目录，`{uid}` 在启动时展开。计算作业有独立的节点本地存储。GPU 节点需要对应 CUDA 驱动和 Slurm，启动器使用 Python 3.11，可通过 `RSI_PYTHON` 选择等价解释器。数据准备使用标准库。经验打包使用 rsync。当前 WebUniverse 网络观察依赖 rootless Podman、slirp4netns、nsenter 和 tcpdump。

| 外部资源 | 配置字段 / 约定 |
|---|---|
| Vision2Web 官方数据 | `paths.vision2web_dataset` 指向含 `webpage/<id>/` 的根目录 |
| 冻结 WebUniverse 数据 | `paths.webuniverse_source` 取现有 `rsi-base.tar` 或解包后的数据集根。根下含 `ids.txt`、`manifest.json`、`actor-inputs/<id>/{instruction.md,reference/,assets/}`。仓库内保存同序 128 个 ID |
| 模型与 Actor 镜像 | `paths.model_dir`、`paths.image_archive`、`container.image`。当前预构建镜像为 ARM64，新机器应选择兼容架构 |
| 运行环境 | `paths.benchmark_python`、`paths.vllm_python` 分别指向环境中的 Python。共享 pip 下载缓存由 `paths.pip_cache` 指定 |
| Proposer | `paths.codex_bin` 指向 Codex CLI 0.172.0 的独立可执行文件或 release bin 目录。独立 OpenAI API Key 通过 `BOOTSTRAP_OPENAI_API_KEY` 注入 |
| Actor 与裁判认证 | 本地 vLLM token 从 `paths.vllm_key_file` 读取。视觉裁判用 `V2W_VISUAL_API_KEY`，OpenAI 官方端点还可用 `OPENAI_API_KEY` |
| 运行产物 | `paths.output_root/<experiment>/`。每次正式实验选定一个 experiment 名称 |

当前站点可直接复用已准备的环境。在全新部署中，按所缺资源调用以下已有入口。下载的模型和官方数据修订号、上游代码版本及镜像版本见 [来源记录](actor/SOURCES.md)。WebUniverse 的冻结输入和独立 Codex CLI 由站点提供。

```bash
./rsi setup benchmark
./rsi setup vllm
./rsi setup model
./rsi setup data
./rsi setup image
```

## 当前实验参数

| 参数 | WebUniverse 正式前两轮 | 历史 Vision2Web L1 推理配置 |
|---|---|---|
| Actor | Claude Code 2.1.221，Qwen3.8-27B | 同左 |
| 模型服务 | 4 卡，4 个 vLLM 服务，TP=1 | 同左 |
| 实际 Actor 并发 | 每卡 2 个，共 8 个 | 每卡 3 个，共 12 个 |
| 服务请求上限 | `max_num_seqs=4`，起始端口 31000 | 同左 |
| 预算 | 每题 7200 秒，Slurm 9000 秒 | 每题 7200 秒，Slurm 18000 秒 |
| 推理参数 | BF16，模型长度 262144，Claude 上下文 200000，输出上限 64000，Claude high → Qwen xhigh，显存比例 0.88 | 同左 |
| 任务与 H | 冻结顺序分为 8、8、其余七批各 16。第一轮无 H，第二轮使用本次 Bootstrap H0 | 默认复现历史 inference_20。可指定 H 或无 H |

L1 的默认名单是历史实跑的 20 题。全量实验可在一份研究配置中将 `vision2web.tasks` 指向 [100 题名单](configs/tasks/vision2web-l1-100.txt)，并使用新的实验名。历史 50 题划分保留在 [level1/](actor/local_qwen38/level1/)。每次评测均以对应推理实际使用的同一名单为准。

Proposer 使用 `gpt-6.2-sol`、high reasoning、标准服务层、CPU 和 7200 秒预算。Codex 通过 Responses API 使用线上字段 `service_tier=default`。运行器先检查该模型和独立 key，再启动新的 `codex exec`。近程转发器的设置和完整命令保存在该次实验目录。

## 运行命令

以下命令使用当前选中的配置。独立 stage 可分别调用，也可由最后一条命令串联。Actor 命令使用 `sbatch --wait`，建议在可持续运行的 CPU 登录会话执行。

| 目的 | 命令 |
|---|---|
| 准备官方 L1 或 WebUniverse 第一批输入 | `./rsi prepare --vision2web` 或 `./rsi prepare --batch 1` |
| L1 推理 | `./rsi vision2web`，也可附加 `--h /path/to/H` |
| 官方 L1 评测 | `./rsi evaluate --profile official --check` 检查输入。`./rsi evaluate --profile official` 实际评分 |
| 复现历史替换裁判 | `./rsi evaluate --profile historical` |
| 第一轮 WebUniverse | `./rsi round --batch 1` |
| 从第一轮原始经验进行 Bootstrap | `./rsi bootstrap` |
| 使用已有的独立经验包 | `./rsi bootstrap --inputs /path/to/staged-inputs` |
| 使用本次 Bootstrap H0 运行第二轮 | `./rsi round --batch 2` |
| 指定更后批次及 H | `./rsi round --batch 3 --h /path/to/H`，或显式传 `--no-h` |
| 在实际 Actor 镜像验证依赖 | `./rsi validate-h --h /path/to/H --output /path/to/new-check` |
| 同一容器内实际运行接口样例 | `./rsi validate-h --h /path/to/H --fixture /path/to/fixtures --script check.sh --output /path/to/new-check` |
| 逐题离线审阅 | `./rsi review --batch 1`、`./rsi review --batch 2` 或 `./rsi review --vision2web` |
| 顺序执行正式前三个阶段 | `./rsi sequence` |

`sequence` 等待第一轮任务结束且原始产物已落盘，再提供八道题的原始经验给 Proposer。只有完成回执、生成的 H0、报告以及与最终 H0 对应的验证记录均存在，才进入第二轮。默认在第二轮后导出两轮 HTML，见 `review.after_sequence`。在其他批次上实验由调用方指定 H。WebUniverse 演化数据只用于开发和经验采集，官方裁判入口仅接受 Vision2Web 结果。

## Actor、H 与运行生命周期

每题单独准备工作区。WebUniverse 的三张参考图映射为 `prototypes/{desktop,tablet,mobile}.jpg`，原始素材映射为 `resources/`，原始数据集题面保存在 `datasets/task-inputs/<id>/` 供审阅。Actor 统一接收官方 `WEBPAGE_PROMPT`。 [原文](actor/vision2web/inference/prompts.py)

```text
H/
├── orchestrator.md
└── capabilities/<name>/
    ├── SKILL.md
    ├── contract.json
    └── scripts/          # 有可执行程序时使用
```

运行器保存本次使用的 H 副本，按 `orchestrator.md → /workspace/CLAUDE.md`、`capabilities/ → /workspace/.claude/skills/` 只读挂载。容器默认 Python 在 180 秒的 preflight 内准备所有 contract 声明的包、Pillow 和 NumPy，并检查所需命令。无 H 模式准备基础视觉库。两种模式均遵守同一用户级运行说明。Actor 启动时写入 `/workspace/.runtime/task_clock.json`，包含 Unix 秒 `start_timestamp`、`deadline_timestamp` 和 `time_budget_seconds`。重试时使用当前剩余预算。 [Contract Schema](harness/contract.schema.json) · [用户级说明](actor/local_qwen38/portable_l1/runtime-claude.md)

每个服务先分配相邻的两道 WebUniverse 题。任务多于并发槽位时继续按顺序轮转。Slurm 作业等待正常退出或用尽预算的任务落盘。缺少交付脚本的正常退出会记录为交付失败。服务、依赖或基础设施异常留在现有 allocation 中处理。需人工介入时，按 `results/_control/` 日志所示修复并触发相应重试。Slurm 的 wall time 仍是硬上限，较大批次的总耗时可能跨 allocation。再次运行同一入口会复用已有状态、归档此前尝试。详见 [Actor 运行说明](actor/README.md)。

## Proposer 隔离与输出

Proposer 使用独立容器、空的 HOME、独立 CODEX_HOME 和新 session。只读输入包含八题的题面、参考图、资源、每次尝试的 Actor 原始流与原生会话、工具返回、产物、Schema、验证工具使用方式和 Task Clock 接口说明。开发者会话及此前设计的 H 不作为输入。模型回答、工具逻辑和能力数量由该次 Proposer 决定。 [Bootstrap Prompt](proposer/bootstrap_prompt.md) · [输入接口](proposer/inputs.md)

Proposer 可通过 `bootstrap-validate` 将自己编写的 fixture 送入新的 Actor 验证容器，复用单题 preflight 后执行。实际测试覆盖哪些入口和样例，请结合该次报告及 `validation/` 下的日志判断。费用仅在 API 返回时记录。

## 文件审阅与评测

设 `R = paths.output_root/<experiment>`。配置快照和命令都保存在仓库外的这次运行目录。

| 产物 | 相对于 R 的位置 |
|---|---|
| 已解析站点参数、实验协议、冻结顺序、源码提交 | `site.json`、`experiment.json`、`evolution-order.txt`、`source-revision.txt` |
| 实际启动过的本地命令、工作目录、退出码、UTC 起止时间 | 各阶段的 `commands/*.json` |
| 单轮任务列表、Actor 配置、实际 Prompt、用户级说明与 H 来源 | `round-NN/{tasks.txt,actor.json,actor-prompt.txt,runtime-claude.md,site.env,h-source.json}`，有 H 时附 `h-used/` |
| Slurm 命令、Job ID、调度状态 | `round-NN/results/_control/{submission.sh,slurm-job-id,state.json}`。进度见 `results/progress.json` |
| 原始 Actor 流、stderr、native JSONL、工具返回、/tmp、文件改动历史、preflight、收据 | `round-NN/results/_control/attempts/<id>/<attempt>/` |
| 最终网页和工作区 | `round-NN/results/webpage/claude_code/<model>/<id>/` |
| 逐题状态、用量与耗时 | `round-NN/results/report.json`。审阅导出的行为与网络证据在 `round-NN/review/` |
| 离线 HTML 与三视口截图 | `round-NN/review/review-by-task/<id>.html`、`round-NN/review/review-captures/<id>/` |
| Bootstrap 输入、轨迹和配置 | `bootstrap/inputs/`、`bootstrap/run/{bootstrap_prompt.md,config.json,trajectory.jsonl,native-session/,run-result.json}` |
| 新 H0、报告与验证记录 | `bootstrap/run/workspace/{H0/,bootstrap_report.md}`、`bootstrap/run/validation/` |
| 官方数据推理与评测 | `vision2web-l1/results/`、`vision2web-l1/evaluation-<profile>/` |

每个 HTML 可单独拷到本机打开，包含题面、参考图、轨迹、产物和可下载的逐题 ZIP。审阅截图在独立容器中运行交付的 `start.sh` 并访问 localhost，视口为 1920×1080、1024×768 和 375×812。页面分别标明重新部署的截图、静态预览和 Actor 自制截图。外部网络报告把工具参数中的 URL、DNS 查询和观察到的连接分开记录，HTTPS 流量通常只能确认目标，不能据此恢复完整浏览路径。

官方配置使用源项目的 Gemini 视觉裁判、三视口工作流和原生分析器。历史配置使用 GPT Responses 裁判，结果写入不同目录。评测保存原生 `upstream-analysis.json`，并额外保存按指定名单统计的 `summary.json`。这两种汇总在整个工作区缺失时可能有不同的分母。API 或截图缺失会记录在评测结果里。 [评测口径](actor/SOURCES.md)

## 验证与发布

```bash
python3.11 -m unittest discover -s tests
./rsi --dry-run sequence
```

这次整理的 CPU 验证和适用范围见 [验证记录](VALIDATION.md)。原有项目、数据与本仓代码的来源及许可信息见 [THIRD_PARTY.md](THIRD_PARTY.md)。当前交付范围截至 Round 2。Evolution、候选选择和新奖励评估方法由后续研究决定。

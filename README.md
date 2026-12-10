# Harness RSI

这个仓库提供 Vision2Web L1、WebUniverse-Env、Claude Code Actor 以及独立 Codex Proposer 的实验入口。`sequence` 依次运行无 H 的 Round 1、Bootstrap 和使用 H0 的 Round 2，并导出两轮的逐题审阅文件。从 Round 2 起，可单独调用 `evolve`，用本轮实际挂载的 H、本轮经验和历史正式经验生成下一版 H。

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
| [actor/local_qwen38/portable_l1/](actor/local_qwen38/portable_l1/) | Dockerfile、依赖、vLLM、Slurm、单题容器、preflight 和工作区采集 |
| [harness/](harness/) | Capability Contract Schema、用实际 Actor 镜像准备 H 并执行指定接口样例 |
| [proposer/](proposer/) | Bootstrap 和 Evolution 的固定 Prompt、完整经验与历史索引、独立 Codex Runner、验证请求及产物归档 |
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
| 任务与 H | 前四轮各 8 题，后六轮各 16 题。第一轮无 H，第二轮使用本次 Bootstrap H0 | 默认复现历史 inference_20。可指定 H 或无 H |

默认实验 `formal-v2` 在 `configs/experiment.json` 中直接定义十轮批次，按冻结顺序覆盖 128 题。第 3、4 轮分别取第 17–24 题和第 25–32 题。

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
| 评测正式 WebUniverse 批次 | `./rsi evaluate --batch 1` |
| 同批次重跑新 H 并评测 | `./rsi round --batch 1 --h /path/to/H --tag h1 && ./rsi evaluate --batch 1 --tag h1` |
| 第一轮 WebUniverse | `./rsi round --batch 1` |
| 从第一轮原始经验进行 Bootstrap | `./rsi bootstrap` |
| 使用已有的独立经验包 | `./rsi bootstrap --inputs /path/to/staged-inputs` |
| 使用本次 Bootstrap H0 运行第二轮 | `./rsi round --batch 2` |
| 指定更后批次及 H | `./rsi round --batch 3 --h /path/to/H`，或显式传 `--no-h` |
| 在实际 Actor 镜像验证依赖 | `./rsi validate-h --h /path/to/H --output /path/to/new-check` |
| 同一容器内实际运行接口样例 | `./rsi validate-h --h /path/to/H --fixture /path/to/fixtures --script check.sh --output /path/to/new-check` |
| 逐题离线审阅 | `./rsi review --batch 1`、`./rsi review --batch 2` 或 `./rsi review --vision2web` |
| 顺序执行正式前三个阶段 | `./rsi sequence` |
| 预览 Evolution 命令和数据来源 | `./rsi --dry-run evolve --round 2` |
| 准备首次 Evolution 的真实输入、工作区和启动记录 | `./rsi evolve --round 2 --prepare-only` |
| 审阅通过后启动独立 Evolution Proposer | `./rsi evolve --round 2` |
| 后续 Actor 使用上一轮已验证的 Evolution 输出 | `./rsi round --batch 3 --h @evolution` |

`sequence` 等待第一轮任务结束且原始产物已落盘，再提供八道题的原始经验给 Proposer。只有完成回执、生成的 H0、报告以及与最终 H0 对应的验证记录均存在，才进入第二轮。默认在第二轮后导出两轮 HTML，见 `review.after_sequence`。在其他批次上实验由调用方指定 H。

默认评测 Vision2Web。用 `--batch N` 可对 WebUniverse 批次使用同一裁判。`round`、`evaluate` 和 `review` 使用相同的 `--batch N --tag NAME` 即可重跑、评分和审阅同一组对比结果。Bootstrap 与 Evolution 的输入只取正式轮次的经验和既有 Proposer 产物，裁判分数不进入经验包。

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

运行器保存本次使用的 H 副本，按 `orchestrator.md → /workspace/CLAUDE.md`、`capabilities/ → /workspace/.claude/skills/` 只读挂载。容器默认 Python 在 180 秒的 preflight 内准备所有 contract 声明的包、Pillow 和 NumPy，并检查所需命令。无 H 模式准备基础视觉库。宿主机记录 Actor 实际耗时，调度器按剩余预算重试。[Contract Schema](harness/contract.schema.json)

每个服务先分配相邻的两道 WebUniverse 题。任务多于并发槽位时继续按顺序轮转。Slurm 作业等待正常退出或用尽预算的任务落盘。缺少交付脚本的正常退出会记录为交付失败。服务、依赖或基础设施异常留在现有 allocation 中处理。需人工介入时，按 `results/_control/` 日志所示修复并触发相应重试。Slurm 的 wall time 仍是硬上限，较大批次的总耗时可能跨 allocation。再次运行同一入口会复用已有状态、归档此前尝试。详见 [Actor 运行说明](actor/README.md)。

## Proposer 隔离与输出

Proposer 使用独立容器、空的 HOME、独立 CODEX_HOME 和新 session。只读输入包含八题的题面、参考图、资源、每次尝试的 Actor 原始流与原生会话、工具返回、产物与 Schema。开发者会话及此前设计的 H 不作为输入。模型回答、工具逻辑和能力数量由该次 Proposer 决定。 [Bootstrap Prompt](proposer/bootstrap_prompt.md) · [Evolution Prompt](proposer/evolution_prompt.md)

Proposer 可通过 `bootstrap-validate` 将自己编写的 fixture 送入新的 Actor 验证容器，复用单题 preflight 后执行。实际测试覆盖哪些入口和样例，请结合该次报告及 `validation/` 下的日志判断。费用仅在 API 返回时记录。

## Evolution 工作区与交接

`./rsi evolve --round N` 中，N 是最新的经验轮次。先加 `--prepare-only`，即可在 CPU 节点准备可供审阅的目录，无须提供 API Key。正式启动前，在调用环境中设置和 Bootstrap 相同的独立凭据变量 `BOOTSTRAP_OPENAI_API_KEY`。普通启动会使用已准备的工作区、Prompt、推理配置和启动命令。两种模式共用 Codex CLI 隔离、Responses API 转发及验证机制。Evolution 的唯一指令文档是通过标准输入传入的 [evolution_prompt.md](proposer/evolution_prompt.md)。

在实验输出根目录下，`evolution/round-NN/` 管理这一版本。以 N=2 为例，`inputs/current_h` 取自 `round-02/h-used`，`inputs/new_experience` 含完整 E2；`inputs/memory` 含 E1 和 Bootstrap Report。下一次则将 E2 和第一次 Evolution Report 加入历史。经验目录内的 `index.json` 按实际运行次序列出任务，路径相对于索引所在目录。`run-record.json` 保留原始收据中的宿主机路径。经验文件在同一文件系统上优先通过硬链接复用；容器对输入只有读权限。

| 容器路径 | 用途 |
|---|---|
| `/inputs`（只读） | Contract Schema、current_h、new_experience 和 memory。执行验证容器也能读取同一目录。 |
| `/work`（可写） | 宿主机 `run/workspace`。H 是当前实际 H 的独立可编辑副本；analysis 和 validation 分别存放分析与 fixture。Proposer 运行后在此写 evolution_report.md。 |
| `/validation`（只读）、`/bootstrap-requests`（可写） | 宿主机 `run/validation`、`run/runtime/requests`。通过已有 `bootstrap-validate` 请求对当前 `/work/H` 的依赖和执行验证。 |
| `/bootstrap/bin`、`/bootstrap/codex-bin` 中的程序（只读） | 固定的验证工具、转发器及选定的独立 Codex 可执行文件。 |
| `/codex-home`、`/home/proposer` | 此次运行独占的 CODEX_HOME 和临时 HOME。 |

审阅 `sources.json` 可核对输入来源和版本；`run/launch.json` 逐项列出实际 bind 源路径、目标和权限，并记录容器创建命令、Codex 命令及 Prompt 路径。下一轮通过 `@evolution` 取上一次的 `run/workspace/H` 前，入口会核对完成回执、报告、最终快照和每个脚本的成功覆盖。具体的新样例和历史回归用例由 Proposer 选择，在 CPU fixture 中执行，结果保存在对应轮次的 `run/validation/`。

## 文件审阅与评测

设 `R = paths.output_root/<experiment>`。配置快照和命令都保存在仓库外的这次运行目录。

| 产物 | 相对于 R 的位置 |
|---|---|
| 已解析站点参数、实验协议、冻结顺序、源码提交 | `site.json`、`experiment.json`、`evolution-order.txt`、`source-revision.txt` |
| 实际启动过的本地命令、工作目录、退出码、UTC 起止时间 | 各阶段的 `commands/*.json` |
| 单轮任务列表、Actor 配置、实际 Prompt 与 H 来源 | `round-NN/{tasks.txt,actor.json,actor-prompt.txt,site.env,h-source.json}`，有 H 时附 `h-used/` |
| Slurm 命令、Job ID、调度状态 | `round-NN/results/_control/{submission.sh,slurm-job-id,state.json}`。进度见 `results/progress.json` |
| 原始 Actor 流、stderr、native JSONL、工具返回、/tmp、文件改动历史、preflight、收据 | `round-NN/results/_control/attempts/<id>/<attempt>/` |
| 最终网页和工作区 | `round-NN/results/webpage/claude_code/<model>/<id>/` |
| 逐题状态、用量与耗时 | `round-NN/results/report.json`。审阅导出的行为与网络证据在 `round-NN/review/` |
| 离线 HTML 与三视口截图 | `round-NN/review/review-by-task/<id>.html`、`round-NN/review/review-captures/<id>/` |
| Bootstrap 输入、轨迹和配置 | `bootstrap/inputs/`、`bootstrap/run/{bootstrap_prompt.md,config.json,trajectory.jsonl,native-session/,run-result.json}` |
| 新 H0、报告与验证记录 | `bootstrap/run/workspace/{H0/,bootstrap_report.md}`、`bootstrap/run/validation/` |
| Evolution 输入与索引 | `evolution/round-NN/{sources.json,inputs/new_experience/index.json,inputs/memory/index.json}` |
| Evolution 启动及归档 | `evolution/round-NN/run/{config.json,launch.json,evolution_prompt.md,trajectory.jsonl,run-result.json,workspace/H/,workspace/evolution_report.md,validation/}` |
| WebUniverse 批次评测 | `round-NN/evaluation-<profile>/{summary.json,scores.csv}` |
| 同批次对比实验 | `comparisons/NAME/round-NN/`，含独立快照、推理、评测和审阅产物 |
| 官方数据推理与评测 | `vision2web-l1/results/`、`vision2web-l1/evaluation-<profile>/` |

每个 HTML 可单独拷到本机打开，包含题面、参考图、轨迹、产物和可下载的逐题 ZIP。审阅截图在独立容器中运行交付的 `start.sh` 并访问 localhost，视口为 1920×1080、1024×768 和 375×812。页面分别标明重新部署的截图、静态预览和 Actor 自制截图。外部网络报告把工具参数中的 URL、DNS 查询和观察到的连接分开记录，HTTPS 流量通常只能确认目标，不能据此恢复完整浏览路径。

官方配置使用源项目的 Gemini 视觉裁判、三视口工作流和原生分析器。历史配置使用 GPT Responses 裁判，结果写入不同目录。评测保存原生 `upstream-analysis.json`，并额外保存按指定名单统计的 `summary.json`。这两种汇总在整个工作区缺失时可能有不同的分母。API 或截图缺失会记录在评测结果里。 [评测口径](actor/SOURCES.md)

## 验证与发布

```bash
python3.11 -m unittest discover -s tests
python3.11 -m unittest discover -s proposer/tests
./rsi --dry-run sequence
```

CPU 验证及适用范围见 [验证记录](VALIDATION.md)。原有项目、数据与本仓代码的来源及许可信息见 [THIRD_PARTY.md](THIRD_PARTY.md)。

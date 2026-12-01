# 题目与目录映射

`evolution-order.txt` 保存实验使用的 128 个 WebUniverse ID。正式实验前 4 轮各取连续 8 题，第 5 至 10 轮各取连续 16 题。统一入口从实验配置选择本轮，落盘 `tasks.txt` 后把这份清单传给数据准备程序。独立的 `list --batch` 和 `webuniverse --batch` 命令读取同一份正式配置。[第 3 轮起生效的批次修订](../configs/amendments/round-03.json)

WebUniverse 的 `paths.webuniverse_source` 可以是迁移包的 `rsi-base.tar`，也可以是解包后的 `webuniverse-evolution128-v2-20261126` 目录。后者包含 `ids.txt`、`manifest.json` 和 `actor-inputs/<id>/`。程序只读取所选题的素材、参考图、原始指令及来源字段。下面的命令从仓库根目录运行。

```bash
python3.11 -m data.prepare list --batch 2
python3.11 -m data.prepare webuniverse --batch 2 --source /path/to/rsi-base.tar --output /path/to/prepared
```

| 原始文件 | 准备目录中的位置 |
| --- | --- |
| `actor-inputs/<id>/reference/page__{desktop,tablet,mobile}.jpg` | `webpage/<id>/prototypes/{desktop,tablet,mobile}.jpg` |
| `actor-inputs/<id>/assets/...` | `webpage/<id>/resources/...` |
| Vision2Web L1 三视口工作流 | `webpage/<id>/workflow.json` |
| `actor-inputs/<id>/instruction.md` | `task-inputs/<id>/original-instruction.md` |
| 题目来源网址、主机、variant 与 ID | `task-inputs/<id>/source.json` |

Actor 使用 Vision2Web L1 的统一 prompt。原始 WebUniverse 指令和来源信息供 bootstrap 与人工审阅使用。冻结题图作为审阅对照，Actor 工作区另保存本次生成的文件。

## 官方 Vision2Web Level 1

已有官方 `datasets/webpage` 时，直接将站点配置的 `paths.vision2web_dataset` 指向其父目录。需要取得数据时，在已安装 Hugging Face Hub 的运行环境中使用随仓下载器。下载器读取固定 revision 的官方 L1 归档，解出 100 题。

```bash
python3.11 actor/local_qwen38/portable_l1/download.py data --destination /path/to/datasets
python3.11 -m data.prepare vision2web --source /path/to/datasets/webpage --task saskatoon --output /path/to/prepared-l1
```

正式实验使用配置给出的官方任务清单。准备程序复制每题自己的 `prototypes/`、`resources/`、`workflow.json`，并将上游 L1 prompt 作为该题原始指令。两种来源均生成 `selected.txt`，每行一个 ID，顺序与所选清单相同。

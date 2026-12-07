# formal-v1 第四轮离线重部署与 H2 轨迹归因

**R4 的 8 题都能截出页面，7 题能靠交付的脚本从零启动。** 这 7 题均正常结束、留有根 README，且脚本返回后服务仍在。唯一超时的 07479 在第 76.6 分钟已有首页 200，收到两次交付提醒，余下 43.4 分钟仍未写出脚本。R3→R4 的原脚本冷启动从 3/8 升至 7/8，两轮题目不同，无法从这组计数估出 Hook 的独立效应。

2026-12-07 11:56:49–11:58:58 UTC 在仓库根目录运行 `./rsi review --batch 4`，退出码 0。官方程序逐题复制工作区，使用本地 ARM64 镜像、`--rm --pull=never --network none`。复核了 8 条汇总 activity、8 份单题 HTML 的内嵌 ZIP 全部条目 CRC，包内三张 PNG、capture.json 和逐次 activity 与落盘文件一致。[运行记录](../harness-rsi-runs/formal-v1/round-04/commands/20261207T115649.949404Z-3c09ed.json)（17–27 行） · [容器实现](review/export.py)（140–161 行） · [activity.json](../harness-rsi-runs/formal-v1/round-04/review/activity.json)

## 四轮交付

| 轮次（每轮 8 题） | receipt success | 根 start.sh 且有 prototypes/ | 原脚本冷启，3000/200 且三图齐 | 脚本返回 0 后仍服务 | 根 README.md | 仅静态回退获三图 |
|---|---:|---:|---:|---:|---:|---:|
| R1 · 无 H | 4 | 5 | 5 | 2 | 4 | 3 |
| R2 · H0 | 2 | 4 | 4 | 4 | 3 | 4 |
| R3 · H1 | 2 | 3 | 3 | 3 | 3 | 5 |
| R4 · H2 | 7 | 7 | 7 | 7 | 7 | 1 |
| 合计（32 题） | 15 | 19 | 19 | 16 | 17 | 13 |

按官方截图评测**产物准入**统计，32 份工作区均有 prototypes/。逐题核对最终 receipt、根目录、review-summary、浏览器三次 HTTP 状态和实际 PNG。19 题经脚本启动，13 题由 3001 静态托管，合计 96 个视口均返回 200。R1–R3 取既有审阅，R4 为本次实测；本次无视觉裁判分。[准入代码](actor/local_qwen38/level1/evaluation/evaluate.py)（24–27 行） · [端口与回退](review/capture_site.py)（18–35、47–72 行） · [前三轮逐题存证](../delivery-analysis/evidence.tsv)（2–25 行）
R1 的 02706、05992、11634 都在前台服务。R1 的 11634、R2 的 00037 和 12839、R3 的 02382 均超时但脚本能冷启。官方评测在后台执行脚本，WebUniverse 原题另要求脚本返回后继续服务，故分列统计。[官方执行](actor/vision2web/evaluation/engine.py)（244–262 行） · [原题](../harness-rsi-runs/formal-v1/round-04/datasets/task-inputs/webuniverse-01357/original-instruction.md)（19 行）

## H1 → H2 的实际差异

逐文件比对 `round-03/h-used` 与 `evolution/round-03/run/workspace/H`。后者与 `round-04/h-used` 内容一致。以下 H 指后者，K 指其 `hooks/delivery_checkpoint.py`。H1 到 H2 新增 settings 和一个 Hook，五个 capability 均保留。[版本来源](../harness-rsi-runs/formal-v1/evolution/round-03/sources.json)（3–5 行） · [H2 设置](../harness-rsi-runs/formal-v1/evolution/round-03/run/workspace/H/settings.json)（3–5 行） · [K 全文](../harness-rsi-runs/formal-v1/evolution/round-03/run/workspace/H/hooks/delivery_checkpoint.py)

| 事件或状态 | 条件、输出与边界 |
|---|---|
| UserPromptSubmit | 三类事件均执行同一 Python 命令，超时 3 秒。须有 session_id；正则要求 generate/create/write/provide/produce/deliver 后接可选修饰词和 start.sh，排除紧邻的 do not/never/don’t 等英文否定。命中后建立 `/tmp/harness-delivery-<SHA256(session_id)>`，权限 0700。K11–16、73–86。 |
| PostToolUse · 预览 | 匹配 Bash、Edit、Write、Read、TaskOutput。预览识别只看未中断的 Bash：本地 curl 命令且 stdout 含 2xx，或 probe_page.py 的 stdout/stderr 出现本地 HTTP 2xx 摘要。每会话首次命中注入 additionalContext，要求先核三宽、资源和交互，再写测脚本；匹配器未限定端口 3000，也未主动访问页面。K17–27、35–40、58–70、93–103。 |
| PostToolUse · 晚段 | 已激活且缺非空根脚本时，在上述任一工具结束后读取时钟；预算有限且 `0 < deadline_timestamp − time.time() ≤ time_budget_seconds / 5` 时注入一次晚段提醒。本轮 7200 秒，已耗 5760 秒起、余 1440 秒内有效。晚段优先且同时消耗 preview 标记；若预览先发仍可再发晚段提醒。K48–55、86、93–103。 |
| Stop | 已激活、根脚本缺失或为空、非递归 Stop 时，首次打印 stderr 并 exit 2，阻断自愿结束一次。重复 Stop 放行；任何非空普通 start.sh 都会短路检查，内容、权限、HTTP 和 README 均未验。K29–45、86–92。 |
| 时钟依赖 | 删除或读坏 `/workspace/.runtime/task_clock.json` 会令 late() 返回 false，提示激活、预览和 Stop 仍工作。宿主在 exec Claude 前配对墙钟与单调时钟；Actor JSON 提供本次 deadline 和预算，宿主按独立单调 deadline 杀进程，重试要扣已耗额度。见 K48–55 及下方计时源码。 |

**PID 1 和首次 Hook 都不能等价还原该期限。** 07479 的容器在 09:04:42 已创建，随后预检用 3.345 秒；Actor 起点才是 09:04:45.985。即使准确读出 PID 1 的进程启动时间，也包含容器准备时间；/proc/1 目录的文件时间更无任务起点语义。首次 Hook 属于 Claude 启动后的事件，受调度和首个工具延迟影响，且两者都不携带本次剩余配额。可替代的是由 runner 传入同一 deadline 与预算（例如只读元数据）；只有固定预算时，首触发起算才可作近似。该结论来自源码与时间记录，未删除实验文件。[07479 worker.log](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-07479/1/worker.log)（3–9 行） · [actor-clock.json](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-07479/1/actor-clock.json)（1 行） · [适配器](actor/vision2web/inference/adapters/claude_code.py)（65–82、91–134 行） · [重试额度](actor/local_qwen38/level1/scheduler.py)（154–159、174–204 行）

| 文件或能力 | 实质变化及 H2 行号（脚本位于同名能力的 scripts/） |
|---|---|
| orchestrator.md | 31 行缩为 17 行。H1 已有半程首版、最后 1/5 交付、记录预览 PID 和验证后先固化入口；H2 将目标 URL、三宽/交互、写测脚本、文档、再打磨串成明确顺序，并要求失败或追加打磨前查钟。压缩了滑期后停止原型测量、裁剪判读和研究限时等细则。H1 第 5–11、23–31 行，H2 第 3–9、11–17 行。 |
| probe-page | 新增 `--url` 配重复 `--viewport NAME:WxH`，保留 spec。浏览器启动上限 10 秒，独立 worker 总限时默认 60 秒，超时回收进程组，逐例原子保存、补记失败。stderr 输出 HTTP、尺寸、溢出、裂图、错误和交互步数。probe_page.py 第 145–211、214–247 行。 |
| compare-viewports | 新增 `--captures` 配重复 `--reference NAME=IMAGE`，按 case 名复用已有 PNG；保留 spec 和实时捕获，实时路径转发总超时。stderr 报尺寸差、变化比例和对比图位置。compare_viewports.py 第 83–149、159–168、190–199 行。 |
| inspect-pixels | 可用重复 `--crop NAME:L,T,R,B` 直接原尺寸裁剪，与 regions 互斥；masked_colors 接受 true=5 色和 false=0，保留整数。阈值须是 0–255 整数，near/far 必须给颜色。inspect_pixels.py 第 31–44、64–80、125–150 行。以上三项均同步改了 SKILL.md 和 contract.json。 |
| prepare-static-launch | 只改 SKILL.md 第 8–19 行，给出实际挂载路径，强调初验后先生成、异目录启动、返回后核页面和资源。生成器与 contract 与 H1 字节相同。 |
| inspect-fonts | 说明、contract 和脚本逐文件相同；五项能力均未引入新依赖。 |

## R4 逐题冷启动、DOM 和能力调用

R4 模式合计为 start.sh 7、start.sh-foreground 0、static 1、失败 0。表中三元组顺序为桌面 1920×1080、平板 1024×768、手机 375×812，均为整页 PNG。Δ高为实际 PNG 高减同宽原型 JPG 高，单位 px。诊断计数合并页面异常、console error、请求失败和 HTTP 错误事件；文本长度取去首尾空白的 body.innerText.length。每个题号链接到单题离线 HTML。[浏览器探针](review/capture_browser.py)（24–33、139–165 行） · [审阅汇总](../harness-rsi-runs/formal-v1/round-04/review/report.json)

| 题号 | receipt / Actor 秒 | 模式 | 横溢 px | 裂图数 | 可见文本长度 | 诊断数 | Δ高 px | 五项能力调用¹ |
|---|---|---|---|---|---|---|---|---|
| [01357](../harness-rsi-runs/formal-v1/round-04/review/review-by-task/webuniverse-01357.html) | success / 5356.5 | start.sh | 0/0/0 | 0/0/0 | 397/397/199 | 0/0/0 | 0/0/0 | 35/3/11/1/1 |
| [07010](../harness-rsi-runs/formal-v1/round-04/review/review-by-task/webuniverse-07010.html) | success / 6280.2 | start.sh | 0/0/0 | 0/0/0 | 4182/4182/4037 | 0/0/0 | −27/−2/−3 | 4/0/13/0/1 |
| [07479](../harness-rsi-runs/formal-v1/round-04/review/review-by-task/webuniverse-07479.html) | timeout / 7200.1 | static | 0/0/0 | 0/0/0 | 2451/2364/2159 | 0/0/0 | +196/+211/+457 | 0/0/4/1/0 |
| [02898](../harness-rsi-runs/formal-v1/round-04/review/review-by-task/webuniverse-02898.html) | success / 5516.8 | start.sh | 0/0/0 | 0/0/0 | 96/96/96 | 0/0/0 | 0/0/0 | 12/0/6/0/1 |
| [00172](../harness-rsi-runs/formal-v1/round-04/review/review-by-task/webuniverse-00172.html) | success / 6962.0 | start.sh | 0/0/0 | 0/0/0 | 4630/4630/4109 | 0/0/0 | +77/+371/+537 | 24/2/10/0/1 |
| [07489](../harness-rsi-runs/formal-v1/round-04/review/review-by-task/webuniverse-07489.html) | success / 6945.2 | start.sh | 0/0/0 | 0/0/0 | 2976/2940/2234 | 0/0/0 | 0/+8/−37 | 14/4/5/5/2 |
| [12473](../harness-rsi-runs/formal-v1/round-04/review/review-by-task/webuniverse-12473.html) | success / 6902.1 | start.sh | 0/0/0 | 0/0/0 | 579/579/559 | 0/0/0 | 0/0/0 | 15/0/11/3/1 |
| [11965](../harness-rsi-runs/formal-v1/round-04/review/review-by-task/webuniverse-11965.html) | success / 6705.4 | start.sh | 0/0/0 | 0/0/0 | 3007/3007/2981 | 0/0/0 | +22/+1/+64 | 16/1/10/5/1 |

¹ 顺序为 inspect-pixels / inspect-fonts / probe-page / compare-viewports / prepare-static-launch。按含入口执行请求的原生 Bash 工具调用计，同一次 Bash 同一能力只计一次，含失败重试和 --help，排除仅仅读源码。显式 Skill 工具为 0 次（8 题合计）；Actor 直接运行脚本。每题 `review/review-evidence/webuniverse-题号/activity.json` 保留命令与轨迹行号。模式及 DOM 逐项见同题 `review/review-captures/…/review-summary.json` 第 2–3、15–21、33–39、51–57、60–62 行。
官方识别器将相对路径、变量路径部分列为 possible。按上表顺序，原始 `skill_script_calls` 有差异的五题为 01357 **35/2/11/1/1**（N83 Python 子进程另调字体）、07010 **4/0/0/0/1**（N299–889 的 13 次 probe）、02898 **13/0/5/0/1**（N134 只读源码，N553 用变量调 probe）、00172 **9/2/4/0/1**（N37–204 的 15 次相对路径像素调用、N915–1277 的 6 次变量 probe）、11965 **16/1/1/1/1**（N360–609 的 9 次 probe、4 次 compare）。其余三题两种计数一致。[识别器](review/activity.py)（35–51、149–174 行）

## 预览、提醒与实际交付的时间顺序

时间均为距各题 `attempt 1/actor-clock.json` 起点的秒数，四舍五入至 0.1 秒。N 是题号链接所指原生 JSONL 的物理行号。首预览取首次有工具结果证明的 3000 首页 200；首写取生成器成功返回（独占新建并 chmod 后才打印路径）。预览/晚段提醒取实际 `hook_additional_context` 附件，每次只计一条。8/8 收到预览提醒，6/8 收到晚段提醒（5 道成功、1 道超时），实际注入落在 5762.7–5837.5 秒。七道成功题都调用了同一生成器。[生成器](../harness-rsi-runs/formal-v1/round-04/h-used/capabilities/prepare-static-launch/scripts/prepare_static_launch.py)（107–119 行）

| 原生轨迹 | 首预览秒 / N | 首次三宽 N | 预览提醒 N | 晚段秒 / N | 首写脚本秒 / N | 首写至退出秒 | 退出距限秒 |
|---|---|---:|---:|---|---|---:|---:|
| [01357](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-01357/1/trace/-workspace/48808e25-1b4e-41d6-bbf9-baa3cf0134d3.jsonl) | 1476.7 / 149 | 155 | 151 | — | 5271.8 / 488 | 84.8 | 1843.5 |
| [07010](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-07010/1/trace/-workspace/f3fbdc2f-6f0c-4953-8111-d10c29b49c0a.jsonl) | 1719.3 / 291 | 300 | 293 | 5806.5 / 822 | 6177.9 / 879 | 102.2 | 919.8 |
| [07479](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-07479/1/trace/-workspace/20c1e268-db05-4f61-92f5-1ce8ec45b6dd.jsonl) | 4598.1 / 617 | 624 | 619 | 5764.0 / 683 | 缺失 | — | 超限 0.1 |
| [02898](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-02898/1/trace/-workspace/ca969cb6-8feb-4b3e-8f50-6e0f40245723.jsonl) | 3808.5 / 548 | 554 | 550 | — | 5092.5 / 718 | 424.3 | 1683.2 |
| [00172](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-00172/1/trace/-workspace/6438ed69-812d-40ec-9681-bb71eee67248.jsonl) | 1529.5 / 368 | 374 | 370 | 5780.3 / 1010 | 6627.6 / 1214 | 334.4 | 238.0 |
| [07489](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-07489/1/trace/-workspace/5bc8580c-609c-42a5-96c6-b375c11b81e4.jsonl) | 3437.6 / 408 | 414 | 410 | 5767.4 / 672 | 6782.5 / 838 | 162.6 | 254.8 |
| [12473](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-12473/1/trace/-workspace/c60c1ee3-a748-4c72-af66-aa808d686567.jsonl) | 2262.4 / 188 | 194 | 190 | 5762.7 / 530 | 6388.5 / 609 | 513.6 | 297.9 |
| [11965](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-11965/1/trace/-workspace/7fe7c529-481b-4ae4-aa8e-7dde1ceeb049.jsonl) | 3788.9 / 351 | 361 | 363 | 5837.5 / 513 | 6538.7 / 618 | 166.7 | 494.6 |

- **01357、02898 在晚段前已有脚本。** 01357 收到预览提示后做三宽和表单检查，N470 宣布结束校准，N476–480 找到真正占端口的 PID，N496/500/503 验证异目录启动、资源和重复启动，N507 写 README。02898 用约 60 分钟做图像、字体匹配，N509 转入实现；N695 的交互检查出错，修正后 N699 通过，N727/731 证明脚本返回及资源 200，N736 再取三宽。两题均能证明接收提示及其后的执行顺序，原任务也规定了这个顺序。
- **07010 收到晚段提醒后 371.4 秒生成脚本。** N824–825 明说交付优先，把斜体换行实验限时并允许回退，N838/857 复测、N868 接受残差；N886 验证返回后资源 200，N893 写 README，N898 最终复查。
- **00172** 在 N1012–1015 明确因提醒重排计划，当时尚余 1371 秒，仍继续修头部和卡片。N1210 再读只余 592 秒，N1212 转向脚本；N1219 启动成功、N1223 资源 200、N1231 写 README。N1254 的交互验证、N1278 的手机复测发生在启动之后，N1304 最终确认 200。
- **07489** 在 N674–676 明确回应提醒并查得余 1417 秒，继续修 hero、页脚和三宽至 N824。N838 首写，N849/853 启动验证；N857 二次生成因文件已存在失败，改绑定地址后 N874 再次启动并验证 0.0.0.0，N878 写 README，N882 首页 200。
- **12473** 在 N531 将“最后五分之一”误读成“最后 5%”，N532 明确收束到日期框与交互验收。N581 验三宽，N600/604 延长等待后交互通过，N612/615 验脚本与资产，N623 写 README。之后浏览器复查两次超时（N628、645），N653 发现僵尸进程但服务仍为 200，N657 四个 URL 均 200。这解释了写脚本后仍用 513.6 秒。
- **11965** 的 urllib 在 N351 已获 200；直到原生 probe 输出三宽 200（N361）才触发预览提醒。N516/525 明确回应晚段提醒并核钟，修 FAQ 检查的选择器和重复 hidden 属性（N562、575、606）；N628 启动返回且首页 200，N636 写 README，N652 最终复查。
- **四题为何集中在 6705.4–6962.0 秒。** 按 00172、07489、12473、11965 顺序，从晚段注入到实际首写仍花 847.3、1015.1、625.8、701.3 秒，首写到首次启动成功只花 18.7、15.9、3.9、53.4 秒；随后还有 238.0–494.6 秒余量退出。轨迹支持提醒促使它们重排剩余工作，具体完成时刻取决于各自接受何种视觉残差、交互检查和重试。Hook 没有设定这些退出秒数，八条原生轨迹也均未见 Stop 阻断反馈。

## 07479 超时链与 formal-v2 可检验的修补

1. 第 70.1 分钟才写 site/index.html，随后写 CSS 和 JS（N586、601、605）。76.6 分钟首页、CSS、字体均 200（N614–617），立即收到预览提醒（N618–619）。77.1 分钟三宽均 200、溢出/裂图/网络/JS 错误皆零，交互步数皆零；桌/板/手机页面比原型高 280/277/625 px，Actor 开始量行距和边界（N623–638）。
2. 96.1 分钟在裁图命令后收到晚段提醒（N680–683），仍余 1436 秒。N685 准确复述“最后 24 分钟”，决定先做高把握的 CSS 修正；接着读切图、改断点，又于第 110.8 和 114.9 分钟取得三宽 200（N686–689、767–788、810–828）。第三次采集的交互步数仍全为零，高度差仍为 +196/+211/+457 px（N828–829）。
3. 第 119.9 分钟仍在扫描 PDF 区与页脚之间的 43 px 灰带（N848–862），末次工具结果在第 7192.0 秒。流尾仍在生成关于 padding 的推理；宿主到硬截止杀进程。receipt 的 Actor 用时 7200.0966 秒，含准备清理的 duration 为 7228.8246 秒。最终有 site/index.html，根 start.sh 和 README 都缺；本次静态回退在 3001 复现了 N828 的三宽高度。[流尾](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-07479/1/actor-stream.jsonl)（489918–489928 行） · [收据](../harness-rsi-runs/formal-v1/round-04/results/_control/attempts/webuniverse-07479/1/receipt.json)（6–11、29–35 行）
4. **formal-v2 建议。** 将“初验完成”定义成可记录的条件：目标端口有正确页面、三宽截图、必要资产和必测交互均有结果，视觉偏差单列。到交付窗仍缺条件时，只安排缺失检查并限时；满足后优先生成或修复入口，在隔离副本冷启、验证脚本返回后仍服务并保存可交付版本，再允许可选微调。由宿主按真实 deadline 驱动此流程，使长推理和硬 kill 也有处理路径。用 07479 的第 77.1 分钟记录的页面状态作回归场景，验收时同时记录“有脚本、三宽 3000/200、返回后仍服务、README”与未通过的交互；建议尚未在新 rollout 验证。

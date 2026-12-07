# formal-v1 交付记录

每轮使用不同的 8 题。冷启成功指原 start.sh 在端口 3000 返回 HTTP 200，且桌面、平板、手机截图齐全。

| 轮次 | 条件 | receipt success | 根 start.sh 和 prototypes/ | 冷启成功 | 脚本返回后仍服务 | 根 README | 仅静态回退获三图 |
|---|---|---:|---:|---:|---:|---:|---:|
| 01 | no-h | 4 | 5 | 5 | 2 | 4 | 3 |
| 02 | H0 | 2 | 4 | 4 | 4 | 3 | 4 |
| 03 | H1 | 2 | 3 | 3 | 3 | 3 | 5 |
| 04 | H2 | 7 | 7 | 7 | 7 | 7 | 1 |

H0、H1、H2 分别来自第 2、3、4 轮的 h-used。五份[报告](reports/)保留原文，其中轨迹和截图链接指向原实验存储。
在配好站点和依赖的 vision2web-l1-evaluation 仓库根目录运行以下命令，可用同一组 100 道官方 L1 题评测 H2。评分时需设置 V2W_VISUAL_API_KEY。

```bash
./l1 preflight h2
./l1 infer h2
./l1 evaluate h2
```

# HotpotQA 公开多跳证据检索

本目录记录独立 Python 实验。数据来自 [HotpotQA distractor 验证集](https://hotpotqa.github.io/)的[固定版本镜像](https://huggingface.co/datasets/hotpotqa/hotpot_qa/tree/1908d6afbbead072334abe2965f91bd2709910ab/distractor)，按原始问题 ID 排序，覆盖全量 7,405 道题。数据按 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) 分发。

## 复现

从仓库根目录用 PowerShell 运行以下命令。脚本自动下载并验证固定版本的 Parquet 文件，已缓存的文件也会做 SHA-256 校验。

```powershell
python -m pip install pyarrow==19.0.1
python tools/evals/neo4j_multihop/public/evaluate.py --dataset "$env:TEMP/hotpot-dev-1908d6a.parquet" --output tools/evals/neo4j_multihop/public/results
```

## 评测方式

- 每道题的候选集使用 HotpotQA 给定的上下文段落。候选段落以其在源文件中的零基下标标识。
- BM25 对每道题的候选集计算，标题词计入两次，词法第一名作为唯一种子。截断前的完整词法排序作为深度 0 基线。
- 将标题和正文按大小写折叠和 Unicode 分词归一化。如果一段正文连续出现另一段的完整归一化标题，则两段连无向边。图在每个问题内部构造。
- 深度 1、2、3 从同一个种子出发，优先保留允许深度内可达的段落，按距离排序，同距离沿用词法排序。剩余位置按原始词法排序补齐。各深度比较同一上限 `k=3` 或 `k=5`。21 道题的候选数低于 3，37 道题的候选数低于 5，各深度均返回所有可用位置。
- 金标准是标注支持句对应的去重段落标题。完整证据召回率是找齐全部支持段落的问题比例。宏平均召回率对每题的「命中数 ÷ 支持段落数」取平均，宏平均精度对每题的「命中数 ÷ 实际返回数」取平均。实验单位为段落。

## 结果

[汇总 JSON](results/summary.json)包含全部问题以及 bridge、comparison 两类问题的分数。[逐题 CSV](results/per_query.csv)包含每个问题、深度和预算的命中数、金标准数、实际返回数，以及按返回顺序排列的上下文段落下标。

同一预算下，深度 1 的完整证据召回率最高。Top 3 找齐证据的问题数从深度 0 的 3,640 道增到深度 1 的 5,070 道，深度 2 和 3 均为 5,008 道。Top 5 分别为 5,146、6,110、6,011、6,010 道。两次完整运行生成了字节一致的结果。

一跳的整体增益集中在 bridge 题。以 Top 3 为例，bridge 题完整证据召回率从 49.39% 提升到 74.87%，comparison 题从 48.22% 降到 42.97%。Top 5 同样是一升一降。

这些分数适用于给定含金标准段落的候选集，以及上述标题提及和按距离优先的排序规则。全库检索、项目关联质量、答案正确率和 Neo4j 性能需要各自的测量。

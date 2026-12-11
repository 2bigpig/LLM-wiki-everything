# Neo4j 多跳证据检索验证

核心指标是每题返回的前五个段落能否覆盖全部标注支持段落。得分按题计算。一段中有多个支持句时计一个段落。评测不调用生成答案的 LLM。

## 全量公开题

对 HotpotQA distractor 验证集全部 7,405 题，在同一候选集、同一起点和相同返回预算下比较 0、1、2、3 跳。种子来自 BM25，边来自段落正文提及另一段标题。该规则仅使用候选文本，标注只用于评分。参见[数据来源](https://hotpotqa.github.io/)和[固定版本、构图与评分说明](public/README.md)。

| 最大跳数 | Top 3 找齐 | Top 5 找齐 | Top 5 找齐比例 | 相对上一级新找齐 / 丢失 |
| --- | ---: | ---: | ---: | ---: |
| 0 | 3,640 | 5,146 | 69.49% | 基线 |
| 1 | 5,070 | 6,110 | 82.51% | 1,095 / 131 |
| 2 | 5,008 | 6,011 | 81.17% | 42 / 141 |
| 3 | 5,008 | 6,010 | 81.16% | 6 / 7 |

一跳的 Top 5 净增量为 964 题。桥接题从 4,044/5,918 增至 5,050/5,918，比较题从 1,102/1,487 降至 1,060/1,487。固定预算下优先返回图邻居，可能挤出用于比较的另一份材料。

Docker Neo4j 5.26.35 实际执行 Cypher，与独立 Python 遍历逐题比对。三种跳数的可达距离全部相同。两个返回预算、四种深度共 59,240 条排序结果完全相同。75 批事务均已回滚，复查本轮临时节点剩余 0 个。[Docker 汇总](docker_public/results/summary.json) · [逐题输出](docker_public/results/per_query.csv)

## 需要更多推理步骤的问题

MuSiQue-Answerable 验证集带有问题分解和支持段落标注。本轮对全部 2,417 题使用相同的 BM25 单种子、标题提及图和 Top 5 预算，以独立 Python 遍历评分。1,293 题的候选段落中有重名标题，按段落编号区分证据。数据集里的“几跳题”指需要组合的推理步骤，实验里的“扩展几跳”指在标题提及图上走过的边数。[原作者仓库](https://github.com/StonyBrookNLP/musique) · [评分和逐题数据](musique/README.md)

| 题目类型 | 题数 | 0 跳找齐 | 1 跳找齐 | 2 跳找齐 | 3 跳找齐 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 两步推理 | 1,252 | 391 | 522 | 532 | 533 |
| 三步推理 | 760 | 91 | 124 | 136 | 136 |
| 四步推理 | 405 | 8 | 12 | 20 | 22 |
| 合计 | 2,417 | 490 | 658 | 688 | 691 |

在三步推理题中，最大深度从一跳放宽到二跳净增 12 题。四步推理题即使允许三跳也只找齐了 22/405 题，说明标题提及图能补回的证据有限。

## 项目混合检索与规则检查

项目混合检索实验共 32 题、320 个候选段落、173 条标题提及边。Top 5 找齐证据的题数依次为 **12、20、20、20**。一跳让 9 道原本缺证据的题找齐，同时有 1 道失去完整证据，净增 8 题。该样本使用公开英文段落，尚无中文业务问题的端到端召回率。

- 混合检索实验按题目 ID 的 SHA-256 排序，固定取前 32 题。将全部候选段落合并成共享语料，每题都搜索同一个库。段落标题与正文一起索引。起点取项目 `retrieve` 的首个结果，使用真实 PostgreSQL 全文检索、BGE-M3、pgvector 和原有融合排序。按相同的标题提及规则构图，并用 Docker Neo4j 实查最多三跳。拓展后的同距离段落先按原始排名，再按固定段落编号排序。在临时表中评测，向量空间与记账在测试进程中隔离。该实验与全量题的候选范围及起点都不同，应在各自实验内比较。[逐题预测和汇总](hybrid_results.json)
- 10 道中文验收题使用独立编写的预期证据编号，覆盖并行路径、重复实体、失效中间边、错误关系类型、跳数上限与空结果。每条关系的来源版本与文档当前版本核对，10/10 返回集合完全匹配。[题库](cases.json) · [实际与预期](case_results.json)
- 正式搜索使用 27 道中文业务题对照原搜索、固定一跳和按需二跳，并通过暂停独立 Neo4j 实例验证故障回退。[中文验收报告与复现说明](chinese_business/README.md)

## 复现

在仓库根目录运行，使用项目 Python 环境、已配置的 Docker PostgreSQL、Neo4j 和 BGE。公开题读取需要额外的 `pyarrow`。脚本校验下载文件的 SHA-256。完整的离线参考计算和 Docker 验证分别写入各自目录。

```powershell
$py = ".venv/Scripts/python.exe"
$root = "tools/evals/neo4j_multihop"
$dataset = "$env:TEMP/hotpot-dev-1908d6a.parquet"
& $py -m pip install --target "$env:TEMP/hotpot-eval-lib313" pyarrow==26.0.1
$env:PYTHONPATH = "$env:TEMP/hotpot-eval-lib313"
& $py "$root/public/evaluate.py" --dataset $dataset --output "$root/public/results"
& $py "$root/docker_public/evaluate.py" --dataset $dataset --baseline "$root/public/results/per_query.csv" --output "$root/docker_public/results"
& $py "$root/check_hybrid.py" $dataset
& $py "$root/check_cases.py"
& $py "$root/chinese_business/run.py"
```

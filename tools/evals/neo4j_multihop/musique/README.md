# MuSiQue-Answerable 多跳段落召回验证

使用 MuSiQue-Answerable v1.0 完整验证集，共 2,417 题。按官方问题分解长度划分，每组分别评估 2 跳 1,252 题、3 跳 760 题和 4 跳 405 题。数据来自 [MuSiQue 作者项目](https://github.com/stonybrooknlp/musique) 的 Answerable 划分，评测使用 [固定修订的 Hugging Face 镜像](https://huggingface.co/datasets/dgslibisey/MuSiQue/blob/763b65f844118a148e92bb88e7de5cb191b4c5dc/musique_ans_v1.0_dev.jsonl)。原始 JSONL 的 SHA-256 为 `15fa63794d18a94ce12411aca6e2327e65b6e83b0b1490efab3f1962e48abf3b`。

每道题仅在随题提供的 17–20 个候选段落中检索。脚本沿用 HotpotQA 评测的 BM25、正文标题提及无向图和扩展排序。0 跳保留纯词法排序，1–3 跳从首个词法结果扩展，按图距离优先排序，同距离保留词法顺序。所有设置返回 5 个段落。证据按 `is_supporting` 对应的官方段落编号计分，同名候选各自保留。问题分解仅用于分组和证据校验。这里的图跳数描述检索范围，题目跳数描述官方标注的推理步骤。评测在 Python 中运行，统计的是段落召回。

## 结果

- 2 跳题的完整证据命中数随扩展深度 0、1、2、3 分别为 391、522、532、533，分母 1,252。
- 3 跳题分别命中 91、124、136、136，分母 760。扩展 2 跳时，完整证据召回从 11.97% 升至 17.89%。对照纯词法结果，56 题转为完整命中，11 题失去完整命中。
- 4 跳题分别命中 8、12、20、22，分母 405。扩展到 3 跳后完整证据召回为 5.43%。
- 全量分别命中 490、658、688、691，分母 2,417。扩展到 3 跳时，248 题新增完整命中，47 题失去完整命中。

完整证据召回是所有标注证据均进入前 5 的问题比例。宏平均召回和精确率先逐题计算，再对组内问题取均值。计数和比例见 [分组结果](results/summary.json)，每道题的证据和检索结果编号见 [逐题结果](results/per_query.csv)。

## 重跑

在仓库根目录使用 Python 3.10 或更高版本运行。首次运行会下载并校验数据到指定位置，再次运行复用并重新校验缓存。

```powershell
python -B tools/evals/neo4j_multihop/musique/evaluate.py --dataset "$env:TEMP/musique_ans_v1.0_dev.jsonl" --output tools/evals/neo4j_multihop/musique/results
```

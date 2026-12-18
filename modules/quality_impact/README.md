# 03 数据质量影响评测

研究「同样的数据错误对下游分类任务的影响」。对同一份数据先按固定种子划分训练/测试集，只污染与清洗训练集，再比较**原始干净 / 污染后 / 各清洗策略**在同一个分类器上的表现，输出数据质量指标与下游指标（F1 优先）。

## 目标与边界

模块 ID `quality_impact`，代码目录 `modules/quality_impact/`。系统比较数据质量问题与清洗策略对下游分类任务的影响，不建设通用自动清洗平台。

## 方法

借鉴 CleanML（ICDE 2021）的「错误类型 × 清洗策略」矩阵，把五类常见数据错误各配「简单清洗 + 统计/复杂清洗」多种策略，统一在同一分类器上公平对比：

| 错误类型（算法） | 扰动方式 | 清洗策略 |
| --- | --- | --- |
| 缺失值 `missing_baseline` | 每列按比例注入 NaN | ① 删除含缺失的行 ② 中位数/众数插补 ③ 中位数+哑变量插补 ④ 迭代回归插补 |
| 离群值 `outlier_impact` | 数值列注入 mean±5σ 极端值 | ① 删除 [Q1−1.5IQR, Q3+1.5IQR] 外的行 ② Winsorize 截断 ③ 孤立森林截断 ④ 迭代 IQR 截断 |
| 重复记录 `duplicate_impact` | 复制比例实体，副本分精确副本（40%）与脏副本（60%，污染部分字段） | ① 删除完全重复行 ② 重复聚合（数值均值、类别首条） ③ 近似重复去重 ④ 近似重复合并 ⑤ **ZeroER 无监督去重** ⑥ **Ditto 匹配+删除** |
| 拼写错误 `typo_impact` | 类别列按比例换成该列另一个已知取值（取值错位，激活错误 one-hot 位） | ① 删除含疑似拼写错误的行 ② 词典纠正（就近正确拼写） ③ **BClean 共现修复** |
| 模式违规 `pattern_violation_impact` | 类别列按比例换成该列另一个已知取值（优先换字符格式不同的取值） | ① 删除格式违规的行 ② 用高频合法值修复 ③ **BClean 共现修复** |

其中 **ZeroER**（CleanML III-B 复现）是最先进的无监督实体解析方法：无需任何人工标注，用「生成式模型」造正（同一实体的脏副本）/负（随机远对）伪样本训练一个匹配分类器，对候选行对打分并做传递闭包分组，每组只保留一条记录。与近似重复（③④）的固定阈值不同，ZeroER 的列权重与判定阈值都是「学」出来的；论文结论指出它比键碰撞更激进（更多假阳性），本模块同样能观察到。

**Ditto 匹配去重**（重复记录第⑥策略）：用 BERT 系实体匹配模型（Ditto，`distilbert-base-uncased`）离线预测的重复组去重，每组保留首条。重复组是针对 restaurant / airbnb / movie 三个真实数据集离线生成的产物（`modules/quality_impact/ditto/`），运行时按「特征列名集合」识别当前数据集并读取对应重复组；识别不到或行号越界时原样返回、避免误删。模型权重（约 800MB/个）不提交，只保留重复组与说明。

**BClean 共现修复**（Bayesian 数据清洗，参考 BClean arXiv:2311.06517 的补偿评分/预检测 Filter）针对「取值错位」——值本身合法但放错了行，词典/格式过滤都抓不到。它对每个类别单元格用「该取值在同行其它列取值条件下的平均条件概率」打分（等价于 BClean 的预检测 Filter），取评分最高的候选修复，仅当最高候选比当前值高 3 倍且置信度 ≥ 0.3 时才替换。它依赖属性间相关性：在 adult（education↔occupation 等强相关）上能检测到简单策略检测不到的取值错位并提升下游 F1；在特征彼此独立的合成数据（quality_demo）或只有一列类别列（movie）上无信号，退化为不修改。

下游分类器为 Logistic Regression（带 `StandardScaler` 与 `class_weight='balanced'`）和 Random Forest，用同一数据划分与随机种子公平对比。

关键约束（任务书「不做事项」）：

- 只污染/清洗**训练集**，测试集全程干净；
- 插补/截断的统计量（中位数/众数/分位数）**只用训练集拟合**，不泄漏测试集信息；
- 先 `train_test_split`（`stratify` 按标签分层）再扰动。

## 数据

内置六份二分类数据集（数据卡见 `DATASET_CARD.md`），也可上传 CSV（≤10MB）覆盖：

| 数据集 | 规模 | 来源 |
| --- | --- | --- |
| `quality_demo.csv` | 800 行 × 5 特征 | 项目自建合成样例（`prepare_datasets.prepare_demo` 生成） |
| `breast_cancer.csv` | 569 行 × 30 特征 | UCI Breast Cancer Wisconsin（sklearn 离线生成） |
| `adult.csv` | 30,162 行 × 14 特征 | UCI Adult 人口收入（已剔除 `?` 行、`income`→`label` 0/1） |
| `movie.csv` | 9,327 行 × 6 特征 | CleanML Movie 真实重复数据（IMDb 电影，`genres`→`label`、去 `title`、去缺语言行） |
| `airbnb.csv` | 26,292 行 × 38 特征 | CleanML Airbnb 真实重复数据（`Rating` Y/N→0/1、去 `LocationName`、剔缺失行） |
| `restaurant.csv` | 12,007 行 × 6 特征 | CleanML Restaurant 真实重复数据（`priceRange`→`label`、去 name/地址/分类，保留位置+电话+评分+社区） |

> CleanML 的 Citation 数据集未加入：它只有 `CS`（标签）+ `title`（文本）两列，去掉文本标识列后没有任何结构化特征，无法注入扰动。

`adult.csv` 较大、`movie.csv`/`airbnb.csv`/`restaurant.csv` 由 CleanML 数据生成，均不提交仓库，用 `modules/quality_impact/prepare_datasets.py` 重新生成。

## 运行

```powershell
# 本组测试
uv run python -m pytest modules\quality_impact\test_quality_impact.py -q
# 全量回归测试
uv run python -m pytest -q
# 验收自查
uv run python tools\acceptance.py --profile development --module quality_impact
# 页面
uv run python -m streamlit run app.py
```

## 输出与指标

算法通过 `algorithms/<algorithm_id>/algorithm.json` 注册为 `builtin`，由统一 executor 运行并返回 `AlgorithmResult`，`predictions` 含三部分：

- `quality_metrics`：扰动比例、各条件行数、缺失率 / 重复率 / 拼写错误率 / 模式违规率；
- `downstream_metrics`：`clean_f1` / `polluted_f1` 与各清洗策略的 `strategyN_f1`（缺失/离群 N=1..4，重复记录 N=1..6，拼写错误/模式违规 N=1..3）；
- `comparisons`：各条件（clean / polluted / 各策略）的 `accuracy` / `precision` / `recall` / `f1`。

`metadata` 记录目标列、错误类型、扰动比例、随机种子、分类器和各清洗策略名。页面运行后通过 `save_experiment` 保存完整实验 JSON（配置、指标、元数据、预测结果），样例结果见 `EXPERIMENTS.md`。

## 复现实验

运行以下脚本可复现 `EXPERIMENTS.md` 中的数值：

```python
from core.datasets import load_csv
from modules.quality_impact.common import run_quality_experiment

df = load_csv('datasets/samples/quality_demo.csv')
for error_type in ('missing', 'outlier', 'duplicate', 'typo', 'pattern_violation'):
    for rate in (0.1, 0.3, 0.5):
        r = run_quality_experiment(df, 'label', error_type, rate, seed=0, classifier='logreg')
        print(error_type, rate, r['downstream_metrics'])
```

## 失败案例

任务书要求覆盖的健壮性场景在 `test_quality_impact.py` 中均有对应测试：

- 目标列不存在 → `ValueError`（`test_missing_target_raises`）；
- 标签单一类别 / 样本过少无法划分 → 抛出异常（`test_single_class_raises`、`test_too_few_samples_raises`）；
- 结果不可 JSON 序列化（如塞入模型对象）→ `AlgorithmResult.validate()` 报 `TypeError`（`test_algorithm_result_rejects_unserializable`）。

## 限制

- 统计检验（如配对 t 检验）暂未实现，结论为描述性对比，不宣称某清洗方法普遍最优。
- `polluted` 条件对缺失值用 0 填充仅为让模型可运行，不视为规范清洗。
- 简单删行策略在高扰动比例下会删掉过多行导致无法训练（`EXPERIMENTS.md` 中 breast_cancer 的 strategy1 为空即此情况）。
- 类别列用 one-hot 编码，且词典只在干净训练集上拟合、训练/测试共用同一编码器（未见类别按全零处理）；高基数类别列（如 Adult 的 `native-country` 41 类）会增加特征维度，但不再有「序数假象」或「训练/测试编码不一致」。
- 拼写错误 / 模式违规只作用于字符串（类别）列：全数值数据集（如 breast_cancer）无字符串列，扰动后与原数据相同。
- 模式违规检测基于「格式频次」的启发式（无干净参照），极端扰动比例（≈0.5）下违规格式可能逼近主流格式而漏检，这与 CleanML 对清洗局限的结论一致。
- BClean 共现修复依赖属性间相关性：特征彼此独立（quality_demo）或类别列不足两列（movie）时无信号、退化为不修改；相关性存在但噪声较大时（restaurant）可能误改正确单元格，使下游 F1 不升反降——这是共现类方法的固有边界。

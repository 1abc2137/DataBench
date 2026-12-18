# 数据卡

本模块使用六份二分类数据集，统一约定目标列名为 `label`、取值 0/1。来源或许可不明者不进入发布包。

## quality_demo.csv（质量演示数据，合成）

- 数据集名称：quality_demo（质量演示数据）
- 本地版本号：`quality_demo_v1`
- 对应模块：`quality_impact`
- 获取或生成日期：2026-12-03（重做，见生成脚本）
- 维护人：第 3 组 quality_impact（陈宏波）

- 原始来源：项目自建合成样例，无外部来源。
- 下载链接或生成脚本：`modules/quality_impact/prepare_datasets.py`（`prepare_demo`，seed=42 确定性生成）。
- 许可证或使用条款：项目内教学用，无敏感信息，允许提交仓库。

| 文件 | 角色 | 行数 | 列数 | 大小 | 主键 |
| --- | --- | ---: | ---: | ---: | --- |
| `quality_demo.csv` | 小规模快速运行样例 | 800 | 7 | 17.5 KB | 无（加载时生成 `__row_id`） |

| 字段 | 类型 | 含义 | 允许缺失 | 示例 |
| --- | --- | --- | --- | --- |
| `age` | 数值 | 年龄 | 否 | 22 |
| `income` | 数值 | 收入 | 否 | 151 |
| `score` | 数值（浮点） | 得分 | 否 | -1.149 |
| `edu` | 类别 | 学历（high/mid/low） | 否 | low |
| `region` | 类别 | 地区（A/B/C） | 否 | A |
| `label` | 二分类 | 目标标签 | 否 | 0 |

- 标签定义：0/1 二分类，分布 0→402（50.3%）、1→398（49.7%）；标签由 `edu`（强类别）与 `income`（强数值）等特征合成决定，见 `prepare_datasets.prepare_demo`。
- 训练/测试划分：运行时 `train_test_split(test_size=0.25, stratify=label)`，随机种子可调。

## breast_cancer.csv（UCI Breast Cancer Wisconsin）

- 数据集名称：Breast Cancer Wisconsin (Diagnostic)
- 本地版本号：`breast_cancer_v1`
- 对应模块：`quality_impact`
- 获取或生成日期：2026-10-22
- 维护人：第 3 组 quality_impact（陈宏波）

- 原始来源：UCI Breast Cancer Wisconsin (Diagnostic)，经 scikit-learn `load_breast_cancer()` 离线导出。
- 原作者或机构：Dr. William H. Wolberg 等，University of Wisconsin。
- 下载链接或生成脚本：`modules/quality_impact/prepare_datasets.py`（`prepare_breast_cancer`，完全离线、幂等）。
- 许可证或使用条款：随 scikit-learn 分发（BSD-3-Clause）；UCI 原始数据可教学使用。
- 是否允许重新分发：允许（121 KB，随仓库提交）。

| 文件 | 角色 | 行数 | 列数 | 大小 | 主键 |
| --- | --- | ---: | ---: | ---: | --- |
| `breast_cancer.csv` | 公开二分类数据 | 569 | 31 | 122 KB | 无 |

- 字段：30 个数值特征（mean/texture/perimeter/area 等的 mean/error/worst 三组），加 `label`。
- 标签定义：0=恶性（malignant）、1=良性（benign）。

## adult.csv（UCI Adult 人口收入）

- 数据集名称：Adult（Census Income，人口普查收入预测）
- 本地版本号：`adult_v1`
- 对应模块：`quality_impact`
- 获取或生成日期：2026-10-22
- 维护人：第 3 组 quality_impact（陈宏波）

- 原始来源：UCI Adult。
- 下载链接或生成脚本：`modules/quality_impact/prepare_datasets.py`（`prepare_adult`），URL `https://archive.ics.uci.edu/ml/machine-learning-databases/adult/adult.data`。
- 原作者或机构：Ronny Kohavi 与 Barry Becker，1996。
- 许可证或使用条款：UCI 公开数据集，可教学使用。
- 是否允许重新分发：**否**（3.1 MB，已加入 `.gitignore`，组员用脚本重新生成）。

| 文件 | 角色 | 行数 | 列数 | 大小 | 主键 |
| --- | --- | ---: | ---: | ---: | --- |
| `adult.csv` | 公开二分类数据 | 30,162 | 15 | 3.1 MB | 无 |

- 字段：14 个特征（`age`、`workclass`、`fnlwgt`、`education`、`education-num`、`marital-status`、`occupation`、`relationship`、`race`、`sex`、`capital-gain`、`capital-loss`、`hours-per-week`、`native-country`）加 `label`。
- 标签定义：0=收入 ≤50K、1=收入 >50K（由 `income` 映射）。
- 预处理：跳过 `?` 缺失行、去首尾空白、`income` 映射为 0/1，原始 32,561 行 → 30,162 行。

## movie.csv（CleanML Movie 真实重复数据集）

- 数据集名称：Movie（CleanML 真实重复数据集，IMDb 电影）
- 本地版本号：`movie_v1`
- 对应模块：`quality_impact`
- 获取或生成日期：2026-11-20
- 维护人：第 3 组 quality_impact（陈宏波）

- 原始来源：CleanML (ICDE 2021) Movie 数据集，经 Kaggle 镜像 `nguyenhonganh888/cleanml-datasets-2020` 下载。
- 下载链接或生成脚本：`modules/quality_impact/prepare_datasets.py`（`prepare_movie`，从 `datasets/cleanml/Movie/raw/raw.csv` 生成）。
- 原作者或机构：CleanML 论文作者（南洋理工等），数据来自 IMDb/TMDB。
- 许可证或使用条款：CleanML 公开数据集，可教学使用。
- 是否允许重新分发：**否**（`datasets/cleanml/` 与 `movie.csv` 均已加入 `.gitignore`，组员用脚本重新生成）。

| 文件 | 角色 | 行数 | 列数 | 大小 | 主键 |
| --- | --- | ---: | ---: | ---: | --- |
| `movie.csv` | 公开二分类数据（真实重复） | 9,329 | 7 | 315 KB | 无 |

- 字段：6 个特征（`budget` 预算、`language` 语言、`duration` 时长、`year` 年份、`vote_count` 票数、`score` 评分）加 `label`。
- 标签定义：0/1 二分类，分布 0→5930（63.5%）、1→3399（36.5%）。
- 预处理：`genres` 重命名为 `label`；去掉 `title` 文本标识列（合成扰动流水线对文本做整数编码会当成有序标量，语义错误，CleanML 原实验对 `title` 走 TF-IDF）。
- 说明：这是 CleanML 的「重复记录」场景真实数据（`title` 存在真实重复，`language` 列含 `en`/`English` 等同义不一致值），放入合成扰动实验便于在更大规模真实数据上观察扰动与清洗效果。

## airbnb.csv（CleanML Airbnb 真实重复数据集）

- 数据集名称：Airbnb（CleanML 真实重复数据集，房屋短租）
- 本地版本号：`airbnb_v1`
- 对应模块：`quality_impact`
- 获取或生成日期：2026-11-20
- 维护人：第 3 组 quality_impact（陈宏波）

- 原始来源：CleanML (ICDE 2021) Airbnb 数据集，经 Kaggle 镜像 `nguyenhonganh888/cleanml-datasets-2020` 下载。
- 下载链接或生成脚本：`modules/quality_impact/prepare_datasets.py`（`prepare_airbnb`，从 `datasets/cleanml/Airbnb/raw/raw.csv` 生成）。
- 许可证或使用条款：CleanML 公开数据集，可教学使用。
- 是否允许重新分发：**否**（`datasets/cleanml/` 与 `airbnb.csv` 均已加入 `.gitignore`）。

| 文件 | 角色 | 行数 | 列数 | 大小 | 主键 |
| --- | --- | ---: | ---: | ---: | --- |
| `airbnb.csv` | 公开二分类数据（真实重复） | 26,292 | 39 | 6.5 MB | 无 |

- 字段：38 个结构化特征（房屋属性 `Bathrooms/Bedrooms/Beds/NumGuests/NumReviews/Price`、地理位置 `latitude/longitude/zipcode`、社区统计 `pop2016/median house value/...` 等）加 `label`。
- 标签定义：0/1 二分类，1→17848（`Rating=Y` 高评分）、0→8444（`Rating=N`）。
- 预处理：`Rating` Y/N 映射为 0/1；去掉 `LocationName` 地名标识列；剔除任一特征为空的记录，原始 33,145 行 → 26,292 行。

## restaurant.csv（CleanML Restaurant 真实重复数据集）

- 数据集名称：Restaurant（CleanML 真实重复数据集，餐厅）
- 本地版本号：`restaurant_v1`
- 对应模块：`quality_impact`
- 获取或生成日期：2026-11-20
- 维护人：第 3 组 quality_impact（陈宏波）

- 原始来源：CleanML (ICDE 2021) Restaurant 数据集，经 Kaggle 镜像下载。
- 下载链接或生成脚本：`modules/quality_impact/prepare_datasets.py`（`prepare_restaurant`）。
- 许可证或使用条款：CleanML 公开数据集，可教学使用。
- 是否允许重新分发：**否**（已加入 `.gitignore`）。

| 文件 | 角色 | 行数 | 列数 | 大小 | 主键 |
| --- | --- | ---: | ---: | ---: | --- |
| `restaurant.csv` | 公开二分类数据（真实重复） | 12,007 | 6 | 307 KB | 无 |

- 字段：5 个结构化特征（`city`、`state`、`zipCode`、`ratingValue`、`cuisine` 主菜系）加 `label`。
- 标签定义：0/1 二分类，1→7526、0→4481。
- 预处理：`priceRange` 重命名为 `label`；去掉自由文本/标识列（`name`/`streetAddress`/`telephone`/`website`/`neighborhood`）；从 `categories` 提取主菜系（逗号分隔第一项，前 30 类 + Other）。
- 说明：去掉 `name`/`telephone` 等标识列后，结构化特征较粗，大量餐厅在特征空间完全相同，因此重复检测（尤其近似去重/ZeroER）会比较激进——这是粗粒度特征下的真实表现，也是 CleanML 论文「重复清洗多为负向/不显著影响」的一个例证。

## 通用说明

- 加载后由 `core.datasets.load_csv` 统一注入 `__row_id`，模型与页面均不使用该列。
- 六份数据均为二分类、无冲突标签；不含个人身份信息（Adult 已匿名化）。
- CleanML 的 Citation 数据集未加入：它只有 `CS`（标签）与 `title`（文本）两列，去掉文本标识列后无任何结构化特征，无法注入缺失/离群/重复扰动。
- 复现命令：`uv run python modules/quality_impact/prepare_datasets.py`（幂等，已存在则跳过）。

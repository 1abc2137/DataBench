"""生成 quality_impact 模块使用的公开数据集 CSV。

一次性准备脚本：把两个公开二分类数据集转成统一格式，落到
``datasets/samples/`` 下，供页面直接加载、实验可复现。

- breast_cancer.csv：Breast Cancer Wisconsin (Diagnostic)，来自 scikit-learn
  内置 ``load_breast_cancer()``（569 行，30 个数值特征，标签 0=恶性 / 1=良性）。
  完全离线、结果确定，不依赖网络。

- adult.csv：UCI Adult（Census Income，人口普查收入预测），
  https://archive.ics.uci.edu/ml/machine-learning-databases/adult/adult.data
  （训练集 32561 行，14 个特征，标签 0=<=50K / 1=>50K）。
  预处理：跳过缺失值 ``?`` 所在行、去首尾空白、``income`` 映射为 0/1。

- movie.csv：CleanML 真实重复数据集 Movie（IMDb 电影），
  来自 ``datasets/cleanml/Movie/raw/raw.csv``（Kaggle 镜像下载）。标签列 ``genres``（二分类 0/1）。
  预处理：``genres`` 重命名为 ``label``，去掉 ``title`` 文本标识列
  （合成扰动流水线对文本用整数编码会当成有序标量，语义错误）。

- airbnb.csv：CleanML 真实重复数据集 Airbnb（房屋短租），
  来自 ``datasets/cleanml/Airbnb/raw/raw.csv``。标签列 ``Rating``（Y/N）映射为
  0/1；去掉 ``LocationName`` 地名标识列；剔除任一特征为空的记录。

- restaurant.csv：CleanML 真实重复数据集 Restaurant（餐厅），
  来自 ``datasets/cleanml/Restaurant/raw/raw.csv``。标签列 ``priceRange``
  （二分类 0/1）重命名为 ``label``；去掉自由文本/标识列（name / streetAddress /
  telephone / website / neighborhood），从 ``categories`` 提取主菜系（前 30 类 + Other），
  保留 city / state / zipCode / ratingValue / cuisine。

> CleanML 的 Citation 数据集**不加入**合成扰动实验：它只有 ``CS``（标签）和
> ``title``（文本）两列，去掉文本标识列后没有任何结构化特征，无法注入缺失/离群/
> 重复扰动（该数据集只适合 TF-IDF 文本分类）。

统一约定（与模块其余数据一致）：目标列名为 ``label``，二分类 0/1。

脚本幂等：目标 CSV 已存在时跳过，重复运行不会重下网络数据。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.datasets import load_breast_cancer

SAMPLES = Path(__file__).resolve().parents[2] / 'datasets' / 'samples'

ADULT_URL = 'https://archive.ics.uci.edu/ml/machine-learning-databases/adult/adult.data'
ADULT_COLS = [
    'age', 'workclass', 'fnlwgt', 'education', 'education-num',
    'marital-status', 'occupation', 'relationship', 'race', 'sex',
    'capital-gain', 'capital-loss', 'hours-per-week', 'native-country', 'income',
]


def _write(df: pd.DataFrame, name: str) -> None:
    path = SAMPLES / name
    if path.exists():
        print(f'跳过（已存在）：{path.name}（{len(df)} 行）')
        return
    df.to_csv(path, index=False)
    print(f'已生成：{path.name}（{len(df)} 行 × {len(df.columns)} 列）')


def prepare_demo(seed: int = 42, n: int = 800) -> None:
    """生成 quality_demo.csv（合成演示数据，确定性可复现）。

    设计要点：标签同时由**强类别列**（edu）与**强数值列**（income）驱动，region 为
    次强类别信号、score 为次强数值信号、age 无信号。这样两类扰动都能干净地演示
    「数据质量 → 模型性能」的因果链：类别错误（typo / pattern_violation 的取值错位）
    与数值错误（missing / outlier）都会明显降低下游 F1。

    （旧版 demo 的 label 由 income 单一主导、edu/region 沦为噪声，导致类别列被污染
    后 F1 不降反升——这正是本次重做的原因。）

    logit = 2.5·edu(−1/0/+1) + 0.9·region(+1/0/−1) + 1.5·income_z + 0.8·score_z
    """
    rng = np.random.default_rng(seed)
    edu = rng.choice(['low', 'mid', 'high'], size=n)
    region = rng.choice(['A', 'B', 'C'], size=n)

    edu_effect = np.select(
        [edu == 'low', edu == 'mid', edu == 'high'], [-1.0, 0.0, 1.0], default=0.0)
    region_effect = np.select(
        [region == 'A', region == 'B', region == 'C'], [1.0, 0.0, -1.0], default=0.0)

    age = rng.integers(18, 71, size=n).astype(int)                 # 无信号
    income = rng.normal(120.0, 40.0, size=n).clip(40.0, 250.0)     # 弱正信号
    score = rng.normal(0.0, 1.0, size=n)                           # 弱信号

    inc_z = (income - income.mean()) / income.std()
    score_z = (score - score.mean()) / score.std()

    logit = (2.5 * edu_effect + 0.9 * region_effect
             + 1.5 * inc_z + 0.8 * score_z)
    p = 1.0 / (1.0 + np.exp(-logit))
    label = (rng.random(n) < p).astype(int)

    df = pd.DataFrame({
        'age': age,
        'income': income.round(0).astype(int),
        'score': score.round(3),
        'edu': edu,
        'region': region,
        'label': label,
    })
    path = SAMPLES / 'quality_demo.csv'
    df.to_csv(path, index=False)
    print(f'已生成：{path.name}（{len(df)} 行 × {len(df.columns)} 列，'
          f'label 正例率 {label.mean():.3f}）')


def prepare_breast_cancer() -> None:
    data = load_breast_cancer()
    df = pd.DataFrame(data.data, columns=data.feature_names)
    df['label'] = data.target
    _write(df, 'breast_cancer.csv')


def prepare_adult() -> None:
    if (SAMPLES / 'adult.csv').exists():
        print(f'跳过（已存在）：adult.csv')
        return
    adult = pd.read_csv(
        ADULT_URL, header=None, names=ADULT_COLS,
        skipinitialspace=True, na_values='?',
    )
    for col in adult.select_dtypes(include='object').columns:
        adult[col] = adult[col].str.strip()
    adult = adult.dropna().reset_index(drop=True)
    adult['label'] = (adult['income'] == '>50K').astype(int)
    adult = adult.drop(columns=['income'])
    _write(adult, 'adult.csv')


def prepare_movie() -> None:
    """从 CleanML 真实 Movie 数据集生成 movie.csv（供合成扰动实验用）。

    CleanML Movie 原始数据在 ``datasets/cleanml/Movie/raw/raw.csv``，标签列名为
    ``genres``（二分类 0/1）。此处重命名 ``genres``→``label`` 以符合模块约定，并
    去掉 ``title``（文本标识列——合成扰动流水线的 ``to_matrix`` 会对文本做整数
    编码、当成有序标量，语义错误；CleanML 原实验对 title 走 TF-IDF，本流水线不支持）。
    其余字段 budget / language / duration / year / vote_count / score 保留。
    """
    raw_path = Path(__file__).resolve().parents[2] / 'datasets' / 'cleanml' / 'Movie' / 'raw' / 'raw.csv'
    if not raw_path.exists():
        print(f'跳过（缺少 CleanML 原始数据）：{raw_path}')
        return
    raw = pd.read_csv(raw_path, keep_default_na=False)
    if 'genres' not in raw.columns or 'label' in raw.columns:
        raise ValueError('CleanML Movie 数据格式与预期不符')
    movie = raw.drop(columns=['title']).rename(columns={'genres': 'label'})
    _write(movie, 'movie.csv')


def prepare_airbnb() -> None:
    """从 CleanML 真实 Airbnb 数据集生成 airbnb.csv（供合成扰动实验用）。

    CleanML Airbnb 原始数据在 ``datasets/cleanml/Airbnb/raw/raw.csv``，标签列
    ``Rating``（Y/N 二分类）。此处把 ``Rating`` 映射为 0/1，去掉 ``LocationName``
    （地名标识列，与 movie 的 title 同理），并剔除任一特征为空的记录。
    """
    raw_path = Path(__file__).resolve().parents[2] / 'datasets' / 'cleanml' / 'Airbnb' / 'raw' / 'raw.csv'
    if not raw_path.exists():
        print(f'跳过（缺少 CleanML 原始数据）：{raw_path}')
        return
    raw = pd.read_csv(raw_path, keep_default_na=False)
    if 'Rating' not in raw.columns:
        raise ValueError('CleanML Airbnb 数据格式与预期不符')
    df = raw.drop(columns=['LocationName'])
    df['label'] = (df['Rating'] == 'Y').astype(int)
    df = df.drop(columns=['Rating'])
    feats = [c for c in df.columns if c != 'label']
    df = df[(df[feats] != '').all(axis=1)].reset_index(drop=True)
    _write(df, 'airbnb.csv')


def prepare_restaurant() -> None:
    """从 CleanML 真实 Restaurant 数据集生成 restaurant.csv（供合成扰动实验用）。

    CleanML Restaurant 原始数据在 ``datasets/cleanml/Restaurant/raw/raw.csv``，标签
    列 ``priceRange``（二分类 0/1）。此处重命名为 ``label``，去掉自由文本/标识列
    （name / streetAddress / telephone / website / neighborhood），并从 ``categories``
    提取「主菜系」作为有界类别特征（取逗号分隔第一项，按出现频次保留前 30 类、其余
    归为 Other），保留 city / state / zipCode / ratingValue。这样避免只保留 4 个粗粒度
    位置特征时大量行完全相同（导致去重误删 80% 行），又不会引入高基数自由文本。
    """
    raw_path = Path(__file__).resolve().parents[2] / 'datasets' / 'cleanml' / 'Restaurant' / 'raw' / 'raw.csv'
    if not raw_path.exists():
        print(f'跳过（缺少 CleanML 原始数据）：{raw_path}')
        return
    raw = pd.read_csv(raw_path, keep_default_na=False)
    if 'priceRange' not in raw.columns:
        raise ValueError('CleanML Restaurant 数据格式与预期不符')

    drop = ['name', 'streetAddress', 'telephone', 'website', 'neighborhood']
    df = raw.drop(columns=[c for c in drop if c in raw.columns])
    primary = df['categories'].str.split(',').str[0].str.strip()
    top30 = primary.value_counts().head(30).index
    df['cuisine'] = primary.where(primary.isin(top30), 'Other')
    df = df.drop(columns=['categories']).rename(columns={'priceRange': 'label'})
    feats = [c for c in df.columns if c != 'label']
    df = df[(df[feats] != '').all(axis=1)].reset_index(drop=True)
    _write(df, 'restaurant.csv')


def main() -> None:
    SAMPLES.mkdir(parents=True, exist_ok=True)
    prepare_demo()
    prepare_breast_cancer()
    prepare_adult()
    prepare_movie()
    prepare_airbnb()
    prepare_restaurant()


if __name__ == '__main__':
    main()

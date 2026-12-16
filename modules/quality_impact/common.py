"""quality_impact 组共享框架：扰动器 + 清洗器 + 统一实验编排。

借鉴 CleanML 的「错误类型 × 清洗策略」矩阵，把缺失 / 离群 / 重复三种
错误类型的扰动、清洗和下游评估收敛到同一套接口，供各算法包薄封装复用。

关键约束（任务书「不做事项」）：
- 只污染 / 清洗训练集，测试集全程干净；
- 插补 / 截断的统计量（中位数 / 众数 / 分位数）只用训练集拟合。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest, RandomForestClassifier
from sklearn.experimental import enable_iterative_imputer  # noqa: F401  # 启用 IterativeImputer
from sklearn.impute import IterativeImputer, KNNImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from core.base import AlgorithmResult
from core.datasets import load_csv

CLASSIFIERS = {
    'logreg': lambda seed=0: make_pipeline(
        StandardScaler(),
        LogisticRegression(max_iter=1000, random_state=seed, class_weight='balanced'),
    ),
    'random_forest': lambda seed=0: RandomForestClassifier(
        n_estimators=50, random_state=seed, n_jobs=-1, class_weight='balanced'
    ),
}


def _feature_cols(df: pd.DataFrame, target: str) -> list[str]:
    return [c for c in df.columns if c not in (target, '__row_id')]


def numeric_columns(df: pd.DataFrame, target: str) -> list[str]:
    """识别数值特征列（能被解析成数值的列）。"""
    return [c for c in _feature_cols(df, target) if pd.to_numeric(df[c], errors='coerce').notna().any()]


def split_dataframe(df: pd.DataFrame, target: str, seed: int = 0, test_size: float = 0.25):
    """按固定种子划分原始 DataFrame（先划分再扰动，保证测试集干净）。"""
    train_df, test_df = train_test_split(df, test_size=test_size, random_state=seed, stratify=df[target])
    return train_df.reset_index(drop=True), test_df.reset_index(drop=True)


def fit_encoder(df: pd.DataFrame, target: str) -> dict[str, object]:
    """在训练集上拟合编码规则：数值列标记为 numeric，类别列记录其类别集合。"""
    X = df.drop(columns=[target, '__row_id'], errors='ignore')
    spec: dict[str, object] = {}
    for col in X.columns:
        numeric = pd.to_numeric(X[col], errors='coerce')
        if numeric.notna().any():
            spec[col] = 'numeric'
        else:
            spec[col] = pd.CategoricalDtype(categories=pd.Categorical(X[col].astype('object')).categories)
    return spec


def transform(df: pd.DataFrame, target: str, spec: dict[str, object]) -> tuple[pd.DataFrame, np.ndarray]:
    """按已拟合的编码规则转换数据；未在训练集出现过的类别编码为 -1。"""
    X = df.drop(columns=[target, '__row_id'], errors='ignore')
    encoded = pd.DataFrame(index=X.index)
    for col, rule in spec.items():
        if rule == 'numeric':
            encoded[col] = pd.to_numeric(X[col], errors='coerce')
        else:
            encoded[col] = X[col].astype(rule).cat.codes
    y = pd.to_numeric(df[target], errors='coerce').astype(int).to_numpy()
    return encoded, y


def to_matrix(df: pd.DataFrame, target: str) -> tuple[pd.DataFrame, np.ndarray]:
    """兼容旧接口：在传入数据上拟合编码并立即转换（不保证与其它批次一致）。"""
    return transform(df, target, fit_encoder(df, target))


def evaluate(model, X_test, y_test) -> dict[str, float]:
    pred = model.predict(X_test)
    return {
        'accuracy': float(accuracy_score(y_test, pred)),
        'precision': float(precision_score(y_test, pred, zero_division=0)),
        'recall': float(recall_score(y_test, pred, zero_division=0)),
        'f1': float(f1_score(y_test, pred, zero_division=0)),
    }


def train_eval(
    X_train, y_train, X_test, y_test, classifier: str = 'logreg', seed: int = 0
) -> dict[str, float]:
    model = CLASSIFIERS[classifier](seed)
    model.fit(X_train, y_train)
    return evaluate(model, X_test, y_test)


# ---------------------------------------------------------------------------
# 扰动器：签名 perturb(train_df, target, rate, seed) -> polluted_df
# ---------------------------------------------------------------------------

def inject_missing(df: pd.DataFrame, target: str, rate: float, seed: int) -> pd.DataFrame:
    """对每列特征按 rate 注入缺失值（NaN）。"""
    rng = np.random.default_rng(seed)
    polluted = df.copy()
    for col in _feature_cols(df, target):
        mask = rng.random(len(polluted)) < rate
        polluted.loc[mask, col] = np.nan
    return polluted


def inject_outlier(df: pd.DataFrame, target: str, rate: float, seed: int) -> pd.DataFrame:
    """对数值特征列按 rate 注入极端离群值（该列 mean ± 5*std）。"""
    rng = np.random.default_rng(seed)
    polluted = df.copy()
    for col in numeric_columns(df, target):
        vals = pd.to_numeric(polluted[col], errors='coerce').astype(float).to_numpy()
        mean, std = vals.mean(), vals.std()
        if pd.isna(std) or std == 0:
            continue
        mask = rng.random(len(vals)) < rate
        if not mask.any():
            continue
        offset = rng.choice([-1.0, 1.0], size=int(mask.sum())) * 5.0 * std
        vals[mask] = mean + offset
        polluted[col] = vals
    return polluted


def inject_duplicate(df: pd.DataFrame, target: str, rate: float, seed: int) -> pd.DataFrame:
    """随机复制 rate 比例的行，把所有副本的标签翻转（制造冲突重复），最后打乱顺序。

    与“整行原样复制”不同，冲突标签让清洗不再是简单撤销：
    污染后的训练集里同一组特征带有两种标签，会明显拉低 F1；
    删除/聚合/保留最完整会随机保留原件或副本，投票按众数，四种策略因此出现差异。
    """
    rng = np.random.default_rng(seed)
    n_dup = int(round(len(df) * rate))
    if n_dup <= 0:
        return df.copy()

    labels = pd.to_numeric(df[target], errors='coerce').dropna()
    classes = sorted(labels.unique().tolist())
    if len(classes) != 2:
        raise ValueError('重复记录注入仅支持二分类标签')

    idx = rng.integers(0, len(df), size=n_dup)
    copies = df.iloc[idx].copy()
    copies[target] = pd.to_numeric(copies[target], errors='coerce').astype(int).map(
        lambda v: classes[1] if v == classes[0] else classes[0]
    ).to_numpy()

    merged = pd.concat([df, copies], ignore_index=True)
    order = rng.permutation(len(merged))
    return merged.iloc[order].reset_index(drop=True)


PERTURBERS = {
    'missing': inject_missing,
    'outlier': inject_outlier,
    'duplicate': inject_duplicate,
}

# ---------------------------------------------------------------------------
# 清洗器：签名 clean(polluted_df, target) -> cleaned_df（只用训练集统计量）
# ---------------------------------------------------------------------------

def drop_missing_rows(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """简单策略：删除含缺失值的行。"""
    return df.dropna(subset=_feature_cols(df, target))


def impute_median_dummy(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """论文方法 Median+Dummy：数值列中位数填充，类别列填 ``'missing'`` 哑变量。

    与 ``impute_median_mode`` 的区别在类别列：众数插补把缺失并入最常见的类别，
    哑变量则把“缺失”保留为一个独立取值，避免掩盖缺失本身的信息。
    """
    cleaned = df.copy()
    for col in _feature_cols(df, target):
        numeric = pd.to_numeric(cleaned[col], errors='coerce')
        if numeric.notna().any():
            cleaned[col] = numeric.fillna(numeric.median())
        else:
            cleaned[col] = cleaned[col].fillna('missing')
    return cleaned


def impute_median_mode(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """统计策略：数值列中位数填充，类别列众数填充。"""
    cleaned = df.copy()
    for col in _feature_cols(df, target):
        numeric = pd.to_numeric(cleaned[col], errors='coerce')
        if numeric.notna().any():
            cleaned[col] = numeric.fillna(numeric.median())
        else:
            mode = cleaned[col].mode()
            cleaned[col] = cleaned[col].fillna(mode.iloc[0] if not mode.empty else 'missing')
    return cleaned


def drop_outlier_rows(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """简单策略：删除数值列落在 [Q1-1.5IQR, Q3+1.5IQR] 之外的行。"""
    keep = pd.Series(True, index=df.index)
    for col in numeric_columns(df, target):
        vals = pd.to_numeric(df[col], errors='coerce').astype(float)
        q1, q3 = vals.quantile(0.25), vals.quantile(0.75)
        iqr = q3 - q1
        if pd.isna(iqr) or iqr == 0:
            continue
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        keep &= (vals >= lo) & (vals <= hi)
    return df[keep]


def winsorize_outliers(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """统计策略：把数值列截断到 [Q1-1.5IQR, Q3+1.5IQR] 边界（保留行数）。"""
    cleaned = df.copy()
    for col in numeric_columns(df, target):
        vals = pd.to_numeric(cleaned[col], errors='coerce').astype(float)
        q1, q3 = vals.quantile(0.25), vals.quantile(0.75)
        iqr = q3 - q1
        if pd.isna(iqr) or iqr == 0:
            continue
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        cleaned[col] = vals.clip(lo, hi)
    return cleaned


def drop_duplicate_rows(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """简单策略：删除完全重复的特征行（保留首条）。"""
    return df.drop_duplicates(subset=_feature_cols(df, target), keep='first')


def aggregate_duplicates(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """统计策略：把重复行聚合为一条（数值列取均值，类别列取首条）。"""
    feats = _feature_cols(df, target)
    num_cols = numeric_columns(df, target)
    cat_cols = [c for c in feats if c not in num_cols]
    pieces: list[pd.DataFrame] = []
    for _, group in df.groupby(feats, dropna=False, sort=False):
        if len(group) == 1:
            pieces.append(group)
            continue
        row: dict = {}
        for col in num_cols:
            row[col] = pd.to_numeric(group[col], errors='coerce').mean()
        for col in cat_cols:
            row[col] = group[col].iloc[0]
        row[target] = group[target].iloc[0]
        pieces.append(pd.DataFrame([row]))
    if not pieces:
        return df.iloc[0:0]
    result = pd.concat(pieces, ignore_index=True)
    return result.reindex(columns=feats + [target])


def _impute_numeric(df: pd.DataFrame, target: str, imputer) -> pd.DataFrame:
    """用 sklearn imputer 插补数值列，类别列用众数填充（复杂策略共用）。"""
    cleaned = df.copy()
    feats = _feature_cols(df, target)
    num_cols = [c for c in feats if pd.to_numeric(cleaned[c], errors='coerce').notna().any()]
    cat_cols = [c for c in feats if c not in num_cols]
    if num_cols and len(cleaned) >= 2:
        num = cleaned[num_cols].apply(pd.to_numeric, errors='coerce')
        if num.isna().any().any():
            filled = imputer.fit_transform(num)
            num = pd.DataFrame(filled, columns=num_cols, index=num.index)
        cleaned[num_cols] = num.fillna(num.median().fillna(0.0))
    for col in cat_cols:
        mode = cleaned[col].mode()
        cleaned[col] = cleaned[col].fillna(mode.iloc[0] if not mode.empty else 'missing')
    return cleaned


def knn_impute(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """复杂策略：K 近邻插补数值列。"""
    return _impute_numeric(df, target, KNNImputer(n_neighbors=3))


def iterative_impute(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """复杂策略：迭代回归插补（MICE 简化）数值列。"""
    return _impute_numeric(df, target, IterativeImputer(max_iter=10, random_state=0))


def isolation_forest_repair(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """复杂策略：孤立森林检测离群行，把检出行的数值列截断到 IQR 边界。"""
    num_cols = numeric_columns(df, target)
    if not num_cols or len(df) < 10:
        return winsorize_outliers(df, target)
    cleaned = df.copy()
    X = cleaned[num_cols].apply(pd.to_numeric, errors='coerce').fillna(0.0)
    flags = IsolationForest(random_state=0, n_estimators=100, contamination='auto').fit_predict(X)
    outlier_mask = flags == -1
    for col in num_cols:
        vals = pd.to_numeric(cleaned[col], errors='coerce').astype(float)
        q1, q3 = vals.quantile(0.25), vals.quantile(0.75)
        iqr = q3 - q1
        if pd.isna(iqr) or iqr == 0:
            continue
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        cleaned[col] = vals.where(~outlier_mask, vals.clip(lo, hi))
    return cleaned


def iterative_winsorize(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """复杂策略：迭代 IQR 截断，直到不再产生新离群值（最多 5 轮）。"""
    cleaned = df.copy()
    for _ in range(5):
        changed = False
        for col in numeric_columns(df, target):
            vals = pd.to_numeric(cleaned[col], errors='coerce').astype(float)
            q1, q3 = vals.quantile(0.25), vals.quantile(0.75)
            iqr = q3 - q1
            if pd.isna(iqr) or iqr == 0:
                continue
            lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            clipped = vals.clip(lo, hi)
            if not np.allclose(clipped.to_numpy(), vals.to_numpy(), equal_nan=True):
                cleaned[col] = clipped
                changed = True
        if not changed:
            break
    return cleaned


def _mode_or_first(series: pd.Series):
    """取众数；若为空（整列 NaN）则退回首条。"""
    mode = series.mode()
    return mode.iloc[0] if not mode.empty else series.iloc[0]


def vote_aggregate_duplicates(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """复杂策略：重复行聚合，数值列均值、类别列与标签列众数投票。"""
    feats = _feature_cols(df, target)
    num_cols = numeric_columns(df, target)
    cat_cols = [c for c in feats if c not in num_cols]
    pieces: list[pd.DataFrame] = []
    for _, group in df.groupby(feats, dropna=False, sort=False):
        if len(group) == 1:
            pieces.append(group)
            continue
        row: dict = {}
        for col in num_cols:
            row[col] = pd.to_numeric(group[col], errors='coerce').mean()
        for col in cat_cols:
            row[col] = _mode_or_first(group[col])
        row[target] = _mode_or_first(group[target])
        pieces.append(pd.DataFrame([row]))
    if not pieces:
        return df.iloc[0:0]
    return pd.concat(pieces, ignore_index=True).reindex(columns=feats + [target])


def keep_most_complete(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """复杂策略：每个重复组保留信息最完整（缺失最少）的一行。"""
    feats = _feature_cols(df, target)
    tagged = df.copy()
    tagged['_n_missing'] = tagged[feats].isna().sum(axis=1)
    return (
        tagged.sort_values('_n_missing', kind='stable')
        .drop_duplicates(subset=feats, keep='first')
        .drop(columns=['_n_missing'])
    )


_DITTO_DIR = Path(__file__).with_name('ditto')
_DITTO_CACHE: dict[str, object] = {}


def _load_ditto_manifest() -> dict[tuple, dict]:
    """数据集签名（特征列名集合）→ 重复组文件。"""
    if 'manifest' not in _DITTO_CACHE:
        with (_DITTO_DIR / 'manifest.json').open(encoding='utf-8') as fh:
            items = json.load(fh)
        _DITTO_CACHE['manifest'] = {
            tuple(sorted(item['columns'])): item for item in items
        }
    return _DITTO_CACHE['manifest']  # type: ignore[return-value]


def _load_ditto_groups(file_name: str) -> list[list[int]]:
    key = f'groups:{file_name}'
    if key not in _DITTO_CACHE:
        with (_DITTO_DIR / file_name).open(encoding='utf-8') as fh:
            _DITTO_CACHE[key] = json.load(fh)
    return _DITTO_CACHE[key]  # type: ignore[return-value]


def ditto_dedup(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """按 Ditto 预测出的重复组去重：每组保留第一条出现的行。

    重复组是离线实验针对具体数据集生成的，通过特征列名集合识别当前数据；
    识别不到（或行号越界）时原样返回，避免在其它数据上误删。
    """
    feats = tuple(sorted(_feature_cols(df, target)))
    entry = _load_ditto_manifest().get(feats)
    if entry is None:
        return df

    ids = pd.to_numeric(df['__row_id'], errors='coerce')
    if ids.isna().any() or ids.max() >= entry['rows']:
        return df

    groups = _load_ditto_groups(entry['file'])
    present = set(ids.astype(int))
    drop: set[int] = set()
    for group in groups:
        members = [i for i in group if i in present]
        if len(members) > 1:
            drop.update(members[1:])

    cleaned = df[~ids.astype(int).isin(drop)] if drop else df
    # 注入的副本与原件特征完全相同且共用 __row_id，按行号无法区分，
    # 因此再按特征做一次完全重复删除，把副本一并清掉。
    return drop_duplicate_rows(cleaned, target)


CLEANERS = {
    'missing': [
        ('drop_rows', '删除缺失行', drop_missing_rows),
        ('impute', '中位数/众数插补', impute_median_mode),
        ('impute_dummy', '中位数+哑变量插补', impute_median_dummy),
        ('iterative_impute', '迭代回归插补', iterative_impute),
    ],
    'outlier': [
        ('drop_outliers', '删除离群行', drop_outlier_rows),
        ('winsorize', '离群值截断', winsorize_outliers),
        ('iso_forest', '孤立森林截断', isolation_forest_repair),
        ('iterative_winsorize', '迭代截断', iterative_winsorize),
    ],
    'duplicate': [
        ('drop_duplicates', '删除重复记录', drop_duplicate_rows),
        ('aggregate', '重复记录聚合', aggregate_duplicates),
        ('ditto_dedup', 'Ditto匹配+删除', ditto_dedup),
        ('keep_complete', '保留最完整记录', keep_most_complete),
    ],
}

_EMPTY_METRICS = {'accuracy': None, 'precision': None, 'recall': None, 'f1': None}


def _train_cleaned(cleaned_df, target, spec, X_test, y_test, classifier, seed: int = 0) -> dict[str, float | None]:
    if cleaned_df is None or len(cleaned_df) < 5:
        return dict(_EMPTY_METRICS)
    X, y = transform(cleaned_df, target, spec)
    if len(np.unique(y)) < 2:
        return dict(_EMPTY_METRICS)
    return train_eval(X, y, X_test, y_test, classifier, seed=seed)


def _quality_metrics(train_df, polluted_df, cleaned_dfs, target, error_type, rate) -> dict:
    feats = _feature_cols(polluted_df, target)
    metrics = {
        'error_rate': float(rate),
        'rows_clean': int(len(train_df)),
        'rows_polluted': int(len(polluted_df)),
    }
    for idx, cdf in enumerate(cleaned_dfs, start=1):
        metrics[f'rows_strategy{idx}'] = int(len(cdf))
    if error_type == 'missing':
        metrics['missing_rate'] = float(polluted_df[feats].isna().sum().sum() / (len(polluted_df) * len(feats)))
    elif error_type == 'duplicate':
        metrics['duplicate_rate'] = float(polluted_df.duplicated(subset=feats).sum() / len(polluted_df))
    return metrics


def _row_counter(df: pd.DataFrame, target: str) -> Counter:
    """把每行（特征 + 标签）计数，用于与干净训练集做多重集比较。"""
    feats = _feature_cols(df, target)
    return Counter(tuple(str(row[c]) for c in feats) + (str(row[target]),) for _, row in df.iterrows())


def _cleaning_quality(clean_ref: Counter, dirty: Counter, cleaned: pd.DataFrame, target: str) -> dict:
    """评估一次清洗：留下多少、留下的是不是真数据、删错多少、漏掉多少脏数据。"""
    got = _row_counter(cleaned, target)
    total = sum(got.values())
    clean_total = sum(clean_ref.values())
    dirty_total = sum(dirty.values())
    kept_clean = sum((got & clean_ref).values())
    return {
        'rows': int(total),
        'keep_rate': float(total / clean_total) if clean_total else None,
        'purity': float(kept_clean / total) if total else None,
        'lost_clean_rate': float((clean_total - kept_clean) / clean_total) if clean_total else None,
        'missed_dirty_rate': float(sum((got & dirty).values()) / dirty_total) if dirty_total else None,
    }


def _imputation_quality(train_df, polluted_df, cleaned_df, target) -> dict:
    """插补质量：只统计被注入缺失的格子，与注入前真值比较。

    - 数值列：归一化 MAE（绝对误差 / 该列标准差，再取平均）
    - 类别列：命中率（填对的比例）
    """
    feats = _feature_cols(polluted_df, target)
    truth = train_df.drop_duplicates('__row_id').set_index('__row_id')
    pred = cleaned_df.drop_duplicates('__row_id').set_index('__row_id')
    total_missing = 0
    evaluated = 0
    num_err = 0.0
    num_cells = 0
    cat_hits = 0
    cat_cells = 0

    for col in feats:
        mask = polluted_df[col].isna()
        if not mask.any():
            continue
        ids = polluted_df.loc[mask, '__row_id']
        total_missing += len(ids)
        present = ids[ids.isin(pred.index) & ids.isin(truth.index)]
        if present.empty:
            continue
        evaluated += len(present)
        t = truth.loc[present, col]
        p = pred.loc[present, col]
        t_num = pd.to_numeric(t, errors='coerce')
        if t_num.notna().any():
            std = pd.to_numeric(truth[col], errors='coerce').std()
            p_num = pd.to_numeric(p, errors='coerce')
            if pd.notna(std) and std > 0:
                err = (p_num - t_num).abs() / std
                num_err += float(err.fillna(1.0).sum())
                num_cells += len(present)
        else:
            cat_cells += len(present)
            cat_hits += int((p.astype(str) == t.astype(str)).sum())

    return {
        'impute_missing_cells': int(total_missing),
        'impute_evaluated_cells': int(evaluated),
        'impute_numeric_mae': float(num_err / num_cells) if num_cells else None,
        'impute_categorical_hit': float(cat_hits / cat_cells) if cat_cells else None,
    }


def run_quality_experiment(df, target, error_type, rate, seed, classifier) -> dict:
    """跑完整条件对比：clean / polluted / 全部清洗策略。"""
    if error_type not in PERTURBERS:
        raise ValueError(f'未知错误类型: {error_type}')
    if target not in df.columns:
        raise ValueError(f'目标列 {target!r} 不存在于数据中')

    train_df, test_df = split_dataframe(df, target, seed=seed)
    spec = fit_encoder(train_df, target)
    X_train, y_train = transform(train_df, target, spec)
    X_test, y_test = transform(test_df, target, spec)
    clean_ref = _row_counter(train_df, target)

    clean_metrics = train_eval(X_train, y_train, X_test, y_test, classifier, seed=seed)

    polluted_df = PERTURBERS[error_type](train_df, target, rate, seed)
    dirty = _row_counter(polluted_df, target) - clean_ref
    X_polluted, y_polluted = transform(polluted_df, target, spec)
    # polluted 条件不做规范清洗；缺失值用 0 填充仅为让模型可运行（语义见 metadata note）
    polluted_metrics = train_eval(X_polluted.fillna(0.0), y_polluted, X_test, y_test, classifier, seed=seed)

    strategies = CLEANERS[error_type]
    strategy_results: list[dict] = []
    cleaned_dfs: list[pd.DataFrame] = []
    comparisons = [
        {'condition': 'clean', **clean_metrics},
        {'condition': 'polluted', **polluted_metrics},
    ]
    downstream_metrics = {
        'clean_f1': clean_metrics['f1'],
        'polluted_f1': polluted_metrics['f1'],
    }
    cleaning_quality = {
        'clean': _cleaning_quality(clean_ref, dirty, train_df, target),
        'polluted': _cleaning_quality(clean_ref, dirty, polluted_df, target),
    }
    for idx, (key, label, fn) in enumerate(strategies, start=1):
        cleaned_df = fn(polluted_df, target)
        cleaned_dfs.append(cleaned_df)
        m = _train_cleaned(cleaned_df, target, spec, X_test, y_test, classifier, seed=seed)
        cond = f'strategy{idx}'
        strategy_results.append({'key': key, 'label': label, 'condition': cond})
        comparisons.append({'condition': cond, **m})
        cleaning_quality[cond] = _cleaning_quality(clean_ref, dirty, cleaned_df, target)
        if error_type == 'missing':
            cleaning_quality[cond].update(
                _imputation_quality(train_df, polluted_df, cleaned_df, target)
            )
        downstream_metrics[f'{cond}_f1'] = m['f1']

    return {
        'quality_metrics': _quality_metrics(train_df, polluted_df, cleaned_dfs, target, error_type, rate),
        'downstream_metrics': downstream_metrics,
        'comparisons': comparisons,
        'strategies': strategy_results,
        'cleaning_quality': cleaning_quality,
        'metadata': {
            'target': target,
            'error_type': error_type,
            'rate': rate,
            'seed': seed,
            'classifier': classifier,
            'strategies': [{'key': k, 'label': l} for k, l, _ in strategies],
            'note': 'polluted 条件对缺失值用 0 填充仅为让模型可运行，不视为规范清洗',
        },
    }


MAX_SEEDS = 10


def aggregate_multiseed(runs: list[dict]) -> dict[str, dict]:
    """把多次种子运行汇总为 {condition: {f1_mean, f1_std, f1_min, f1_max, n}}。"""
    conditions = [c['condition'] for c in runs[0]['comparisons']]
    summary: dict[str, dict] = {}
    for cond in conditions:
        values = [r['downstream_metrics'].get(f'{cond}_f1') for r in runs]
        values = [float(v) for v in values if v is not None]
        if not values:
            summary[cond] = {
                'f1_mean': None, 'f1_std': None, 'f1_min': None, 'f1_max': None, 'n': 0,
            }
            continue
        summary[cond] = {
            'f1_mean': float(np.mean(values)),
            'f1_std': float(np.std(values)),
            'f1_min': float(np.min(values)),
            'f1_max': float(np.max(values)),
            'n': len(values),
        }
    return summary


def build_algorithm_run(error_type: str, algorithm_id: str):
    """工厂：生成符合 AlgorithmResult 合约的 run(inputs, params)。

    ``params['n_seeds'] > 1`` 时按 ``seed, seed+1, ...`` 连续跑多次，并在
    ``predictions['multiseed']`` 中返回每个条件的 F1 均值、标准差和有效样本数。
    顶层 ``comparisons`` 始终是第一个种子的结果，因此 ``n_seeds=1`` 的数值与旧行为一致。
    """
    def run(inputs: dict, params: dict) -> AlgorithmResult:
        dataset_path = inputs.get('dataset_path')
        if not isinstance(dataset_path, str) or not dataset_path.strip():
            raise ValueError('inputs.dataset_path must be a non-empty path')
        target = params.get('target', 'label')
        rate = float(params.get('rate', 0.1))
        seed = int(params.get('seed', 0))
        classifier = params.get('classifier', 'logreg')
        n_seeds = max(1, min(MAX_SEEDS, int(params.get('n_seeds', 1))))
        seeds = [seed + i for i in range(n_seeds)]

        df = load_csv(dataset_path)
        runs = [
            run_quality_experiment(df, target, error_type, rate, current_seed, classifier)
            for current_seed in seeds
        ]
        payload = runs[0]

        return AlgorithmResult(
            task_type='quality_impact',
            algorithm=algorithm_id,
            predictions={
                'quality_metrics': payload['quality_metrics'],
                'downstream_metrics': payload['downstream_metrics'],
                'comparisons': payload['comparisons'],
                'strategies': payload['strategies'],
                'cleaning_quality': payload['cleaning_quality'],
                'multiseed': aggregate_multiseed(runs),
            },
            metrics=payload['downstream_metrics'],
            metadata={**payload['metadata'], 'n_seeds': n_seeds, 'seeds': seeds},
        ).validate()

    return run

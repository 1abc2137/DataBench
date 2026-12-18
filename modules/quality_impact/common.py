"""quality_impact 组共享框架：扰动器 + 清洗器 + 统一实验编排。

借鉴 CleanML 的「错误类型 × 清洗策略」矩阵，把缺失 / 离群 / 重复 / 拼写错误 /
模式违规五种错误类型的扰动、清洗和下游评估收敛到同一套接口，供各算法包薄封装复用。

关键约束（任务书「不做事项」）：
- 只污染 / 清洗训练集，测试集全程干净；
- 插补 / 截断的统计量（中位数 / 众数 / 分位数）只用训练集拟合。
"""

from __future__ import annotations

import json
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
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from core.base import AlgorithmResult
from core.datasets import load_csv

CLASSIFIERS = {
    'logreg': lambda: make_pipeline(
        StandardScaler(), LogisticRegression(max_iter=1000, random_state=0, class_weight='balanced')
    ),
    'random_forest': lambda: RandomForestClassifier(
        n_estimators=50, random_state=0, n_jobs=-1, class_weight='balanced'
    ),
}


def _feature_cols(df: pd.DataFrame, target: str) -> list[str]:
    return [c for c in df.columns if c not in (target, '__row_id')]


def numeric_columns(df: pd.DataFrame, target: str) -> list[str]:
    """识别数值特征列（数值 dtype，或绝大多数值能解析成数值的对象列）。"""
    return [c for c in _feature_cols(df, target) if _is_numeric_series(df[c])]


def categorical_columns(df: pd.DataFrame, target: str) -> list[str]:
    """识别类别 / 字符串特征列（非数值列）。"""
    return [c for c in _feature_cols(df, target) if not _is_numeric_series(df[c])]


_NUMERIC_PARSE_RATIO = 0.8


def _is_numeric_series(series: pd.Series) -> bool:
    """一列是否应作为数值列处理。对少量「像数字」的脏值（拼写错误/模式违规
    注入的纯数字串）鲁棒：只有数值 dtype、或非空值里 ≥80% 能解析成数值才算数值列。"""
    if pd.api.types.is_numeric_dtype(series.dtype):
        return True
    parsed = pd.to_numeric(series, errors='coerce')
    valid = parsed.notna()
    if not valid.any():
        return False
    return float(valid.mean()) >= _NUMERIC_PARSE_RATIO


def split_dataframe(df: pd.DataFrame, target: str, seed: int = 0, test_size: float = 0.25):
    """按固定种子划分原始 DataFrame（先划分再扰动，保证测试集干净）。"""
    train_df, test_df = train_test_split(df, test_size=test_size, random_state=seed, stratify=df[target])
    return train_df.reset_index(drop=True), test_df.reset_index(drop=True)


class _MatrixEncoder:
    """在干净训练集上拟合的特征编码器：数值列转 float、类别列 one-hot（共享词典）。

    one-hot 词典只在干净训练集上 fit，训练集与测试集共用同一个编码器，避免
    「同一类别在训练/测试两边的码对不上」。transform 时未见过的类别（拼写错误 /
    模式违规注入的新值、缺失值）按 handle_unknown='ignore' 编码为全零向量——
    语义上等价于「该单元格的类别信号丢失」。
    """

    def __init__(self, num_cols: list[str], cat_cols: list[str], ohe: OneHotEncoder | None):
        self.num_cols = num_cols
        self.cat_cols = cat_cols
        self.ohe = ohe

    def transform(self, df: pd.DataFrame, target: str) -> tuple[pd.DataFrame, np.ndarray]:
        pieces: list[pd.DataFrame] = []
        if self.num_cols:
            X_num = pd.DataFrame(index=df.index)
            for c in self.num_cols:
                X_num[c] = pd.to_numeric(df[c], errors='coerce')
            pieces.append(X_num)
        if self.cat_cols and self.ohe is not None:
            X_cat = df[self.cat_cols].astype(object).copy()
            for c in self.cat_cols:
                X_cat[c] = X_cat[c].fillna(_NA_TOKEN)
            onehot = self.ohe.transform(X_cat)
            names = self.ohe.get_feature_names_out(self.cat_cols)
            pieces.append(pd.DataFrame(onehot, columns=names, index=df.index))
        if not pieces:
            X = pd.DataFrame(index=df.index)
        elif len(pieces) == 1:
            X = pieces[0]
        else:
            X = pd.concat(pieces, axis=1)
        y = pd.to_numeric(df[target], errors='coerce').astype(int).to_numpy()
        return X, y


def fit_matrix_encoder(train_df: pd.DataFrame, target: str) -> _MatrixEncoder:
    """在干净训练集上拟合编码器（类别列 one-hot 词典只在训练集上 fit，不泄漏测试集）。"""
    feats = _feature_cols(train_df, target)
    cat_cols = [c for c in feats if not _is_numeric_series(train_df[c])]
    num_cols = [c for c in feats if _is_numeric_series(train_df[c])]
    ohe = None
    if cat_cols:
        X_cat = train_df[cat_cols].astype(object).copy()
        for c in cat_cols:
            X_cat[c] = X_cat[c].fillna(_NA_TOKEN)
        ohe = OneHotEncoder(handle_unknown='ignore', sparse_output=False, dtype=float)
        ohe.fit(X_cat)
    return _MatrixEncoder(num_cols, cat_cols, ohe)


def evaluate(model, X_test, y_test) -> dict[str, float]:
    pred = model.predict(X_test)
    return {
        'accuracy': float(accuracy_score(y_test, pred)),
        'precision': float(precision_score(y_test, pred, zero_division=0)),
        'recall': float(recall_score(y_test, pred, zero_division=0)),
        'f1': float(f1_score(y_test, pred, zero_division=0)),
    }


def train_eval(X_train, y_train, X_test, y_test, classifier: str = 'logreg') -> dict[str, float]:
    model = CLASSIFIERS[classifier]()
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


# ---------------------------------------------------------------------------
# 重复污染与近似重复检测的调参（内部常数，不暴露到页面）
# 语义：复制部分实体，副本分「精确副本」与「脏副本（近似重复）」两类，
# 这样精确去重只能修复精确副本，只有相似度匹配能修复脏副本。
# ---------------------------------------------------------------------------
_DUP_DIRTY_PROB = 0.6        # 每个副本是「脏副本」的概率，其余为精确副本
_DUP_CORRUPT_FRAC = 0.25     # 脏副本被污染的特征列占比
_DUP_NOISE_SCALE = 5.0       # 数值列噪声尺度（× 列标准差，模拟「录入错/错位」的粗大误差）
_DUP_SIM_THRESHOLD = 0.6     # 近似重复判定：两行加权列一致比例阈值
_DUP_BLOCKING_MIN_CARD = 20  # blocking 用类别列的最低基数
_DUP_BRUTE_MAX = 2000        # 行数不超过该值用两两比对，否则 blocking
_DUP_BUCKET_CAP = 200        # blocking 单桶最大行数（跳过超大桶，防零膨胀列爆炸）
_NA_TOKEN = '__quality_impact_na__'


def inject_duplicate(df: pd.DataFrame, target: str, rate: float, seed: int) -> pd.DataFrame:
    """注入「重复记录」错误：复制 rate 比例的实体，副本分两类——

    - 精确副本（概率 1-_DUP_DIRTY_PROB）：简单的重复录入；
    - 脏副本（概率 _DUP_DIRTY_PROB）：近似重复，若干字段被污染（数值加噪声、
      类别换成该列另一个取值），标签不变。

    这样不同清洗策略会真正分化：精确去重只修复精确副本，近似重复匹配才能修复脏副本。
    """
    rng = np.random.default_rng(seed)
    n = len(df)
    n_dup = min(int(round(n * rate)), n)
    if n_dup <= 0:
        return df.copy()

    feats = _feature_cols(df, target)
    num_cols = numeric_columns(df, target)

    # 不放回抽样源行，保证每条实体至多被复制一次
    src_idx = rng.choice(n, size=n_dup, replace=False)
    copies = df.iloc[src_idx].reset_index(drop=True).copy()

    # 数值列标准差只用训练集（df 即训练集）拟合
    num_std = {}
    for col in num_cols:
        std = pd.to_numeric(df[col], errors='coerce').astype(float).std()
        num_std[col] = std if (not np.isnan(std) and std > 0) else None

    # 类别列候选值预先算好，避免逐副本重复扫描整列
    cat_pools = {col: list(df[col].dropna().unique()) for col in feats if col not in num_cols}

    k = max(1, int(len(feats) * _DUP_CORRUPT_FRAC))
    dirty_pos = np.nonzero(rng.random(n_dup) < _DUP_DIRTY_PROB)[0]
    for pos in dirty_pos:
        corrupt_cols = rng.choice(feats, size=min(k, len(feats)), replace=False)
        for col in corrupt_cols:
            if col in num_cols:
                if num_std[col] is None:
                    continue
                base = pd.to_numeric(copies.at[pos, col], errors='coerce')
                copies.at[pos, col] = float(base) + rng.normal(0.0, _DUP_NOISE_SCALE * num_std[col])
            else:
                pool = [v for v in cat_pools[col] if v != copies.at[pos, col]]
                if pool:
                    copies.at[pos, col] = rng.choice(pool)

    return pd.concat([df, copies], ignore_index=True)


# ---------------------------------------------------------------------------
# 拼写错误（typo）：与干净值相比，编辑距离 ≤ 3 的字符串单元格
# ---------------------------------------------------------------------------
_TYPO_MAX_EDIT = 3          # 判定/注入拼写错误的最大编辑距离
_TYPO_DICT_MAX = 50         # 每个字符串列「正确拼写」词典规模上限（最高频值）
_TYPO_CHARSET = 'abcdefghijklmnopqrstuvwxyz'


def _edit_distance(a: str, b: str) -> int:
    """Levenshtein 编辑距离（仅需支持短字符串，用 O(len(a)*len(b)) 动态规划）。"""
    a, b = str(a), str(b)
    if a == b:
        return 0
    if len(a) > len(b):
        a, b = b, a
    prev = list(range(len(a) + 1))
    for j, cb in enumerate(b, start=1):
        cur = [j]
        for i, ca in enumerate(a, start=1):
            cost = 0 if ca == cb else 1
            cur.append(min(prev[i] + 1, cur[i - 1] + 1, prev[i - 1] + cost))
        prev = cur
    return prev[-1]


def _mutate_typo(value, rng) -> str:
    """对字符串施加 1~3 次随机编辑（替换 / 插入 / 删除），返回编辑距离 ≤ 3 的变体。"""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return value
    s = str(value)
    if s == '':
        return s
    chars = list(s)
    for _ in range(int(rng.integers(1, _TYPO_MAX_EDIT + 1))):
        op = int(rng.integers(0, 3))
        if op == 0:  # 替换
            pos = int(rng.integers(0, len(chars)))
            chars[pos] = _TYPO_CHARSET[int(rng.integers(0, len(_TYPO_CHARSET)))]
        elif op == 1:  # 插入
            pos = int(rng.integers(0, len(chars) + 1))
            chars.insert(pos, _TYPO_CHARSET[int(rng.integers(0, len(_TYPO_CHARSET)))])
        elif len(chars) > 1:  # 删除（至少保留一个字符）
            pos = int(rng.integers(0, len(chars)))
            del chars[pos]
    out = ''.join(chars)
    # 保证确实发生了变化（替换/插入可能恰好换成相同字符）。改用字母，避免产生数字串
    # 导致该列被误判为数值列。
    if out == s:
        pos = int(rng.integers(0, len(chars)))
        cur = chars[pos]
        candidates = [ch for ch in _TYPO_CHARSET if ch != cur]
        chars[pos] = candidates[int(rng.integers(0, len(candidates)))] if candidates else 'x'
        out = ''.join(chars)
    return out


def inject_typo(df: pd.DataFrame, target: str, rate: float, seed: int) -> pd.DataFrame:
    """对类别/字符串列按 rate 注入「拼写错误」：把单元格改成与真值编辑距离 1~3 的
    变体（通常落在该列词典之外，成为未知串）。语义 = 值错、格式（字符类别签名）大致
    保留，与 pattern_violation 的「格式被破坏」相区分。"""
    rng = np.random.default_rng(seed)
    polluted = df.copy()
    for col in categorical_columns(df, target):
        mask = (rng.random(len(polluted)) < rate) & polluted[col].notna().to_numpy()
        if not mask.any():
            continue
        idx = mask.nonzero()[0]
        col_idx = polluted.columns.get_loc(col)
        polluted.iloc[idx, col_idx] = [_mutate_typo(v, rng) for v in polluted.iloc[idx, col_idx]]
    return polluted


# ---------------------------------------------------------------------------
# 模式违规（pattern violation）：数据格式（字符类别签名）未在干净数据中出现
# ---------------------------------------------------------------------------

def pattern_signature(value) -> str:
    """把字符串抽象成「字符类别签名」：大写→A、小写→a、数字→0、空白→_、其他→p。"""
    sig = []
    for ch in str(value):
        if ch.isdigit():
            sig.append('0')
        elif ch.isupper():
            sig.append('A')
        elif ch.islower():
            sig.append('a')
        elif ch.isspace():
            sig.append('_')
        else:
            sig.append('p')
    return ''.join(sig)


_LEET = {'a': '4', 'e': '3', 'i': '1', 'o': '0', 's': '5', 't': '7', 'b': '8', 'g': '9'}


def _mutate_format(s: str, rng) -> str:
    """对原值施加一种「真实」的格式变异：值仍可辨认，但字符类别签名改变。

    覆盖真实数据里最常见的格式错误——大小写不一致、字母↔数字混淆（OCR/录入）、
    分隔符变动、多/少一个数字。返回值可能等于原值（该变异对此串不适用时）。
    """
    chars = list(s)
    op = int(rng.integers(0, 4))
    if op == 0:  # 翻转部分字母的大小写
        for i, c in enumerate(chars):
            if c.isalpha() and rng.random() < 0.7:
                chars[i] = c.lower() if c.isupper() else c.upper()
        return ''.join(chars)
    if op == 1:  # 部分字母换成外形相似的数字
        letters = [i for i, c in enumerate(chars) if c.lower() in _LEET]
        if not letters:
            return s + '0'
        for i in letters:
            if rng.random() < 0.8:
                chars[i] = _LEET[chars[i].lower()]
        return ''.join(chars)
    if op == 2:  # 分隔符/符号：删除或换成别的符号
        punct = [i for i, c in enumerate(chars) if not c.isalnum() and not c.isspace()]
        if not punct:
            return s + '0'
        i = int(rng.choice(punct))
        if rng.random() < 0.5:
            del chars[i]
        else:
            chars[i] = '_'
        return ''.join(chars)
    # op == 3: 随机位置插入一个数字
    chars.insert(int(rng.integers(0, len(chars) + 1)), str(int(rng.integers(0, 10))))
    return ''.join(chars)


def _violate_pattern(value, clean_sigs: set[str], rng) -> str:
    """对原值施加「真实」的格式变异（改大小写/字母↔数字/分隔符/插数字），直到其
    字符类别签名不在干净签名集合里。值仍可辨认，但格式被破坏——比随机串更贴近
    真实数据错误。"""
    s = str(value)
    for _ in range(30):
        cand = _mutate_format(s, rng)
        if cand != s and pattern_signature(cand) not in clean_sigs:
            return cand
    # 兜底：追加一个数字几乎必然改变签名（干净值通常不含该组合）
    return s + '0'


def inject_pattern_violation(df: pd.DataFrame, target: str, rate: float, seed: int) -> pd.DataFrame:
    """对类别/字符串列按 rate 注入「模式违规」：把单元格改成对原值施加格式变异后、
    字符类别签名不在干净集合里的值（格式被破坏、值仍可辨认）。语义 = 格式错，
    与 typo 的「值错」相区分。"""
    rng = np.random.default_rng(seed)
    polluted = df.copy()
    for col in categorical_columns(df, target):
        clean_sigs = {pattern_signature(v) for v in df[col].dropna().astype(str)}
        mask = (rng.random(len(polluted)) < rate) & polluted[col].notna().to_numpy()
        if not mask.any():
            continue
        idx = mask.nonzero()[0]
        col_idx = polluted.columns.get_loc(col)
        polluted.iloc[idx, col_idx] = [_violate_pattern(v, clean_sigs, rng) for v in polluted.iloc[idx, col_idx]]
    return polluted


PERTURBERS = {
    'missing': inject_missing,
    'outlier': inject_outlier,
    'duplicate': inject_duplicate,
    'typo': inject_typo,
    'pattern_violation': inject_pattern_violation,
}

# ---------------------------------------------------------------------------
# 清洗器：签名 clean(polluted_df, target) -> cleaned_df（只用训练集统计量）
# ---------------------------------------------------------------------------

def drop_missing_rows(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """简单策略：删除含缺失值的行。"""
    return df.dropna(subset=_feature_cols(df, target))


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


def _canonical_features(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """把特征规范化为可比较表示：数值列按细粒度网格分桶（近等→同桶），类别列原值。"""
    feats = _feature_cols(df, target)
    num_cols = numeric_columns(df, target)
    cat_cols = [c for c in feats if c not in num_cols]
    canon = df[feats].copy()
    for col in num_cols:
        vals = pd.to_numeric(canon[col], errors='coerce').astype(float)
        canon[col] = vals.round(6)
    for col in cat_cols:
        canon[col] = canon[col].astype(object).fillna(_NA_TOKEN)
    return canon


def _column_weights(canon: pd.DataFrame, feats: list[str]) -> np.ndarray:
    """每列权重 = 1 − 众数占比：越集中（低信息、易误撞）的列权重越低。"""
    weights = []
    for col in feats:
        counts = canon[col].value_counts(dropna=False, normalize=True)
        mode_freq = float(counts.iloc[0]) if len(counts) else 1.0
        weights.append(1.0 - mode_freq)
    return np.asarray(weights, dtype=float)


def _pair_similarity(canon: pd.DataFrame, feats: list[str], i_arr, j_arr, weights: np.ndarray) -> np.ndarray:
    """计算候选行对 (i, j) 的加权列一致比例（0~1）。"""
    if len(feats) == 0 or len(i_arr) == 0:
        return np.zeros(len(i_arr))
    agree = np.zeros(len(i_arr), dtype=float)
    for k, col in enumerate(feats):
        a = canon[col].to_numpy()
        agree += weights[k] * (a[i_arr] == a[j_arr]).astype(float)
    return agree / weights.sum()


def _brute_force_pairs(canon: pd.DataFrame, feats: list[str], n: int, weights: np.ndarray) -> np.ndarray:
    """小数据：两两比对，返回相似度达标的行对 (i<j)。"""
    agree = np.zeros((n, n), dtype=float)
    for k, col in enumerate(feats):
        a = canon[col].to_numpy()
        agree += weights[k] * (a[:, None] == a[None, :]).astype(float)
    sim = agree / weights.sum()
    iu = np.triu_indices(n, k=1)
    mask = sim[iu] >= _DUP_SIM_THRESHOLD
    return np.column_stack([iu[0][mask], iu[1][mask]])


def _blocking_pairs(canon: pd.DataFrame, feats: list[str], n: int, weights: np.ndarray) -> np.ndarray:
    """大数据：按「数值列 + 高基数类别列」的规范化值分块，只比对块内行对。"""
    num_cols = [c for c in feats if pd.api.types.is_numeric_dtype(canon[c])]
    block_cols = list(num_cols)
    for col in feats:
        if col in num_cols:
            continue
        if canon[col].nunique(dropna=False) > _DUP_BLOCKING_MIN_CARD:
            block_cols.append(col)

    seen: set[tuple[int, int]] = set()
    for col in block_cols:
        codes = pd.factorize(canon[col], sort=False)[0]
        order = np.argsort(codes, kind='stable')
        sc = codes[order]
        change = np.concatenate(([True], sc[1:] != sc[:-1]))
        starts = np.nonzero(change)[0]
        ends = np.concatenate((starts[1:], [len(sc)]))
        for s, e in zip(starts, ends):
            size = e - s
            if size < 2 or size > _DUP_BUCKET_CAP:
                continue
            members = order[s:e]
            ii, jj = np.triu_indices(size, k=1)
            for a, b in zip(members[ii], members[jj]):
                seen.add((int(a), int(b)) if a < b else (int(b), int(a)))

    if not seen:
        return np.empty((0, 2), dtype=int)
    pairs = np.array(sorted(seen), dtype=int).reshape(-1, 2)
    sim = _pair_similarity(canon, feats, pairs[:, 0], pairs[:, 1], weights)
    return pairs[sim >= _DUP_SIM_THRESHOLD]


def _near_duplicate_groups(df: pd.DataFrame, target: str) -> list[np.ndarray]:
    """按「近似重复」把行聚成组，返回每组内的行号数组（独立行也各成一组）。"""
    n = len(df)
    feats = _feature_cols(df, target)
    if n < 2 or not feats:
        return [np.array([i], dtype=int) for i in range(n)]

    canon = _canonical_features(df, target)
    weights = _column_weights(canon, feats)
    if n <= _DUP_BRUTE_MAX:
        pairs = _brute_force_pairs(canon, feats, n, weights)
    else:
        pairs = _blocking_pairs(canon, feats, n, weights)

    parent = np.arange(n)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in pairs:
        ri, rj = find(int(i)), find(int(j))
        if ri != rj:
            parent[ri] = rj

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [np.array(v, dtype=int) for v in groups.values()]


def near_duplicate_dedupe(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """复杂策略：近似重复检测后，每组保留一条代表行（缺失最少、且最早出现）。"""
    groups = _near_duplicate_groups(df, target)
    feats = _feature_cols(df, target)
    keep: list[int] = []
    for grp in groups:
        if len(grp) == 1:
            keep.append(int(grp[0]))
            continue
        sub = df.iloc[grp]
        n_missing = sub[feats].isna().sum(axis=1).to_numpy()
        order = np.lexsort((grp, n_missing))  # 主序：缺失数升序；次序：原始行号升序
        keep.append(int(grp[order[0]]))
    return df.iloc[np.sort(keep)].reset_index(drop=True)


def near_duplicate_merge(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """复杂策略：近似重复检测后，逐组合并（数值均值、类别与标签众数）。"""
    groups = _near_duplicate_groups(df, target)
    feats = _feature_cols(df, target)
    num_cols = numeric_columns(df, target)
    cat_cols = [c for c in feats if c not in num_cols]
    pieces: list[pd.DataFrame] = []
    for grp in groups:
        if len(grp) == 1:
            pieces.append(df.iloc[grp])
            continue
        sub = df.iloc[grp]
        row: dict = {}
        for col in num_cols:
            row[col] = pd.to_numeric(sub[col], errors='coerce').mean()
        for col in cat_cols:
            row[col] = _mode_or_first(sub[col])
        row[target] = _mode_or_first(sub[target])
        pieces.append(pd.DataFrame([row]))
    if not pieces:
        return df.iloc[0:0]
    return pd.concat(pieces, ignore_index=True).reindex(columns=feats + [target])


# ---------------------------------------------------------------------------
# ZeroER：无监督实体解析（学习式重复检测，对应 CleanML III-B 的 ZeroER [50]）
# 核心思路（忠实 ZeroER）：不用任何人工标注，而是用「生成式模型」造正/负伪样本
# ——正样本模拟同一实体的脏副本（扰动若干特征使其不一致）、负样本抽随机远对——训练
# 一个匹配分类器，再用它给候选行对打分，≥0.5 判重复，最后做传递闭包分组。
# 与近似重复（near_* 的固定阈值）不同：这里的特征权重与判定阈值都是「学」出来的。
# ---------------------------------------------------------------------------
_ZEROER_N_PAIRS = 2000      # 正 / 负伪样本各自的条数
_ZEROER_CORRUPT_FRAC = 0.25  # 正伪样本（脏副本）污染的特征占比


def _zeroer_columns(df: pd.DataFrame, target: str):
    """返回 (feats, col_data, weights)：特征规范化为可比较表示（数值 round(6)、
    类别原值），col_data 为各列数组，weights 为逐列信息量权重（1 − 众数占比）。"""
    feats = _feature_cols(df, target)
    canon = _canonical_features(df, target)
    col_data = {c: canon[c].to_numpy() for c in feats}
    weights = _column_weights(canon, feats)
    return feats, col_data, weights


def _zeroer_pair_sim(col_data, feats, i_arr, j_arr, weights) -> np.ndarray:
    """行对 (i,j) 的逐列加权一致特征 (n_pairs, n_feats)：某列相等记 weight、否则 0。"""
    F = np.zeros((len(i_arr), len(feats)))
    for k, c in enumerate(feats):
        a = col_data[c]
        F[:, k] = (a[i_arr] == a[j_arr]).astype(float) * weights[k]
    return F


def _zeroer_candidate_pairs(df: pd.DataFrame, target: str) -> np.ndarray:
    """候选行对：小数据暴力全量，大数据按规范化值 blocking（与近似重复一致）。"""
    n = len(df)
    if n < 2:
        return np.empty((0, 2), dtype=int)
    if n <= _DUP_BRUTE_MAX:
        iu = np.triu_indices(n, k=1)
        return np.column_stack([iu[0], iu[1]])
    canon = _canonical_features(df, target)
    feats = _feature_cols(df, target)
    num_cols = [c for c in feats if pd.api.types.is_numeric_dtype(canon[c])]
    block_cols = list(num_cols)
    for c in feats:
        if c in num_cols:
            continue
        if canon[c].nunique(dropna=False) > _DUP_BLOCKING_MIN_CARD:
            block_cols.append(c)
    seen: set[tuple[int, int]] = set()
    for c in block_cols:
        codes = pd.factorize(canon[c], sort=False)[0]
        order = np.argsort(codes, kind='stable')
        sc = codes[order]
        change = np.concatenate(([True], sc[1:] != sc[:-1]))
        starts = np.nonzero(change)[0]
        ends = np.concatenate((starts[1:], [len(sc)]))
        for s, e in zip(starts, ends):
            size = e - s
            if size < 2 or size > _DUP_BUCKET_CAP:
                continue
            members = order[s:e]
            ii, jj = np.triu_indices(size, k=1)
            for a, b in zip(members[ii], members[jj]):
                seen.add((int(a), int(b)) if a < b else (int(b), int(a)))
    if not seen:
        return np.empty((0, 2), dtype=int)
    return np.array(sorted(seen), dtype=int).reshape(-1, 2)


def _zeroer_training_set(df, target, feats, col_data, weights, rng):
    """生成式模型造正/负伪样本，返回 (X, y)。

    正样本：模拟同一实体的脏副本——随机扰动若干特征，未扰动列一致=weight、
    扰动列不一致=0；负样本：随机抽两行不同行，计算真实逐列一致特征。
    """
    n = len(df)
    n_feat = len(feats)
    m = min(_ZEROER_N_PAIRS, max(1, n // 2))
    if n_feat == 0 or m < 1:
        return None

    k = max(1, int(n_feat * _ZEROER_CORRUPT_FRAC))
    X_pos = np.zeros((m, n_feat))
    for t in range(m):
        corrupt = set(int(x) for x in rng.choice(n_feat, size=min(k, n_feat), replace=False))
        for j in range(n_feat):
            X_pos[t, j] = 0.0 if j in corrupt else weights[j]

    i_arr = rng.integers(0, n, size=m)
    j_arr = rng.integers(0, n, size=m)
    eq = i_arr == j_arr
    while eq.any():
        j_arr[eq] = rng.integers(0, n, size=int(eq.sum()))
        eq = i_arr == j_arr
    X_neg = _zeroer_pair_sim(col_data, feats, i_arr, j_arr, weights)

    X = np.vstack([X_pos, X_neg])
    y = np.concatenate([np.ones(m), np.zeros(m)])
    return X, y


def zeroer_dedupe(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """复杂策略：ZeroER 无监督实体解析去重。

    用生成式模型造正（脏副本）/负（随机远对）伪样本训练逻辑回归匹配分类器，
    对候选行对打分，≥0.5 判重复，传递闭包分组，每组保留一条代表行（缺失最少、最早）。
    """
    n = len(df)
    feats, col_data, weights = _zeroer_columns(df, target)
    if n < 2 or not feats:
        return df.copy()
    weight_sum = float(weights.sum())
    if weight_sum <= 0:
        return df.copy()

    rng = np.random.default_rng(0)
    trained = _zeroer_training_set(df, target, feats, col_data, weights, rng)
    pairs = _zeroer_candidate_pairs(df, target)
    if len(pairs) == 0:
        return df.copy()

    pair_sim = _zeroer_pair_sim(col_data, feats, pairs[:, 0], pairs[:, 1], weights)
    if trained is not None and len(np.unique(trained[1])) >= 2 and trained[0].shape[0] >= 4:
        clf = LogisticRegression(max_iter=1000, random_state=0)
        try:
            clf.fit(trained[0], trained[1])
            sim = clf.predict_proba(pair_sim)[:, 1]
        except Exception:
            sim = pair_sim.sum(axis=1) / weight_sum
    else:
        sim = pair_sim.sum(axis=1) / weight_sum

    matched = pairs[sim >= 0.5]

    parent = np.arange(n)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in matched:
        ri, rj = find(int(i)), find(int(j))
        if ri != rj:
            parent[ri] = rj

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    keep: list[int] = []
    for grp in groups.values():
        if len(grp) == 1:
            keep.append(grp[0])
            continue
        sub = df.iloc[grp]
        n_missing = sub[feats].isna().sum(axis=1).to_numpy()
        order = np.lexsort((np.asarray(grp), n_missing))
        keep.append(grp[order[0]])
    return df.iloc[np.sort(keep)].reset_index(drop=True)


# ---------------------------------------------------------------------------
# 拼写错误清洗：删疑似拼写错误行 / 词典纠正（简单 vs 统计）
# ---------------------------------------------------------------------------

def _typo_dictionaries(df: pd.DataFrame, target: str) -> dict[str, tuple[set[str], list[str]]]:
    """每个字符串列 → (正确拼写集合, 按频次排序的正确拼写列表)。

    「正确拼写」取高频值（出现次数 ≥ 列长度 5%，上限 _TYPO_DICT_MAX），这与真实
    拼写纠正一致：词典来自训练集本身，低频值被当作疑似拼写错误。
    """
    dicts: dict[str, tuple[set[str], list[str]]] = {}
    n = len(df)
    threshold = max(2, int(n * 0.05))
    for c in categorical_columns(df, target):
        vc = df[c].dropna().astype(str).value_counts()
        top = [v for v in vc.index if vc[v] >= threshold][:_TYPO_DICT_MAX]
        dicts[c] = (set(top), top)
    return dicts


def _nearest_dict_value(value: str, dset: set[str], dlist: list[str]) -> str | None:
    """返回词典中与 value 编辑距离 ≤ _TYPO_MAX_EDIT 的最近值；没有则返回 None。"""
    if value in dset:
        return None
    best, best_dist = None, _TYPO_MAX_EDIT + 1
    for w in dlist:
        d = _edit_distance(value, w)
        if d < best_dist:
            best, best_dist = w, d
    return best if best is not None and best_dist <= _TYPO_MAX_EDIT else None


def drop_typo_rows(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """简单策略：删除含疑似拼写错误（稀有且近邻词典值）的行。"""
    dicts = _typo_dictionaries(df, target)
    drop = pd.Series(False, index=df.index)
    for c, (dset, dlist) in dicts.items():
        if not dlist:
            continue
        vals = df[c].dropna().astype(str)
        for idx, v in vals.items():
            if _nearest_dict_value(v, dset, dlist) is not None:
                drop.loc[idx] = True
    return df[~drop]


def correct_typos(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """统计策略：把疑似拼写错误的值纠正为词典中最近（编辑距离 ≤3）的正确拼写。"""
    cleaned = df.copy()
    dicts = _typo_dictionaries(df, target)
    for c, (dset, dlist) in dicts.items():
        if not dlist:
            continue
        vals = cleaned[c].dropna().astype(str)
        for idx, v in vals.items():
            nearest = _nearest_dict_value(v, dset, dlist)
            if nearest is not None:
                cleaned.loc[idx, c] = nearest
    return cleaned


# ---------------------------------------------------------------------------
# 模式违规清洗：删格式违规行 / 用高频合法值修复（简单 vs 统计）
# ---------------------------------------------------------------------------

def _dominant_pattern_signatures(df: pd.DataFrame, target: str) -> dict[str, set[str]]:
    """每个字符串列 → 「常见格式」签名集合。

    判定阈值相对最大频次：频次 ≥ 最大频次的 35%（且 ≥2）视为常见格式。这样
    少数注入的违规值即使聚成同一格式（例如单字符列只产生 "0" / "a" 两种），
    也不会被误判为合法格式；而干净列里「合法但较少」的格式（如 edu 的 high
    用 4 字母、low/mid 用 3 字母）仍能被保留。极端扰动比例（≈0.5）下违规
    格式可能逼近主流格式，此时启发式会退化——这与 CleanML 对清洗局限的结论一致。
    """
    result: dict[str, set[str]] = {}
    for c in categorical_columns(df, target):
        vc = df[c].dropna().astype(str).map(pattern_signature).value_counts()
        if vc.empty:
            result[c] = set()
            continue
        threshold = max(2, int(vc.iloc[0] * 0.35))
        result[c] = {s for s, f in vc.items() if int(f) >= threshold}
    return result


def drop_pattern_violation_rows(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """简单策略：删除值格式（字符类别签名）不属于该列常见格式的行。"""
    allowed = _dominant_pattern_signatures(df, target)
    keep = pd.Series(True, index=df.index)
    for c, allowed_sigs in allowed.items():
        if not allowed_sigs:
            continue
        sigs = df[c].astype(str).map(pattern_signature)
        keep &= sigs.isin(allowed_sigs)
    return df[keep]


def repair_pattern_violations(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """统计策略：把格式违规的值替换为该列高频且格式合法的值（即模式修复）。"""
    cleaned = df.copy()
    allowed = _dominant_pattern_signatures(df, target)
    for c, allowed_sigs in allowed.items():
        if not allowed_sigs:
            continue
        sigs = cleaned[c].astype(str).map(pattern_signature)
        bad = ~sigs.isin(allowed_sigs)
        if not bad.any():
            continue
        good = cleaned.loc[~bad, c]
        replacement = good.value_counts().index[0] if len(good) else cleaned[c].value_counts().index[0]
        cleaned.loc[bad, c] = replacement
    return cleaned


# ---------------------------------------------------------------------------
# BClean 补偿评分（co-occurrence）清洗：把「上下文不一致」的类别单元格纠正为最共现取值
# ---------------------------------------------------------------------------
# 参考 BClean（arXiv:2311.06517）的贝叶斯推断 + 补偿评分模型。这里落地其「预检测」
# Filter 函数：Filter(T, A_i) = mean_{j≠i} P(T[A_i] | T[A_j])，即「该单元格取值在同行
# 其它列的取值条件下出现的平均条件概率」。条件概率 P(v|e) = count(v,e) / count(e)，
# 尺度无关（∈[0,1]），比原始共现计数更能抵抗「高频值天然共现高」的偏差。
#
# 它抓「取值在上下文里出现概率很低」的格：取值错位（换成另一个已知值）固然如此，拼写
# 错误 / 模式违规注入的未知串（本列词典里没有）更是如此。为防未知串把 factorize 词汇表
# 撑爆（adult 的 native-country 从 40 类涨到 ~5000 类），每列只把最高频的
# _BCLEAN_MAX_CANDIDATES 个值当作可修复目标，其余（含未知串）归入 __OTHER__ 桶。
# 前提是属性之间存在相关性（如 adult 的 education↔occupation、sex↔relationship）；
# 若特征彼此独立，P(v|e)≈P(v) 对所有候选相同，评分无区分度，该方法退化为基本不修改。
_BCLEAN_GAIN = 3.0       # 候选评分需 ≥ 当前值评分的 gain 倍才替换（相对增益，防误改）
_BCLEAN_MIN_CONF = 0.3   # 候选评分还需 ≥ 该置信度下限，避免在无信号/噪声时乱改
_BCLEAN_MAX_CANDIDATES = 100   # 每列候选值上限：只把最高频值当作可修复目标，其余归入 __OTHER__
_BCLEAN_OTHER = '__OTHER__'


def bclean_cooccurrence_repair(df: pd.DataFrame, target: str) -> pd.DataFrame:
    """BClean 补偿评分（共现）修复：把「上下文不一致」的类别单元格纠正为最共现取值。

    对每个类别单元格，用「该列每个候选值在同行其它列取值下的平均条件概率」给候选打分
    （等价于 BClean 的预检测 Filter），取评分最高者作为修复候选；仅当最高候选与当前值
    不同、且评分比当前值高 _BCLEAN_GAIN 倍并达到 _BCLEAN_MIN_CONF 时才替换，抑制误伤。
    """
    cat_cols = categorical_columns(df, target)
    if len(cat_cols) < 2 or len(df) == 0:
        return df.copy()

    # 类别列 factorize 编码，构造两两共现计数矩阵与边际频数。
    # 每列只保留最高频的 _BCLEAN_MAX_CANDIDATES 个值作为候选，其余（含注入的未知串）
    # 归入 __OTHER__ 桶，避免未知串把 factorize 词汇表撑爆导致共现矩阵爆炸。
    codes: dict[str, np.ndarray] = {}
    uniques: dict[str, np.ndarray] = {}
    for c in cat_cols:
        s = df[c].astype(str)
        top = s.value_counts().index[:_BCLEAN_MAX_CANDIDATES]
        codes[c], uniques[c] = pd.factorize(s.where(s.isin(top), _BCLEAN_OTHER))
    n = len(df)
    cooc: dict[tuple[str, str], np.ndarray] = {}
    marg: dict[str, np.ndarray] = {}
    for a in cat_cols:
        marg[a] = np.bincount(codes[a], minlength=len(uniques[a])).astype(float)
    for a in cat_cols:
        for b in cat_cols:
            if a == b:
                continue
            na, nb = len(uniques[a]), len(uniques[b])
            mat = np.zeros((na, nb), dtype=np.float64)
            np.add.at(mat, (codes[a], codes[b]), 1.0)
            cooc[(a, b)] = mat

    cleaned = df.copy()
    for a in cat_cols:
        na = len(uniques[a])
        # score[i, c] = mean_b P(c | t[b]) = mean_b cooc_ab[c, code_b[i]] / count(code_b[i])
        score = np.zeros((n, na), dtype=np.float64)
        cnt = 0
        for b in cat_cols:
            if b == a:
                continue
            denom = marg[b][codes[b]]
            score += cooc[(a, b)][:, codes[b]].T / np.where(denom > 0, denom, 1.0)[:, None]
            cnt += 1
        score /= cnt
        cur = codes[a]
        cur_score = score[np.arange(n), cur]
        best_code = score.argmax(axis=1)
        best_score = score[np.arange(n), best_code]
        replace = (
            (best_code != cur)
            & (best_score >= _BCLEAN_GAIN * cur_score)
            & (best_score >= _BCLEAN_MIN_CONF)
        )
        if replace.any():
            rows = np.nonzero(replace)[0]
            cleaned[a] = cleaned[a].astype(object)
            cleaned.iloc[rows, cleaned.columns.get_loc(a)] = np.asarray(uniques[a])[best_code[rows]]
    return cleaned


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
        ('near_dedupe', '近似重复去重', near_duplicate_dedupe),
        ('near_merge', '近似重复合并', near_duplicate_merge),
        ('zeroer', 'ZeroER 无监督去重', zeroer_dedupe),
        ('ditto_dedup', 'Ditto匹配+删除', ditto_dedup),
    ],
    'typo': [
        ('drop_typos', '删除疑似拼写错误行', drop_typo_rows),
        ('correct_typos', '词典纠正拼写错误', correct_typos),
        ('bclean_cooccurrence', 'BClean 共现修复', bclean_cooccurrence_repair),
    ],
    'pattern_violation': [
        ('drop_pattern_violations', '删除格式违规行', drop_pattern_violation_rows),
        ('repair_pattern_violations', '模式修复格式违规', repair_pattern_violations),
        ('bclean_cooccurrence', 'BClean 共现修复', bclean_cooccurrence_repair),
    ],
}

_EMPTY_METRICS = {'accuracy': None, 'precision': None, 'recall': None, 'f1': None}


def _train_cleaned(cleaned_df, target, encoder, X_test, y_test, classifier) -> dict[str, float | None]:
    if cleaned_df is None or len(cleaned_df) < 5:
        return dict(_EMPTY_METRICS)
    X, y = encoder.transform(cleaned_df, target)
    if len(np.unique(y)) < 2:
        return dict(_EMPTY_METRICS)
    return train_eval(X, y, X_test, y_test, classifier)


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
        # 重复率 = 注入的重复副本占比（重复污染通过追加副本实现，行数差即副本数）
        metrics['duplicate_rate'] = float((len(polluted_df) - len(train_df)) / len(polluted_df))
    elif error_type in ('typo', 'pattern_violation'):
        cat = categorical_columns(polluted_df, target)
        total = len(polluted_df) * len(cat)
        changed = int(sum((polluted_df[c].astype(str) != train_df[c].astype(str)).sum() for c in cat))
        key = 'typo_rate' if error_type == 'typo' else 'pattern_violation_rate'
        metrics[key] = float(changed / total) if total else 0.0
    return metrics


def _ratio(a: int, b: int) -> float | None:
    """除法：分母为 0 时返回 None（指标不可定义）。"""
    return float(a) / b if b else None


def cleaning_quality(train_df, polluted_df, cleaned_df, target) -> dict:
    """对照干净训练集评估一次清洗的质量（REIN 的「修复质量」层）。

    用 ``__row_id`` 对齐，支持删行策略（只对存活行统计）。覆盖 missing / outlier /
    typo / pattern_violation 这类「单元格级」错误：返回残留错误率、修复与检测的
    精确率/召回率/F1、数值列 RMSE、行数变化。duplicate 请用 ``duplicate_cleaning_quality``。
    """
    feats = _feature_cols(train_df, target)
    num_cols = numeric_columns(train_df, target)
    rows_before, rows_after = int(len(train_df)), int(len(cleaned_df))
    if not feats:
        return {'rows_before': rows_before, 'rows_after': rows_after}

    def _align(frame):
        return frame.set_index('__row_id')[feats] if '__row_id' in frame.columns else None

    gt, pol, cle = _align(train_df), _align(polluted_df), _align(cleaned_df)
    if gt is None or pol is None or cle is None:
        return {'rows_before': rows_before, 'rows_after': rows_after}

    # 数值列统一为 float：load_csv 以 dtype=str 读入，而清洗器会把数值列转成 float，
    # 不统一会出现 "22" != 22.0 的假差异，污染错误率统计。
    for c in num_cols:
        gt[c] = pd.to_numeric(gt[c], errors='coerce')
        pol[c] = pd.to_numeric(pol[c], errors='coerce')
        cle[c] = pd.to_numeric(cle[c], errors='coerce')

    # 副本行共享源 id：去重只保留源行本身
    gt = gt[~gt.index.duplicated(keep='first')]
    pol = pol[~pol.index.duplicated(keep='first')]
    cle = cle[~cle.index.duplicated(keep='first')]

    # 全量（注入后、清洗前）的错误格：对所有行统计，独立于清洗器
    is_err_before = pol != gt
    n_cells_before = int(is_err_before.size)
    n_err_before = int(is_err_before.to_numpy().sum())

    # 存活行（清洗后仍在）
    survived = cle.index.intersection(gt.index)
    gt_s = gt.loc[survived]
    pol_s = pol.reindex(survived)
    cle_s = cle.loc[survived]

    err_surv = pol_s != gt_s
    is_err_after = cle_s != gt_s
    changed = cle_s != pol_s

    n_cells_after = int(is_err_after.size)
    n_err_after = int(is_err_after.to_numpy().sum())
    n_changed = int(changed.to_numpy().sum())
    touched_errors = int((err_surv & changed).to_numpy().sum())
    over_cleaned = int((~err_surv & changed).to_numpy().sum())

    m = {
        'rows_before': rows_before,
        'rows_after': rows_after,
        'rows_removed': rows_before - rows_after,
        'error_rate_before': _ratio(n_err_before, n_cells_before),
        'error_rate_after': _ratio(n_err_after, n_cells_after),
        'detect_precision': _ratio(touched_errors, n_changed),
        'detect_recall': _ratio(touched_errors, n_err_before),
        'over_cleaned_cells': over_cleaned,
    }

    # 修复质量：类别列用精确匹配 P/R/F1（REIN 的类别修复口径）
    cat_cols = [c for c in feats if c not in num_cols]
    if cat_cols:
        err_cat = err_surv[cat_cols]
        after_cat = is_err_after[cat_cols]
        n_err_cat = int(is_err_before[cat_cols].to_numpy().sum())
        correctly_repaired = int((err_cat & ~after_cat).to_numpy().sum())
        touched_cat = int((err_cat & changed[cat_cols]).to_numpy().sum())
        rp = _ratio(correctly_repaired, touched_cat)
        rr = _ratio(correctly_repaired, n_err_cat)
        rf = 2 * rp * rr / (rp + rr) if (rp is not None and rr is not None and rp + rr > 0) else None
        m['repair_precision'] = rp
        m['repair_recall'] = rr
        m['repair_f1'] = rf

    # 数值列 RMSE：只对「注入错、且修复后仍在」的数值格算修复值相对真值的距离
    err_num = err_surv[num_cols] if num_cols else None
    if err_num is not None and int(err_num.to_numpy().sum()) > 0:
        a = pd.to_numeric(cle_s[num_cols].where(err_num).stack(), errors='coerce')
        b = pd.to_numeric(gt_s[num_cols].where(err_num).stack(), errors='coerce')
        valid = a.notna() & b.notna()
        if valid.any():
            m['numeric_rmse'] = float(np.sqrt(((a[valid] - b[valid]) ** 2).mean()))
    return m


def duplicate_cleaning_quality(train_df, polluted_df, cleaned_df, target) -> dict:
    """duplicate 错误的清洗质量：按「追加副本」的行级口径统计（单元格级不适用）。

    副本 = 注入时追加的行（与源行共享 ``__row_id``）。指标 = 注入副本数、残留副本数、
    副本去除召回率、误删源行数。
    """
    n_orig, n_after = int(len(train_df)), int(len(cleaned_df))
    if '__row_id' in train_df.columns and '__row_id' in polluted_df.columns:
        n_injected = int((polluted_df['__row_id'].value_counts() - 1).clip(lower=0).sum())
    else:
        n_injected = max(0, int(len(polluted_df)) - n_orig)

    if '__row_id' in train_df.columns and '__row_id' in cleaned_df.columns:
        residual = int((cleaned_df['__row_id'].value_counts() - 1).clip(lower=0).sum())
        original_lost = int((~train_df['__row_id'].isin(cleaned_df['__row_id'])).sum())
    else:
        residual = max(0, n_after - n_orig)
        original_lost = max(0, n_orig - n_after)

    removed = n_injected - residual
    return {
        'rows_before': n_orig,
        'rows_after': n_after,
        'rows_removed': n_orig - n_after,
        'copies_injected': n_injected,
        'copies_remaining': residual,
        'copy_removal_recall': _ratio(removed, n_injected),
        'original_rows_lost': original_lost,
    }


def run_quality_experiment(df, target, error_type, rate, seed, classifier) -> dict:
    """跑完整条件对比：clean / polluted / 全部清洗策略。"""
    if error_type not in PERTURBERS:
        raise ValueError(f'未知错误类型: {error_type}')
    if target not in df.columns:
        raise ValueError(f'目标列 {target!r} 不存在于数据中')

    train_df, test_df = split_dataframe(df, target, seed=seed)
    if '__row_id' not in train_df.columns:
        train_df = train_df.copy()
        train_df['__row_id'] = [str(i) for i in range(len(train_df))]
    encoder = fit_matrix_encoder(train_df, target)
    X_train, y_train = encoder.transform(train_df, target)
    X_test, y_test = encoder.transform(test_df, target)

    clean_metrics = train_eval(X_train, y_train, X_test, y_test, classifier)

    polluted_df = PERTURBERS[error_type](train_df, target, rate, seed)
    X_polluted, y_polluted = encoder.transform(polluted_df, target)
    # polluted 条件不做规范清洗；缺失值用 0 填充仅为让模型可运行（语义见 metadata note）
    polluted_metrics = train_eval(X_polluted.fillna(0.0), y_polluted, X_test, y_test, classifier)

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
    cleaning_quality_metrics: dict[str, dict] = {}
    for idx, (key, label, fn) in enumerate(strategies, start=1):
        cleaned_df = fn(polluted_df, target)
        cleaned_dfs.append(cleaned_df)
        cond = f'strategy{idx}'
        if error_type == 'duplicate':
            cleaning_quality_metrics[cond] = duplicate_cleaning_quality(train_df, polluted_df, cleaned_df, target)
        else:
            cleaning_quality_metrics[cond] = cleaning_quality(train_df, polluted_df, cleaned_df, target)
        m = _train_cleaned(cleaned_df, target, encoder, X_test, y_test, classifier)
        strategy_results.append({'key': key, 'label': label, 'condition': cond})
        comparisons.append({'condition': cond, **m})
        downstream_metrics[f'{cond}_f1'] = m['f1']

    return {
        'quality_metrics': _quality_metrics(train_df, polluted_df, cleaned_dfs, target, error_type, rate),
        'cleaning_quality': cleaning_quality_metrics,
        'downstream_metrics': downstream_metrics,
        'comparisons': comparisons,
        'strategies': strategy_results,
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


def build_algorithm_run(error_type: str, algorithm_id: str):
    """工厂：生成符合 AlgorithmResult 合约的 run(inputs, params)。"""
    def run(inputs: dict, params: dict) -> AlgorithmResult:
        dataset_path = inputs.get('dataset_path')
        if not isinstance(dataset_path, str) or not dataset_path.strip():
            raise ValueError('inputs.dataset_path must be a non-empty path')
        target = params.get('target', 'label')
        rate = float(params.get('rate', 0.1))
        seed = int(params.get('seed', 0))
        classifier = params.get('classifier', 'logreg')

        df = load_csv(dataset_path)
        payload = run_quality_experiment(df, target, error_type, rate, seed, classifier)

        return AlgorithmResult(
            task_type='quality_impact',
            algorithm=algorithm_id,
            predictions={
                'quality_metrics': payload['quality_metrics'],
                'cleaning_quality': payload['cleaning_quality'],
                'downstream_metrics': payload['downstream_metrics'],
                'comparisons': payload['comparisons'],
                'strategies': payload['strategies'],
            },
            metrics=payload['downstream_metrics'],
            metadata=payload['metadata'],
        ).validate()

    return run

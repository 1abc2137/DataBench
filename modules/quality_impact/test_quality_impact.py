from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from core.base import AlgorithmResult
from core.datasets import load_csv
from core.registry import get_module
from modules.quality_impact.algorithms.duplicate_impact.algorithm import run as run_duplicate
from modules.quality_impact.algorithms.missing_baseline.algorithm import run as run_missing
from modules.quality_impact.algorithms.outlier_impact.algorithm import run as run_outlier
from modules.quality_impact.algorithms.pattern_violation_impact.algorithm import run as run_pattern_violation
from modules.quality_impact.algorithms.typo_impact.algorithm import run as run_typo
from modules.quality_impact.common import (
    aggregate_duplicates,
    bclean_cooccurrence_repair,
    categorical_columns,
    correct_typos,
    ditto_dedup,
    drop_duplicate_rows,
    drop_missing_rows,
    drop_outlier_rows,
    drop_pattern_violation_rows,
    drop_typo_rows,
    impute_median_dummy,
    impute_median_mode,
    inject_duplicate,
    inject_missing,
    inject_outlier,
    inject_pattern_violation,
    inject_typo,
    isolation_forest_repair,
    iterative_impute,
    iterative_winsorize,
    knn_impute,
    near_duplicate_dedupe,
    near_duplicate_merge,
    numeric_columns,
    pattern_signature,
    repair_pattern_violations,
    run_quality_experiment,
    winsorize_outliers,
    zeroer_dedupe,
)
from modules.quality_impact.page import render

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / 'datasets/samples/quality_demo.csv'
BREAST_CANCER = ROOT / 'datasets/samples/breast_cancer.csv'
ADULT = ROOT / 'datasets/samples/adult.csv'
MOVIE = ROOT / 'datasets/samples/movie.csv'
AIRBNB = ROOT / 'datasets/samples/airbnb.csv'
RESTAURANT = ROOT / 'datasets/samples/restaurant.csv'


def _demo_df() -> pd.DataFrame:
    return load_csv(DEMO)


def _feats(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if c not in ('label', '__row_id')]


def test_quality_impact_page_entrypoint():
    spec = get_module('quality_impact')
    assert spec.page_entrypoint == 'modules.quality_impact.page:render'
    assert callable(render)


# ---------------------------------------------------------------------------
# 三个算法包：返回全部条件（clean / polluted / 四种清洗策略）
# ---------------------------------------------------------------------------

ALL_CONDITIONS = ['clean', 'polluted', 'strategy1', 'strategy2', 'strategy3', 'strategy4']
# 重复记录多两种清洗策略（ZeroER + Ditto），故比缺失/离群多 strategy5/strategy6
DUPLICATE_CONDITIONS = ALL_CONDITIONS + ['strategy5', 'strategy6']
# 拼写错误 / 模式违规各三种清洗策略（简单删行 + 统计修复 + BClean 共现修复）
THREE_STRATEGY_CONDITIONS = ['clean', 'polluted', 'strategy1', 'strategy2', 'strategy3']


@pytest.mark.parametrize('run_fn,algo_id,expected', [
    (run_missing, 'missing_baseline', ALL_CONDITIONS),
    (run_outlier, 'outlier_impact', ALL_CONDITIONS),
    (run_duplicate, 'duplicate_impact', DUPLICATE_CONDITIONS),
    (run_typo, 'typo_impact', THREE_STRATEGY_CONDITIONS),
    (run_pattern_violation, 'pattern_violation_impact', THREE_STRATEGY_CONDITIONS),
])
def test_algorithm_run_returns_all_conditions(run_fn, algo_id, expected):
    result = run_fn(
        {'dataset_path': str(DEMO)},
        {'target': 'label', 'rate': 0.1, 'seed': 0, 'classifier': 'logreg'},
    )
    assert isinstance(result, AlgorithmResult)
    assert result.algorithm == algo_id
    conditions = [c['condition'] for c in result.predictions['comparisons']]
    assert conditions == expected
    assert 'clean_f1' in result.metrics
    assert f'{expected[-1]}_f1' in result.metrics
    result.to_dict()  # 结果必须 JSON 可序列化（不含模型对象）


# ---------------------------------------------------------------------------
# 扰动器
# ---------------------------------------------------------------------------

def test_inject_missing_rate_approximate():
    polluted = inject_missing(_demo_df(), 'label', 0.5, seed=0)
    rate = polluted[_feats(polluted)].isna().sum().sum() / (len(polluted) * len(_feats(polluted)))
    assert 0.4 <= rate <= 0.6


def test_inject_missing_rate_zero_unchanged():
    polluted = inject_missing(_demo_df(), 'label', 0.0, seed=0)
    assert polluted[_feats(polluted)].isna().sum().sum() == 0


def test_inject_duplicate_row_count():
    df = _demo_df()
    polluted = inject_duplicate(df, 'label', 0.3, seed=0)
    assert len(polluted) == len(df) + round(len(df) * 0.3)


def test_inject_duplicate_creates_dirty_copies():
    df = _demo_df()
    polluted = inject_duplicate(df, 'label', 0.5, seed=0)
    feats = _feats(polluted)
    n_dup = len(polluted) - len(df)
    exact_dupes = polluted.duplicated(subset=feats).sum()
    # 部分副本应是「脏副本」（非精确复制），因此精确重复数 < 注入副本数
    assert exact_dupes < n_dup


def test_near_duplicate_dedupe_recovers_original_rows():
    df = _demo_df()
    polluted = inject_duplicate(df, 'label', 0.3, seed=0)
    cleaned = near_duplicate_dedupe(polluted, 'label')
    # 近似去重应清掉注入的副本，行数回落到原始行数附近
    assert len(cleaned) <= len(df)


def test_inject_outlier_preserves_shape_and_changes():
    df = _demo_df()
    polluted = inject_outlier(df, 'label', 0.3, seed=0)
    assert len(polluted) == len(df)
    assert not polluted.equals(df)


# ---------------------------------------------------------------------------
# 清洗器
# ---------------------------------------------------------------------------

def test_drop_missing_rows_removes_nan():
    polluted = inject_missing(_demo_df(), 'label', 0.3, seed=0)
    cleaned = drop_missing_rows(polluted, 'label')
    assert cleaned[_feats(cleaned)].isna().sum().sum() == 0
    assert len(cleaned) < len(polluted)


def test_impute_median_mode_no_nan():
    polluted = inject_missing(_demo_df(), 'label', 0.3, seed=0)
    cleaned = impute_median_mode(polluted, 'label')
    assert cleaned[_feats(cleaned)].isna().sum().sum() == 0
    assert len(cleaned) == len(polluted)


def test_impute_median_dummy_categorical_uses_missing_sentinel():
    # 组员 Median+Dummy 方法：类别列缺失填 'missing' 哑变量，而非并入众数
    df = _demo_df()
    df.loc[df.index[0], 'edu'] = np.nan
    cleaned = impute_median_dummy(df, 'label')
    assert cleaned['edu'].isna().sum() == 0
    assert 'missing' in cleaned['edu'].astype(str).values


def test_ditto_dedup_noop_without_manifest_entry():
    # quality_demo 不在 Ditto manifest 里，ditto_dedup 应原样返回
    df = _demo_df()
    cleaned = ditto_dedup(df, 'label')
    assert len(cleaned) == len(df)


def test_drop_duplicate_rows_removes_dupes():
    polluted = inject_duplicate(_demo_df(), 'label', 0.3, seed=0)
    cleaned = drop_duplicate_rows(polluted, 'label')
    assert cleaned.duplicated(subset=_feats(cleaned)).sum() == 0


def test_aggregate_duplicates_removes_dupes():
    polluted = inject_duplicate(_demo_df(), 'label', 0.3, seed=0)
    cleaned = aggregate_duplicates(polluted, 'label')
    assert cleaned.duplicated(subset=_feats(cleaned)).sum() == 0


def test_winsorize_reduces_range():
    df = _demo_df()
    polluted = inject_outlier(df, 'label', 0.3, seed=0)
    cleaned = winsorize_outliers(polluted, 'label')
    for col in numeric_columns(df, 'label'):
        poll = pd.to_numeric(polluted[col], errors='coerce').astype(float)
        clean = pd.to_numeric(cleaned[col], errors='coerce').astype(float)
        assert clean.max() <= poll.max() + 1e-9
        assert clean.min() >= poll.min() - 1e-9


# ---------------------------------------------------------------------------
# 复杂清洗策略：KNN/迭代插补、孤立森林/迭代截断、近似重复去重/合并
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('cleaner', [knn_impute, iterative_impute])
def test_complex_impute_no_nan(cleaner):
    polluted = inject_missing(_demo_df(), 'label', 0.3, seed=0)
    cleaned = cleaner(polluted, 'label')
    assert cleaned[_feats(cleaned)].isna().sum().sum() == 0
    assert len(cleaned) == len(polluted)


def test_isolation_forest_repair_preserves_shape():
    df = _demo_df()
    polluted = inject_outlier(df, 'label', 0.3, seed=0)
    cleaned = isolation_forest_repair(polluted, 'label')
    assert len(cleaned) == len(polluted)
    assert list(cleaned.columns) == list(polluted.columns)


def test_iterative_winsorize_reduces_range():
    df = _demo_df()
    polluted = inject_outlier(df, 'label', 0.3, seed=0)
    cleaned = iterative_winsorize(polluted, 'label')
    for col in numeric_columns(df, 'label'):
        poll = pd.to_numeric(polluted[col], errors='coerce').astype(float)
        clean = pd.to_numeric(cleaned[col], errors='coerce').astype(float)
        assert clean.max() <= poll.max() + 1e-9
        assert clean.min() >= poll.min() - 1e-9


@pytest.mark.parametrize('cleaner', [near_duplicate_dedupe, near_duplicate_merge])
def test_complex_duplicate_cleaners_remove_dupes(cleaner):
    polluted = inject_duplicate(_demo_df(), 'label', 0.3, seed=0)
    cleaned = cleaner(polluted, 'label')
    assert cleaned.duplicated(subset=_feats(cleaned)).sum() == 0
    assert len(cleaned) < len(polluted)


def test_zeroer_dedupe_removes_injected_duplicates():
    polluted = inject_duplicate(_demo_df(), 'label', 0.3, seed=0)
    cleaned = zeroer_dedupe(polluted, 'label')
    assert cleaned.duplicated(subset=_feats(cleaned)).sum() == 0
    assert len(cleaned) < len(polluted)


def test_zeroer_dedupe_deterministic():
    polluted = inject_duplicate(_demo_df(), 'label', 0.3, seed=0)
    a = zeroer_dedupe(polluted, 'label')
    b = zeroer_dedupe(polluted, 'label')
    assert a.equals(b)


# ---------------------------------------------------------------------------
# 拼写错误（typo）与模式违规（pattern violation）
# ---------------------------------------------------------------------------

def _string_cols(df: pd.DataFrame) -> list[str]:
    return categorical_columns(df, 'label')


def test_inject_typo_changes_strings():
    df = _demo_df()
    polluted = inject_typo(df, 'label', 0.5, seed=0)
    assert len(polluted) == len(df)
    cat = _string_cols(df)
    changed = (polluted[cat].astype(str) != df[cat].astype(str)).to_numpy().sum()
    assert changed > 0


def test_inject_typo_rate_zero_unchanged():
    df = _demo_df()
    assert inject_typo(df, 'label', 0.0, seed=0).equals(df)


def test_inject_pattern_violation_breaks_format():
    df = _demo_df()
    polluted = inject_pattern_violation(df, 'label', 0.5, seed=0)
    assert len(polluted) == len(df)
    for c in _string_cols(df):
        # 每个被改的值，其字符类别签名都不在干净签名集合里（格式被破坏）
        clean_sigs = {pattern_signature(v) for v in df[c].astype(str)}
        injected = polluted.loc[polluted[c].astype(str) != df[c].astype(str), c].astype(str)
        assert all(pattern_signature(v) not in clean_sigs for v in injected)
    changed = (polluted[_string_cols(df)].astype(str) != df[_string_cols(df)].astype(str)).to_numpy().sum()
    assert changed > 0


def test_drop_typo_rows_removes_typo_rows():
    # 拼写错误（编辑距离未知串）能被「疑似拼写错误」检测删掉
    polluted = inject_typo(_demo_df(), 'label', 0.3, seed=0)
    cleaned = drop_typo_rows(polluted, 'label')
    assert len(cleaned) < len(polluted)
    assert list(cleaned.columns) == list(polluted.columns)


def test_correct_typos_repairs_typos():
    # 词典纠正把编辑距离 ≤3 的未知串改回正确拼写，残留错误格数下降
    df = _demo_df()
    polluted = inject_typo(df, 'label', 0.3, seed=0)
    cleaned = correct_typos(polluted, 'label')
    assert len(cleaned) == len(polluted)
    assert list(cleaned.columns) == list(polluted.columns)
    cat = _string_cols(df)
    err_before = (polluted[cat].astype(str) != df[cat].astype(str)).to_numpy().sum()
    err_after = (cleaned[cat].astype(str) != df[cat].astype(str)).to_numpy().sum()
    assert err_after < err_before


def test_drop_pattern_violation_rows_removes_violations():
    # 格式违规（签名不在常见集合）能被格式过滤删掉
    polluted = inject_pattern_violation(_demo_df(), 'label', 0.3, seed=0)
    cleaned = drop_pattern_violation_rows(polluted, 'label')
    assert len(cleaned) < len(polluted)
    assert list(cleaned.columns) == list(polluted.columns)


def test_repair_pattern_violations_repairs():
    # 模式修复把格式违规的值换成该列高频合法值，违规签名计数下降
    df = _demo_df()
    polluted = inject_pattern_violation(df, 'label', 0.3, seed=0)
    cleaned = repair_pattern_violations(polluted, 'label')
    assert len(cleaned) == len(polluted)
    assert list(cleaned.columns) == list(polluted.columns)
    for c in _string_cols(df):
        clean_sigs = {pattern_signature(v) for v in df[c].astype(str)}
        before = sum(1 for v in polluted[c].astype(str) if pattern_signature(v) not in clean_sigs)
        after = sum(1 for v in cleaned[c].astype(str) if pattern_signature(v) not in clean_sigs)
        assert after < before


def test_pattern_signature_mapping():
    assert pattern_signature('CA') == 'AA'
    assert pattern_signature('ca') == 'aa'
    assert pattern_signature('Ca1') == 'Aa0'
    assert pattern_signature('2020-01-01') == '0000p00p00'


# ---------------------------------------------------------------------------
# 清洗质量指标（对照 ground truth）
# ---------------------------------------------------------------------------

def test_cleaning_quality_typo_dictionary_cleaner_repairs():
    # 拼写错误（编辑距离未知串）现在能被词典纠正（strategy2）检测并修复
    df = _demo_df()
    res = run_quality_experiment(df, 'label', 'typo', 0.3, 0, 'logreg')
    cq = res['cleaning_quality']
    assert set(cq) == {'strategy1', 'strategy2', 'strategy3'}
    d = cq['strategy2']
    assert d['error_rate_before'] > 0
    assert d['repair_recall'] > 0
    assert d['error_rate_after'] < d['error_rate_before']


# ---------------------------------------------------------------------------
# BClean 共现修复：在特征相关时能检测「取值错位」，在特征独立时退化为不修改
# ---------------------------------------------------------------------------

def test_bclean_repairs_corrupted_value_in_correlated_columns():
    # 两列强相关（b 由 a 决定），注入拼写错误（未知串）后 BClean 靠共现纠正一部分，
    # 使 a↔b 映射被打破的行数下降。
    rng = np.random.default_rng(7)
    n = 400
    a = rng.choice(['x', 'y', 'z', 'w'], size=n)
    df = pd.DataFrame({'a': a, 'label': 0})
    df['b'] = pd.Series(a).map({'x': 'P', 'y': 'Q', 'z': 'R', 'w': 'S'})
    polluted = inject_typo(df, 'label', 0.3, seed=3)

    def inconsistent(d):
        return int((d['b'] != d['a'].map({'x': 'P', 'y': 'Q', 'z': 'R', 'w': 'S'})).sum())

    before = inconsistent(polluted)
    cleaned = bclean_cooccurrence_repair(polluted, 'label')
    assert before > 0
    assert inconsistent(cleaned) < before


def test_bclean_no_signal_on_independent_features():
    # quality_demo 特征彼此独立，共现无信号 → BClean 修不对（修复召回率低于词典纠正）
    df = _demo_df()
    res = run_quality_experiment(df, 'label', 'typo', 0.3, 0, 'logreg')
    cq = res['cleaning_quality']
    assert cq['strategy2']['repair_recall'] > cq['strategy3']['repair_recall']


def test_bclean_noop_single_categorical_column():
    # 只有一列类别列时无上下文可用 → 原样返回
    df = pd.DataFrame({'a': ['x', 'y', 'x', 'y'], 'label': [0, 0, 1, 1]})
    cleaned = bclean_cooccurrence_repair(df, 'label')
    assert cleaned.equals(df)


def test_typo_dictionary_cleaner_repairs_on_adult():
    # adult 的类别列是词表（教育/职业等），编辑距离拼写错误能被词典纠正大幅修复
    df = load_csv(ADULT)
    res = run_quality_experiment(df, 'label', 'typo', 0.3, 0, 'logreg')
    s2 = res['cleaning_quality']['strategy2']  # 词典纠正
    assert s2['repair_recall'] > 0.5
    assert s2['error_rate_after'] < s2['error_rate_before']


def test_pattern_format_cleaner_repairs_on_adult():
    # adult 的模式违规（格式被破坏）能被格式修复（strategy2）修复，与拼写错误区分开
    df = load_csv(ADULT)
    res = run_quality_experiment(df, 'label', 'pattern_violation', 0.3, 0, 'logreg')
    s2 = res['cleaning_quality']['strategy2']  # 模式修复
    assert s2['repair_recall'] > 0.3
    assert s2['error_rate_after'] < s2['error_rate_before']


def test_cleaning_quality_missing_impute_recovers():
    # 缺失值：插补策略覆盖全部错误格（检测召回率=1），并降低残留错误率
    df = _demo_df()
    res = run_quality_experiment(df, 'label', 'missing', 0.3, 0, 'logreg')
    cq = res['cleaning_quality']['strategy2']  # 中位数/众数插补
    assert cq['detect_recall'] == 1.0
    assert cq['error_rate_after'] < cq['error_rate_before']
    assert cq['repair_recall'] is not None and cq['repair_recall'] > 0


def test_cleaning_quality_in_result_payload():
    # run_quality_experiment 返回 cleaning_quality，每个策略一组
    df = _demo_df()
    res = run_quality_experiment(df, 'label', 'outlier', 0.1, 0, 'logreg')
    assert 'cleaning_quality' in res
    assert set(res['cleaning_quality']) == {'strategy1', 'strategy2', 'strategy3', 'strategy4'}


# ---------------------------------------------------------------------------
# 公开数据集：Breast Cancer / Adult 可加载、可跑通
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('path,min_rows', [
    (BREAST_CANCER, 500),
    (ADULT, 20000),
    (MOVIE, 8000),
    (AIRBNB, 25000),
    (RESTAURANT, 10000),
])
def test_public_datasets_load(path, min_rows):
    df = load_csv(path)
    assert 'label' in df.columns
    assert len(df) >= min_rows
    assert set(pd.to_numeric(df['label'], errors='coerce').dropna().unique()) == {0.0, 1.0}


# 注：airbnb（2.6 万行 × 38 特征）与 restaurant（telephone/neighborhood 高基数列）
# 的 missing 实验会触发高维 one-hot / 迭代插补，单次极慢，仅进加载测试；其余加进运行测试。
@pytest.mark.parametrize('path', [BREAST_CANCER, ADULT, MOVIE])
def test_public_datasets_run_experiment(path):
    result = run_quality_experiment(load_csv(path), 'label', 'missing', 0.1, 0, 'logreg')
    conditions = [c['condition'] for c in result['comparisons']]
    assert conditions == ALL_CONDITIONS
    for f1 in result['downstream_metrics'].values():
        assert f1 is None or 0.0 <= f1 <= 1.0


# ---------------------------------------------------------------------------
# 任务书要求的健壮性：目标列缺失 / 单一类别 / 无法划分 / 不可序列化
# ---------------------------------------------------------------------------

def test_missing_target_raises():
    with pytest.raises(ValueError):
        run_quality_experiment(_demo_df(), 'nonexistent', 'missing', 0.1, 0, 'logreg')


def test_single_class_raises():
    df = _demo_df()
    df['label'] = '0'
    with pytest.raises(Exception):
        run_quality_experiment(df, 'label', 'missing', 0.1, 0, 'logreg')


def test_too_few_samples_raises():
    df = _demo_df().head(3)
    with pytest.raises(Exception):
        run_quality_experiment(df, 'label', 'missing', 0.1, 0, 'logreg')


def test_contract_rejects_unserializable_result():
    from sklearn.linear_model import LogisticRegression
    result = AlgorithmResult(
        task_type='quality_impact',
        algorithm='x',
        predictions={'model': LogisticRegression()},
        metrics={},
        metadata={},
    )
    with pytest.raises(TypeError):
        result.validate()

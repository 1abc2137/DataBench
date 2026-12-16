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
from modules.quality_impact.common import (
    aggregate_duplicates,
    drop_duplicate_rows,
    drop_missing_rows,
    drop_outlier_rows,
    impute_median_mode,
    inject_duplicate,
    inject_missing,
    inject_outlier,
    isolation_forest_repair,
    iterative_impute,
    iterative_winsorize,
    keep_most_complete,
    knn_impute,
    numeric_columns,
    run_quality_experiment,
    vote_aggregate_duplicates,
    winsorize_outliers,
)
from modules.quality_impact.page import render

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / 'datasets/samples/quality_demo.csv'
BREAST_CANCER = ROOT / 'datasets/samples/breast_cancer.csv'
ADULT = ROOT / 'datasets/samples/adult.csv'

# Adult 体量大、默认不提交，缺失时跳过相关用例，其余数据集照常测试
PUBLIC_DATASETS = [(BREAST_CANCER, 500)]
if ADULT.exists():
    PUBLIC_DATASETS.append((ADULT, 20000))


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


@pytest.mark.parametrize('run_fn,algo_id', [
    (run_missing, 'missing_baseline'),
    (run_outlier, 'outlier_impact'),
    (run_duplicate, 'duplicate_impact'),
])
def test_algorithm_run_returns_all_conditions(run_fn, algo_id):
    result = run_fn(
        {'dataset_path': str(DEMO)},
        {'target': 'label', 'rate': 0.1, 'seed': 0, 'classifier': 'logreg'},
    )
    assert isinstance(result, AlgorithmResult)
    assert result.algorithm == algo_id
    conditions = [c['condition'] for c in result.predictions['comparisons']]
    assert conditions == ALL_CONDITIONS
    assert 'clean_f1' in result.metrics
    assert 'strategy4_f1' in result.metrics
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
# 复杂清洗策略：KNN/迭代插补、孤立森林/迭代截断、投票聚合/保留最完整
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


@pytest.mark.parametrize('cleaner', [vote_aggregate_duplicates, keep_most_complete])
def test_complex_duplicate_cleaners_remove_dupes(cleaner):
    polluted = inject_duplicate(_demo_df(), 'label', 0.3, seed=0)
    cleaned = cleaner(polluted, 'label')
    assert cleaned.duplicated(subset=_feats(cleaned)).sum() == 0


# ---------------------------------------------------------------------------
# 公开数据集：Breast Cancer / Adult 可加载、可跑通
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('path,min_rows', PUBLIC_DATASETS)
def test_public_datasets_load(path, min_rows):
    df = load_csv(path)
    assert 'label' in df.columns
    assert len(df) >= min_rows
    assert set(pd.to_numeric(df['label'], errors='coerce').dropna().unique()) == {0.0, 1.0}


@pytest.mark.parametrize('path', [path for path, _ in PUBLIC_DATASETS])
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


# ---------------------------------------------------------------------------
# 多种子：向后兼容、聚合正确性、上限
# ---------------------------------------------------------------------------

def _run_missing(params: dict) -> AlgorithmResult:
    return run_missing(
        {'dataset_path': str(DEMO)},
        {'target': 'label', 'rate': 0.1, 'seed': 0, 'classifier': 'logreg', **params},
    )


def test_single_seed_matches_legacy_result():
    """n_seeds=1 时与不传该参数的结果完全一致。"""
    base = _run_missing({})
    with_n = _run_missing({'n_seeds': 1})
    assert base.predictions['comparisons'] == with_n.predictions['comparisons']
    assert base.predictions['downstream_metrics'] == with_n.predictions['downstream_metrics']


def test_multiseed_structure():
    result = _run_missing({'n_seeds': 3})
    multi = result.predictions['multiseed']
    assert set(multi) == set(ALL_CONDITIONS)
    assert result.metadata['n_seeds'] == 3
    assert result.metadata['seeds'] == [0, 1, 2]
    for item in multi.values():
        assert item['n'] == 3
        assert item['f1_std'] >= 0
        assert item['f1_min'] <= item['f1_mean'] <= item['f1_max']
    result.to_dict()  # 仍然可以 JSON 序列化


def test_multiseed_mean_matches_manual_runs():
    """聚合结果必须与逐个种子手动运行后的均值一致。"""
    multi = _run_missing({'n_seeds': 3}).predictions['multiseed']
    manual = [
        run_quality_experiment(_demo_df(), 'label', 'missing', 0.1, s, 'logreg')
        for s in (0, 1, 2)
    ]
    for cond in ALL_CONDITIONS:
        expected = float(np.mean([r['downstream_metrics'][f'{cond}_f1'] for r in manual]))
        assert multi[cond]['f1_mean'] == pytest.approx(expected, abs=1e-9)


def test_n_seeds_is_capped():
    result = _run_missing({'n_seeds': 99})
    assert result.metadata['n_seeds'] == 10


def test_ditto_dedup_skips_other_dataset():
    """Ditto 重复组只对 Restaurant 有效，其它数据必须原样返回。"""
    from modules.quality_impact.common import ditto_dedup

    df = _demo_df()
    assert len(ditto_dedup(df, 'label')) == len(df)

def test_ditto_dedup_applies_on_movie():
    """Movie 已在 manifest 中，Ditto 去重应实际删除重复行。"""
    from modules.quality_impact.common import ditto_dedup

    df = load_csv(ROOT / 'datasets/samples/movie.csv')
    assert len(ditto_dedup(df, 'label')) < len(df)

def test_impute_median_dummy_marks_missing_category():
    """Median+Dummy：数值列填中位数，类别列保留 "missing" 取值。"""
    from modules.quality_impact.common import impute_median_dummy

    polluted = inject_missing(_demo_df(), 'label', 0.3, seed=0)
    cleaned = impute_median_dummy(polluted, 'label')
    assert cleaned[_feats(cleaned)].isna().sum().sum() == 0
    assert (cleaned['edu'].astype(str) == 'missing').any()

def test_categorical_encoding_consistent():
    """同一类别在训练集/测试集/清洗后数据中编号必须一致。"""
    from modules.quality_impact.common import fit_encoder, transform

    df = _demo_df()
    spec = fit_encoder(df, 'label')
    a, _ = transform(df, 'label', spec)
    shuffled = df.sample(frac=1, random_state=1)
    b, _ = transform(shuffled, 'label', spec)
    assert (a['edu'] == b['edu'].reindex(a.index)).all()
    assert (a['region'] == b['region'].reindex(a.index)).all()

def test_cleaning_quality_metrics():
    """清洗质量：污染后漏检率 1、干净行纯度为 1、删除策略保留率为 1。"""
    result = run_quality_experiment(_demo_df(), 'label', 'duplicate', 0.3, 0, 'logreg')
    cq = result['cleaning_quality']
    assert cq['clean']['purity'] == 1.0
    assert cq['polluted']['missed_dirty_rate'] == 1.0
    assert cq['strategy1']['keep_rate'] == 1.0
    assert 0.0 <= cq['strategy1']['purity'] <= 1.0

def test_imputation_error_metrics():
    """缺失实验应输出插补误差：删除策略不产插补值，中位数/哑变量策略命中率不同。"""
    r = run_quality_experiment(_demo_df(), 'label', 'missing', 0.3, 0, 'logreg')
    cq = r['cleaning_quality']
    assert cq['strategy1']['impute_evaluated_cells'] == 0
    assert cq['strategy2']['impute_evaluated_cells'] > 0
    assert 0.0 <= cq['strategy2']['impute_categorical_hit'] <= 1.0
    assert cq['strategy3']['impute_categorical_hit'] == 0.0

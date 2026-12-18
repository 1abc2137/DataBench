"""模式违规扰动与清洗：对比原始 / 污染 / 删格式违规行 / 模式修复 / BClean 共现修复五种条件。"""

from modules.quality_impact.common import build_algorithm_run

run = build_algorithm_run('pattern_violation', 'pattern_violation_impact')

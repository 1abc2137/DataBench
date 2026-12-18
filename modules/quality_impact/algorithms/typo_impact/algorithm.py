"""拼写错误扰动与清洗：对比原始 / 污染 / 删疑似拼写错误行 / 词典纠正 / BClean 共现修复五种条件。"""

from modules.quality_impact.common import build_algorithm_run

run = build_algorithm_run('typo', 'typo_impact')

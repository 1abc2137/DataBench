# Ditto 实体匹配实验产物

本目录保存“用 Ditto 做重复检测”这一扩展实验的**可复现产物**。模型权重（约 800MB/个）不提交，只保留重复组与说明。

## 这是什么

CleanML 论文的重复检测器是键碰撞和 ZeroER。我们额外引入 Ditto（BERT 系实体匹配模型）作为更强的检测器，比较它对下游分类任务的影响。

目前已覆盖三个数据集，每个数据集独立训练一个模型：

| 数据集 | 键列（正样本依据） | 训练/测试 F1 | 重复组 | 涉及行数 |
|---|---|---|---|---|
| Restaurant | `telephone` | 0.996 / 0.989 | 1,327 | 2,675 |
| Airbnb | `latitude + longitude` | 0.999 / 1.000 | 2,693 | 6,168 |
| Movie | `title + year` | 0.997 / 0.995 | 4,128 | 8,370 |

通用设置：`distilbert-base-uncased`，3 epochs，batch 16，max_len 128，阈值 0.5，GPU（RTX 5060 8GB）。

## 文件

| 文件 | 说明 |
|---|---|
| `manifest.json` | 数据集识别表：特征列名集合 → 重复组文件 + 行数 |
| `groups.json` | Restaurant 的重复组 |
| `groups_airbnb.json` | Airbnb 的重复组 |
| `groups_movie.json` | Movie 的重复组 |
| `results.md` | 训练指标、推理统计、下游 F1 对比 |
| `patches.md` | 为适配新版依赖对 Ditto 源码做的 4 处修改 |

## 接入方式

`common.py` 的 `ditto_dedup()` 通过**特征列名集合**识别当前数据集，读取 `manifest.json` 中对应的重复组文件；识别不到则原样返回，避免误删。

行号对应各自 `datasets/samples/<name>.csv` 的行序（0-based）。

## 复现步骤

```powershell
# 1. 克隆并安装环境（详见 patches.md）
git clone https://github.com/megagonlabs/ditto.git

# 2. 按数据集生成配对数据（写入 ditto/data/<name>/，并注册 configs.json）
python make_pairs_generic.py

# 3. 逐数据集训练
python train_ditto.py --task airbnb/cleanml --lm distilbert --n_epochs 3 --batch_size 16 --max_len 128 --save_model
python train_ditto.py --task movie/cleanml  --lm distilbert --n_epochs 3 --batch_size 16 --max_len 128 --save_model

# 4. 推理并合并重复组（输出到本目录）
python score_all.py
```

## 注意

- 模型文件、训练日志、`ditto/.venv` 都不提交；
- 该实验属于本组扩展，不是 CleanML 原文方法；
- 重复组针对具体数据集生成，换数据需重新训练。

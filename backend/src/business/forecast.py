import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from .trays import matrix, split_trays

MODEL_PARAMS = dict(max_iter=110, max_leaf_nodes=11, min_samples_leaf=13,
                    learning_rate=.09, l2_regularization=.2, random_state=411129)


class Forecast:
    """拟合结果：模型、待处理行、整盘残差缓冲与留出指标。"""

    def __init__(self, model, pending, margin, metrics, holdout=None, observed=None):
        self.model = model
        self.pending = pending
        self.margin = margin
        self.metrics = metrics
        self.holdout = holdout or []
        self.observed = observed if observed is not None else np.array([])

    def rates(self, rows, plants_values=None):
        """预测每株损耗率（裁剪到 [0,1]）。

        ``plants_values`` 可覆盖特征中的株数列：半盘记录归并到整盘口径评分时，
        模型的 plants 特征取整盘总株数，保证等价半盘与整盘落在同一评分尺度。
        """
        data = matrix(rows)
        if plants_values is not None:
            plants_index = ("depth", "moisture", "root", "minutes", "plants").index("plants")
            for index, value in enumerate(plants_values):
                data[index][plants_index] = float(value)
        return np.clip(self.model.predict(data), 0, 1)

    def counts(self, rows):
        """预测损耗株数 = 损耗率 × 各行自身株数（旧口径）。"""
        return self.rates(rows) * np.array([row["plants"] for row in rows], dtype=float)


def fit_forecast(rows):
    source, holdout, pending = split_trays(rows)
    src_total = np.array([row["plants"] for row in source], dtype=float)
    src_loss = np.array([row["loss"] for row in source], dtype=float)
    model = HistGradientBoostingRegressor(**MODEL_PARAMS)
    model.fit(matrix(source), src_loss / src_total, sample_weight=src_total)

    observed = np.array([row["loss"] for row in holdout], dtype=float)
    holdout_counts = np.clip(model.predict(matrix(holdout)), 0, 1) * np.array(
        [row["plants"] for row in holdout], dtype=float
    )
    residuals = observed - holdout_counts
    margin = max(0.0, float(np.quantile(residuals, .8, method="higher")))
    baseline = (src_loss.sum() / src_total.sum()) * np.array(
        [row["plants"] for row in holdout], dtype=float
    )
    metrics = {
        "盲测损耗数量 MAE": float(np.abs(residuals).mean()),
        "按总率的盲测 MAE": float(np.abs(observed - baseline).mean()),
        "每盘残差缓冲（株）": margin,
    }
    return Forecast(model, pending, margin, metrics, holdout, observed)


def train(rows):
    """旧接口：返回 (待处理行, 预测损耗株数, 缓冲, 指标)。"""
    forecast = fit_forecast(rows)
    return forecast.pending, forecast.counts(forecast.pending), forecast.margin, forecast.metrics

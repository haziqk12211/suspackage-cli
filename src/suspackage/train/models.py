"""Sklearn transformer definitions required to unpickle trained ModelBundle pipelines."""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin

DENSITY_BASE = "x_py_kb"


class FeatureBuilder(BaseEstimator, TransformerMixin):
    """Select columns, add per-KB densities, optionally log1p counts.

    Densities are count / (x_py_kb + 1). x_py_kb itself is never passed to the model.
    """

    def __init__(self, columns=(), drop_prefixes=(), drop_cols=(), use_density=True, log1p=False):
        self.columns = columns
        self.drop_prefixes = drop_prefixes
        self.drop_cols = drop_cols
        self.use_density = use_density
        self.log1p = log1p

    def _frame(self, X) -> pd.DataFrame:
        if not isinstance(X, pd.DataFrame):
            X = pd.DataFrame(X, columns=list(self.columns))
        missing = [c for c in self.columns if c not in X.columns]
        if missing:
            raise KeyError(f"missing input columns: {missing}")
        return X[list(self.columns)]

    def fit(self, X, y=None):
        self._frame(X)
        drop, prefixes = set(self.drop_cols), tuple(self.drop_prefixes)
        kept = [
            c for c in self.columns
            if c != DENSITY_BASE and c not in drop and not c.startswith(prefixes)
        ]
        dens = [c for c in kept if c.startswith("c_")] if (self.use_density and DENSITY_BASE in self.columns) else []
        self.kept_ = kept
        self.density_cols_ = dens
        self.feature_names_ = kept + [f"d_{c}" for c in dens]
        self.log_idx_ = []
        return self

    def transform(self, X):
        X = self._frame(X)
        out = X[self.kept_].to_numpy(dtype=float)
        if self.density_cols_:
            kb = X[DENSITY_BASE].to_numpy(dtype=float) + 1.0
            dens = X[self.density_cols_].to_numpy(dtype=float) / kb[:, None]
            out = np.hstack([out, dens])
        if self.log_idx_:
            out = out.copy()
            out[:, self.log_idx_] = np.log1p(np.clip(out[:, self.log_idx_], 0, None))
        return out

    def get_feature_names_out(self, input_features=None):
        return np.array(self.feature_names_)

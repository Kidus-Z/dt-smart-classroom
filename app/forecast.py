"""Analytics layer 2: the machine-learning forecast.

Loads the model trained by ml/train_model.py and predicts a room's
temperature 15 minutes ahead from the twin's current state.
"""
from pathlib import Path

import joblib
import pandas as pd


class Forecaster:
    def __init__(self, model_path):
        self.model = None
        path = Path(model_path)
        if not path.exists():
            print(f"No forecast model at {path}: run ml/train_model.py first. Continuing without ML.")
            return
        bundle = joblib.load(path)
        self.model = bundle["model"]
        self.features = bundle["features"]
        self.name = bundle["name"]
        self.horizon = bundle["horizon_min"]
        if hasattr(self.model, "n_jobs"):
            self.model.n_jobs = 1          # one row at a time: extra threads only slow it down
        print(f"Loaded forecast model: {self.name}, {self.horizon} min ahead")

    def predict(self, features):
        """features: dict with every name in self.features. Returns degrees C, or None."""
        if self.model is None or any(features.get(f) is None for f in self.features):
            return None
        row = pd.DataFrame([[features[f] for f in self.features]], columns=self.features)
        return round(float(self.model.predict(row)[0]), 2)
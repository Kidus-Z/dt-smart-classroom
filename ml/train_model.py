"""STEP B: train, compare and save the temperature forecast model.

Follows the same steps as the class notebook:
  STEP 1 split the data, STEP 2 train, STEP 3 predict,
  STEP 4 evaluate (MSE, R-squared), then plot actual vs predicted.
Extras for a time series:
  - we split by DAY, so the test days are never seen during training
  - we compare against a baseline ("the temperature will not change")
  - we compare two models (Linear Regression, as in class, and Random Forest)
    and keep the better one

Run from the project root:
    python ml/train_model.py
"""
import json
from pathlib import Path

import joblib
import matplotlib
matplotlib.use("Agg")                     # save plots to files instead of opening windows
import matplotlib.pyplot as plt
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

ML_DIR = Path(__file__).resolve().parent
FEATURES = ["temp_now", "temp_change_5min", "occupancy", "upcoming_occupancy",
            "ac_power_kw", "supply_air_c", "outdoor_temp_c"]
TARGET = "temp_in_15min"
LIMIT_C = 26.0

df = pd.read_csv(ML_DIR / "training_data.csv")
print(f"Loaded {len(df)} rows from {df['day'].nunique()} simulated days")

# STEP 1: split into training and testing sets (by day: first 80% of days train, last 20% test)
test_days = df["day"] >= df["day"].quantile(0.8)
train, test = df[~test_days], df[test_days]
X_train, y_train = train[FEATURES], train[TARGET]
X_test, y_test = test[FEATURES], test[TARGET]
print(f"Training rows: {len(train)}   Testing rows: {len(test)}\n")


def evaluate(y_true, y_pred):
    hot_true, hot_pred = y_true > LIMIT_C, y_pred > LIMIT_C
    caught = (hot_true & hot_pred).sum()
    return {
        "mse": mean_squared_error(y_true, y_pred),
        "mae": mean_absolute_error(y_true, y_pred),
        "r2": r2_score(y_true, y_pred),
        "overheat_recall": caught / max(1, hot_true.sum()),       # real overheats we warned about
        "overheat_precision": caught / max(1, hot_pred.sum()),    # warnings that were right
    }


# STEP 2: train two models
models = {
    "Linear Regression": LinearRegression(),
    "Random Forest": RandomForestRegressor(n_estimators=60, max_depth=12, n_jobs=-1, random_state=0),
}
for name, m in models.items():
    m.fit(X_train, y_train)

lin = models["Linear Regression"]
print("Linear Regression coefficients (how much each feature moves the prediction):")
for feat, coef in zip(FEATURES, lin.coef_):
    print(f"  {feat:<20} {coef:+.4f}")
rf = models["Random Forest"]
print("\nRandom Forest feature importance (share of the decisions each feature drives):")
for feat, imp in sorted(zip(FEATURES, rf.feature_importances_), key=lambda x: -x[1]):
    print(f"  {feat:<20} {imp:.1%}")

# STEP 3 + 4: predict on the test set and evaluate, including the "no change" baseline
results = {"Baseline (no change)": evaluate(y_test, test["temp_now"])}
predictions = {}
for name, m in models.items():
    predictions[name] = m.predict(X_test)
    results[name] = evaluate(y_test, predictions[name])

print(f"\n{'':<22}{'MSE':>7}{'MAE (C)':>9}{'R2':>7}{'Overheat caught':>17}{'Warnings right':>16}")
for name, r in results.items():
    print(f"{name:<22}{r['mse']:>7.3f}{r['mae']:>9.3f}{r['r2']:>7.3f}"
          f"{r['overheat_recall']:>17.0%}{r['overheat_precision']:>16.0%}")

best = min(models, key=lambda n: results[n]["mae"])
gain = 100 * (1 - results[best]["mae"] / results["Baseline (no change)"]["mae"])
print(f"\nBest model: {best}. Its average error is {gain:.0f}% smaller than the baseline's.")

# Visualize: actual vs predicted for both models (like the class notebook)
fig, axes = plt.subplots(1, 2, figsize=(12, 5.5), sharex=True, sharey=True)
lims = [y_test.min(), y_test.max()]
for ax, (name, pred) in zip(axes, predictions.items()):
    ax.scatter(y_test, pred, s=2, alpha=0.3, color="tab:blue", label="Test rows")
    ax.plot(lims, lims, color="red", label="Perfect prediction")
    ax.set_title(f"{name}: MAE {results[name]['mae']:.2f} C, R2 {results[name]['r2']:.3f}")
    ax.set_xlabel("Actual temperature in 15 min (C)")
    ax.grid(True)
axes[0].set_ylabel("Predicted temperature in 15 min (C)")
axes[0].legend()
plt.savefig(ML_DIR / "actual_vs_predicted.png", dpi=120, bbox_inches="tight")

# Visualize: one test day for the lab, forecast plotted at the time it is for
day_no = test[test["room_id"] == "R-203"].groupby("day")["temp_now"].max().idxmax()
day = test[(test["day"] == day_no) & (test["room_id"] == "R-203")]
plt.figure(figsize=(10, 4.5))
plt.plot(day["minute"] / 60, day["temp_now"], label="Measured", color="gray")
plt.plot((day["minute"] + 15) / 60, models[best].predict(day[FEATURES]),
         label=f"Forecast made 15 min earlier ({best})", color="tab:orange")
plt.axhline(LIMIT_C, color="red", linestyle="--", label="26 C limit")
plt.xlabel("Hour of day")
plt.ylabel("Temperature (C)")
plt.title(f"Computer Lab (R-203), unseen test day {day_no}")
plt.legend()
plt.grid(True)
plt.savefig(ML_DIR / "forecast_example_day.png", dpi=120, bbox_inches="tight")

# save the best model and all scores
joblib.dump({"model": models[best], "features": FEATURES, "name": best, "horizon_min": 15},
            ML_DIR / "temp_forecast.joblib")
(ML_DIR / "metrics.json").write_text(json.dumps(
    {"best_model": best, "results": {n: {k: round(float(v), 4) for k, v in r.items()} for n, r in results.items()}},
    indent=2))
print("Saved temp_forecast.joblib, metrics.json, actual_vs_predicted.png, forecast_example_day.png")
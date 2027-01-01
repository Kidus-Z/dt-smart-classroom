# Smart Classroom Digital Twin

A live digital twin of one floor of an academic building: four rooms, two central AC units and 20 sensors. It takes in sensor data, keeps a graph model of the building up to date, raises alerts, forecasts overheating 15 minutes ahead, and sends commands back to the AC units.

The sensor data comes from a physics-based simulator, not real hardware.

![Forecast against measured temperature on an unseen test day](ml/forecast_example_day.png)

## How it works

```mermaid
flowchart LR
    S[Simulator] -->|sensor readings| M[Mosquitto MQTT]
    M --> A[FastAPI server<br/>clean, analyze, forecast]
    A --> G[(Memgraph<br/>current state)]
    A --> T[(TimescaleDB<br/>history)]
    A -->|REST and WebSocket| D[Web dashboard]
    D -->|commands| A
    A -->|commands| M
    M -->|commands| S
```

- **Cleaning:** each reading is labelled good, missing or rejected. Duplicates are dropped, and a sudden jump is accepted only if the next reading confirms it.
- **Graph model:** buildings, rooms, AC units, vents and sensors are linked, so an AC fault can be traced to the rooms it affects.
- **Alerts:** high temperature, high CO2, humidity, energy waste, AC fault and predicted overheating. Temperature, CO2 and humidity alerts use hysteresis so they don't flicker on and off.
- **Two-way control:** the dashboard can change an AC unit's mode, setpoint and fan speed.

## Forecast results

Trained on 40 simulated days, with the last 20% of days held out for testing.

| Model | Mean error (°C) | R² | Overheats caught |
|---|---|---|---|
| Baseline (no change) | 0.333 | 0.922 | 89% |
| Linear Regression | 0.262 | 0.957 | 96% |
| **Random Forest** | **0.133** | **0.987** | **98%** |

These scores are on simulated data. Real buildings are noisier, so expect lower accuracy there.

## Run it

You need Docker and Python 3.10 or newer.

```bash
git clone https://github.com/Kidus-Z/dt-smart-classroom.git
cd dt-smart-classroom
docker compose up -d
pip install -r app/requirements.txt -r simulator/requirements.txt
python graph/seed_graph.py
```

Then start the server and the simulator in two terminals:

```bash
uvicorn main:app --app-dir app --port 8000
```

```bash
python simulator/simulator.py
```

Open `dashboard/index.html` in a browser. The API docs are at http://localhost:8000/docs.

To see an alert, inject a fault:

```bash
python simulator/send_command.py scenario ac_fault AC-02
```

To retrain the model:

```bash
pip install -r ml/requirements.txt
python ml/generate_training_data.py
python ml/train_model.py
```

## Limitations

- The API and MQTT broker have no authentication, and the database password is a development default. Run it locally only.
- The model has not been tested on real sensor data.

## Credits

Group project for EEEE 489 (Digital Twins) at RIT Dubai. I led the development.

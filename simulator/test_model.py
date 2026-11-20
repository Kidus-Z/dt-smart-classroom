import json
from pathlib import Path

from model import SiteModel

site = json.loads((Path(__file__).resolve().parent.parent / "config" / "site.json").read_text())
model = SiteModel(site, start_minute=6 * 60, seed=1)

for i in range(13 * 60):            # 13 simulated hours: 06:00 -> 19:00
    if model.minute == 13 * 60:
        model.apply_scenario("ac_fault", "AC-02")
    model.step()
    if model.minute % 60 == 0:      # print once per simulated hour
        r = model.rooms
        print(f"{model.minute // 60:02d}:00 out={model.outdoor_temp:4.1f}  "
              + "  ".join(f"{k}: {v.temp:4.1f}C {v.co2:5.0f}ppm {v.occupancy:2d}p" for k, v in r.items())
              + f"  AC-02: {model.acs['AC-02'].power_kw:4.1f}kW supply {model.acs['AC-02'].supply_temp:4.1f}C")
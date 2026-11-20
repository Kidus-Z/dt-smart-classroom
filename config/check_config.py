import json
from pathlib import Path

site = json.loads(Path(__file__).parent.joinpath("site.json").read_text())

rooms = site["rooms"]
acs = site["centralAcs"]
sensor_count = len(rooms) * len(site["sensorTypes"]["room"]) + len(acs) * len(site["sensorTypes"]["ac"])

print("Rooms:", [r["roomId"] for r in rooms])
print("ACs:", [a["acId"] for a in acs])
print("Vents:", [(v["ventId"], v["acId"], "->", v["roomId"]) for v in site["vents"]])
print("Sensors that will be created:", sensor_count)
print("Class sessions:", len(site["classSessions"]))
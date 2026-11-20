"""Send a command or a demo scenario to the simulator through MQTT.

Examples:
  python simulator/send_command.py cmd AC-01 fanSpeed=high
  python simulator/send_command.py cmd AC-02 mode=off
  python simulator/send_command.py cmd AC-01 setpoint=21.5
  python simulator/send_command.py scenario ac_fault AC-02
  python simulator/send_command.py scenario ac_fault AC-02 active=false
  python simulator/send_command.py scenario crowd R-202 value=45
"""
import json
import sys

import paho.mqtt.client as mqtt


def parse_value(text):
    if text in ("true", "false"):
        return text == "true"
    try:
        return float(text) if "." in text else int(text)
    except ValueError:
        return text


args = sys.argv[1:]
if len(args) >= 2 and args[0] == "cmd":
    topic = f"campus/cmd/{args[1]}"
    payload = {}
    extras = args[2:]
elif len(args) >= 3 and args[0] == "scenario":
    topic = "campus/sim/scenario"
    payload = {"name": args[1], "target": args[2]}
    extras = args[3:]
else:
    sys.exit(__doc__)

for item in extras:
    key, value = item.split("=", 1)
    payload[key] = parse_value(value)

client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
client.connect("localhost", 1883)
client.loop_start()
info = client.publish(topic, json.dumps(payload), qos=1)
info.wait_for_publish()
client.loop_stop()
client.disconnect()
print(f"Sent to {topic}: {payload}")
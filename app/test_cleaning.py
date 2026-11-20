from cleaning import Cleaner

c = Cleaner()
tests = [
    ("S-R201-TEMP", "temperature", 23.1,  "normal reading"),
    ("S-R201-TEMP", "temperature", 23.3,  "small change"),
    ("S-R201-TEMP", "temperature", 69.9,  "spike x3: out of range"),
    ("S-R201-TEMP", "temperature", -23.3, "negative: out of range"),
    ("S-R201-TEMP", "temperature", None,  "missing value"),
    ("S-R201-TEMP", "temperature", 23.4,  "back to normal"),
    ("S-R201-CO2",  "co2",         1040,  "normal CO2"),
    ("S-R201-CO2",  "co2",         3120,  "spike x3: in range but jumped 2080"),
    ("S-R201-CO2",  "co2",         1045,  "normal again"),
    ("S-AC01-PWR",  "power",       0.0,   "AC off"),
    ("S-AC01-PWR",  "power",       11.9,  "AC switched on: big but real jump"),
]
for sid, typ, val, note in tests:
    quality, _ = c.check(sid, typ, val)
    print(f"{sid:<12} {str(val):>7}  ->  {quality:<8}  ({note})")

print()
print("duplicate test:", c.is_duplicate("campus/b1/f2/R-201/env", "08:31"),
      c.is_duplicate("campus/b1/f2/R-201/env", "08:31"),
      c.is_duplicate("campus/b1/f2/R-201/env", "08:32"))
print(c.stats)
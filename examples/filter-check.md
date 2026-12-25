# Bandpass filter check

Works with `python -m sweeppilot --demo`, where the simulated filter drifts
lower with every step until it misses the last limit.

Settings: 300-600 MHz, 201 points, averaging 3

| # | What to do | Save as | Limit |
|---|---|---|---|
| 1 | Connect the filter | filter_a | S21 > -1 dB @ 433 MHz; S11 < -15 dB @ 433 MHz; S21 < -15 dB @ 550-600 MHz |
| 2 | Tighten the connectors | filter_b | S21 > -1 dB @ 433 MHz |
| 3 | Turn the filter around | filter_c | S21 > -1 dB @ 433 MHz |
| 4 | Warm the filter with your hand | filter_d | S21 > -1 dB @ 433 MHz |

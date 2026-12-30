# Battery in the German day-ahead market

How much revenue does a battery lose if it cannot discharge between 12:00 and 16:00?

I optimize a 10 MW / 20 MWh battery on German day-ahead prices for one full year
(1 October 2025 to 30 September 2026, 15-minute prices) and compare two scenarios:

- **Scenario 1:** charging and discharging at any time
- **Scenario 2:** no discharging from 12:00 to 16:00, charging is still allowed

## Result

| | Scenario 1 | Scenario 2 | Change |
|---|---:|---:|---:|
| Revenue (EUR) | 852,299 | 849,274 | -0.35 % |
| Revenue (EUR/MW) | 85,230 | 84,927 | -0.35 % |
| Full cycles per year | 543 | 541 | -0.5 % |

The loss is small because prices are low at midday, so the battery mostly charges at this time.
Only 4 % of the discharging in Scenario 1 is in these hours, and Scenario 2 moves most of it to other hours.
The same 4-hour restriction from 18:00 to 22:00 would cost about 18 %.

![Three days in January](figures/days_winter.png)

## Where to look

| File | Content |
|---|---|
| `battery_analysis.ipynb` | step by step: prices, model, results and sensitivities (start here) |
| `main_DA_BESS.py` | the optimization model |
| `results_DA_BESS.xlsx` | results for the year, each month, each day and each 15 minutes |
| `figures/` | plots |
| `data/smard_prices.csv` | prices from SMARD.de |

## Method

- Mixed-integer linear program (MILP) with Pyomo and HiGHS
- 48 h rolling horizon: I solve two days, keep the first day and move forward by one day
- The state of charge is carried over to the next day, so the battery can keep energy for tomorrow
  (opportunity cost)
- A binary variable avoids charging and discharging at the same time. This is important with negative prices

## Assumptions

- 88 % round-trip efficiency, SoC between 10 % and 90 %, maximum 1.5 cycles per day
- One full cycle means charging and discharging the usable capacity (16 MWh) once
- Prices are known in advance inside each two-day window, so the revenue is optimistic
- I tested this with one run with 10 % random price noise: the revenue is about 8 % lower and the
  restriction costs about 0.2 %
- The battery does not change the market price
- No fees, taxes, investment cost or aging cost


## Data

Bundesnetzagentur | SMARD.de, CC BY 4.0

# Battery in the German day-ahead market

How much revenue does a battery lose if it cannot discharge between 12:00 and 16:00?

I optimize a 10 MW / 20 MWh battery on German day-ahead prices for one full year
(1 October 2025 to 30 September 2026, 15-minute prices) and compare two scenarios:

- **Scenario 1:** charging and discharging at any time
- **Scenario 2:** no discharging from 12:00 to 16:00, charging is still allowed

## Result

| | Scenario 1 | Scenario 2 | Change |
|---|---:|---:|---:|
| Revenue (EUR) | 890,520 | 886,291 | -0.47 % |
| Revenue (EUR/MW) | 89,052 | 88,629 | -0.47 % |
| Full cycles per year | 533 | 526 | -1.2 % |

The loss is small because prices are low at midday, so the battery mostly charges at this time.
The same 4-hour restriction from 18:00 to 22:00 would cost about 19 %.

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
- One full cycle is a throughput of two times the capacity (one charge and one discharge)
- Prices are known in advance, so the revenue is an upper limit. With 10 % price noise the revenue is
  about 10 % lower and the restriction on those hours costs about 0.3 %
- The battery does not change the market price
- No fees, taxes, investment cost or aging cost


## Data

Bundesnetzagentur | SMARD.de, CC BY 4.0

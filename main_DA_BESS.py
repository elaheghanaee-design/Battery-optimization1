"""
Day-ahead BESS scheduling model for Germany

Main features
-------------
- Standalone battery (10 MW / 20 MWh), day-ahead market only
- 15-minute prices, one year (1 Oct 2025 - 30 Sep 2026)
- 48 h rolling horizon, 24 h implemented
- SoC is carried over from day to day
- Scenario 1: no restriction
- Scenario 2: no discharging between 12:00 and 16:00
- Extra test: the battery plans with 10 % price noise

Install:
    pip install numpy pandas pyomo highspy openpyxl matplotlib

Run:
    python main_DA_BESS.py
"""

from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pyomo.environ as pyo


# =========================================================
# FILE PATHS
# =========================================================

BASE_DIR = Path(__file__).resolve().parent

PRICE_FILE = BASE_DIR / "data" / "smard_prices.csv"
OUTPUT_FILE = BASE_DIR / "results_DA_BESS.xlsx"
FIGURE_DIR = BASE_DIR / "figures"


# =========================================================
# PARAMETERS
# =========================================================

DT = 0.25                   # h, 15-minute prices

# I optimize 48 h and implement only the first 24 h. In this way the battery
# also sees tomorrow and can keep energy if it is worth more the next day.
HORIZON_DAYS = 2

PBESS = 10.0                # MW
RATED_CAPACITY = 20.0       # MWh

ETA_ROUND_TRIP = 0.88
ETA_CH = ETA_ROUND_TRIP ** 0.5
ETA_DIS = ETA_ROUND_TRIP ** 0.5

# The battery is used between 10 % and 90 % of its capacity
SOC_MIN = 0.10 * RATED_CAPACITY    # 2 MWh
SOC_MAX = 0.90 * RATED_CAPACITY    # 18 MWh
INITIAL_SOC = SOC_MIN              # only at the start of the year
USABLE_CAPACITY = SOC_MAX - SOC_MIN    # 16 MWh

# There is no aging cost in the model, so I limit the cycles instead
MAX_CYCLES_PER_DAY = 1.5

# Switches: True = on, False = off
RUN_OPTIMIZATION = True     # False = only draw the figures from the saved Excel file
USE_CYCLE_LIMIT = True
RUN_NOISE_TEST = True

# Noise test: the battery sees prices with a random error
PRICE_NOISE = 0.10          # 0.10 = 10 % standard deviation
SEED = 1                    # same random numbers in every run

# Scenario 2: no discharging from 12:00 to 16:00 (German local time)
BAN_START = 12
BAN_END = 16

# Periods to plot: (first day, number of days, file name)
PERIODS = [
    ("2026-01-07", 3, "days_winter.png"),
    ("2026-06-22", 3, "days_summer.png"),
    ("2026-01-05", 14, "two_weeks_winter.png"),
    ("2026-06-15", 14, "two_weeks_summer.png"),
]


# =========================================================
# READ PRICE DATA
# =========================================================

def read_smard_prices(file_path):
    """Read the SMARD price file and return the German day-ahead prices."""

    # SMARD uses the German number format (102,60) and ";" between columns
    df = pd.read_csv(
        file_path,
        sep=";",
        decimal=",",
        thousands=".",
        na_values="-",
        encoding="utf-8-sig",
    )

    # The file has many countries, I only need Germany/Luxembourg
    column = [c for c in df.columns if c.startswith("Deutschland/Luxemburg")][0]
    time = pd.to_datetime(df["Datum von"], format="%d.%m.%Y %H:%M")

    # The times are German local time.
    # In October 02:00-03:00 comes twice, "infer" handles this.
    time = pd.DatetimeIndex(time)
    time = time.tz_localize("Europe/Berlin", ambiguous="infer")

    # Put the time next to each price
    price = pd.Series(df[column].to_numpy(dtype=float), index=time)

    # Stop if any price is missing
    if price.isna().any():
        raise ValueError("Missing prices in the input file.")

    return price


# =========================================================
# PYOMO MILP FOR ONE ROLLING-HORIZON STEP
# =========================================================

def solve_daily_model(price, soc_initial, discharge_ban):
    """
    Solve one 48 h window.

    price:         prices of the window, index = local time
    soc_initial:   SoC at the end of the previous day (MWh)
    discharge_ban: True for Scenario 2
    """
    p = price.to_numpy()
    hour = price.index.hour
    date = price.index.date
    n = len(p)      # number of 15-min steps, usually 192 (2 days)

    model = pyo.ConcreteModel(name="DA_BESS")
    model.T = pyo.RangeSet(0, n - 1)

    # =====================================================
    # VARIABLES
    # =====================================================

    model.ed_charged = pyo.Var(model.T, bounds=(0.0, PBESS))
    model.ed_discharged = pyo.Var(model.T, bounds=(0.0, PBESS))
    model.soc = pyo.Var(model.T, bounds=(SOC_MIN, SOC_MAX))

    # 1 = discharging, 0 = charging
    model.u = pyo.Var(model.T, domain=pyo.Binary)

    # =====================================================
    # CHARGE / DISCHARGE POWER LIMITS
    #
    # The binary is needed because of negative prices: without it
    # the battery would charge and discharge at the same time.
    # =====================================================

    def charge_mode_rule(m, t):
        return m.ed_charged[t] <= PBESS * (1 - m.u[t])

    model.charge_mode = pyo.Constraint(model.T, rule=charge_mode_rule)

    def discharge_mode_rule(m, t):
        return m.ed_discharged[t] <= PBESS * m.u[t]

    model.discharge_mode = pyo.Constraint(model.T, rule=discharge_mode_rule)

    # =====================================================
    # SOC DYNAMICS
    # =====================================================

    # SoC now = SoC before + charged energy - discharged energy
    def soc_rule(m, t):
        if t == 0:
            soc_before = soc_initial      # last SoC of the previous day
        else:
            soc_before = m.soc[t - 1]

        energy_in = m.ed_charged[t] * DT * ETA_CH
        energy_out = m.ed_discharged[t] * DT / ETA_DIS

        return m.soc[t] == soc_before + energy_in - energy_out

    model.soc_balance = pyo.Constraint(model.T, rule=soc_rule)

    # =====================================================
    # CYCLE LIMIT FOR EACH DAY
    # =====================================================

    if USE_CYCLE_LIMIT:
        model.cycle_limit = pyo.ConstraintList()

        # one full cycle = charge and discharge the usable capacity once
        max_throughput = MAX_CYCLES_PER_DAY * 2 * USABLE_CAPACITY    # 48 MWh

        for day in sorted(set(date)):
            throughput = 0
            for t in model.T:
                if date[t] == day:
                    throughput += model.ed_charged[t] * DT * ETA_CH
                    throughput += model.ed_discharged[t] * DT / ETA_DIS

            model.cycle_limit.add(throughput <= max_throughput)

    # =====================================================
    # SCENARIO 2: NO DISCHARGING BETWEEN 12:00 AND 16:00
    # =====================================================

    if discharge_ban:
        for t in range(n):
            if BAN_START <= hour[t] < BAN_END:
                model.ed_discharged[t].fix(0.0)

    # =====================================================
    # OBJECTIVE: DAY-AHEAD REVENUE
    # =====================================================

    model.objective = pyo.Objective(
        expr=sum(
            float(p[t]) * (model.ed_discharged[t] - model.ed_charged[t]) * DT
            for t in model.T
        ),
        sense=pyo.maximize,
    )

    # =====================================================
    # SOLVE WITH HIGHS
    # =====================================================

    solver = pyo.SolverFactory("appsi_highs")
    solver.options["mip_rel_gap"] = 1e-6
    result = solver.solve(model)
    pyo.assert_optimal_termination(result)

    return pd.DataFrame(
        {
            "price": p,
            "charge_MW": [pyo.value(model.ed_charged[t]) for t in model.T],
            "discharge_MW": [pyo.value(model.ed_discharged[t]) for t in model.T],
            "SOC_MWh": [pyo.value(model.soc[t]) for t in model.T],
        },
        index=price.index,
    )


# =========================================================
# ROLLING HORIZON OVER THE YEAR
# =========================================================

def run_scenario(price, discharge_ban, price_noise=0.0):
    """
    Optimize 48 h, keep 24 h, give the last SoC to the next day.

    price_noise = 0:    the battery knows the exact prices
    price_noise = 0.10: the battery plans with prices that have a 10 % error,
                        but the revenue is calculated with the real prices
    """

    # prices that the battery sees when it plans
    rng = np.random.default_rng(SEED)
    noise = rng.normal(0.0, price_noise, len(price))
    price_plan = price * (1 + noise)

    # split the year into days
    days = []
    for date, day_price in price_plan.groupby(price_plan.index.date):
        days.append(day_price)

    soc_initial = INITIAL_SOC
    results = []

    for d in range(len(days)):

        # today + tomorrow (the last day has no tomorrow)
        window = pd.concat(days[d:d + HORIZON_DAYS])

        # optimize the window
        result = solve_daily_model(window, soc_initial, discharge_ban)

        # keep only today
        steps_today = len(days[d])
        today = result.iloc[:steps_today]
        results.append(today)

        # last SoC of today is the first SoC of tomorrow
        soc_initial = float(today["SOC_MWh"].iloc[-1])
        soc_initial = min(max(soc_initial, SOC_MIN), SOC_MAX)

        if (d + 1) % 100 == 0:
            print(f"  day {d + 1} of {len(days)}")

    # put all days together
    year = pd.concat(results)

    # revenue with the real prices
    year["price"] = price.to_numpy()
    year["sales_EUR"] = year["price"] * year["discharge_MW"] * DT
    year["charging_cost_EUR"] = year["price"] * year["charge_MW"] * DT
    year["revenue_EUR"] = year["sales_EUR"] - year["charging_cost_EUR"]

    return year


# =========================================================
# CHECKS AND SUMMARY
# =========================================================

def check_result(result, discharge_ban):
    """Check that the schedule respects all battery limits."""
    tol = 1e-5      # small tolerance for solver rounding

    charge = result["charge_MW"]
    discharge = result["discharge_MW"]
    soc = result["SOC_MWh"]

    # SoC must stay between min and max
    assert soc.min() >= SOC_MIN - tol
    assert soc.max() <= SOC_MAX + tol

    # power must stay between 0 and the rated power
    assert charge.min() >= -tol and charge.max() <= PBESS + tol
    assert discharge.min() >= -tol and discharge.max() <= PBESS + tol

    # no charging and discharging at the same time
    assert (charge * discharge).max() < tol

    # calculate the SoC again from charge and discharge and compare
    energy_in = charge * DT * ETA_CH
    energy_out = discharge * DT / ETA_DIS
    soc_check = INITIAL_SOC + (energy_in - energy_out).cumsum()
    assert np.allclose(soc_check, soc, atol=1e-3)

    # cycle limit per day
    if USE_CYCLE_LIMIT:
        daily_throughput = (energy_in + energy_out).groupby(result.index.date).sum()
        daily_cycles = daily_throughput / (2 * USABLE_CAPACITY)
        assert daily_cycles.max() <= MAX_CYCLES_PER_DAY + tol

    # Scenario 2: no discharging between 12:00 and 16:00
    if discharge_ban:
        hour = result.index.hour
        in_ban = (hour >= BAN_START) & (hour < BAN_END)
        assert discharge[in_ban].max() < tol


def summarize(result):
    """Calculate the yearly results of one scenario."""
    revenue = result["revenue_EUR"].sum()
    sales = result["sales_EUR"].sum()
    charging_cost = result["charging_cost_EUR"].sum()

    energy_sold = result["discharge_MW"].sum() * DT
    energy_bought = result["charge_MW"].sum() * DT

    return {
        "Revenue (EUR)": revenue,
        "Revenue (EUR/MW)": revenue / PBESS,
        "Energy sold (MWh)": energy_sold,
        "Energy bought (MWh)": energy_bought,
        "Equivalent full cycles": (energy_bought * ETA_CH + energy_sold / ETA_DIS) / (2 * USABLE_CAPACITY),
        "Average selling price (EUR/MWh)": sales / energy_sold,
        "Average buying price (EUR/MWh)": charging_cost / energy_bought,
    }


def daily_results(result):
    """One row for each day: energy, SoC and revenue."""
    day = result.index.date

    daily = pd.DataFrame({
        "charged_MWh": result["charge_MW"].groupby(day).sum() * DT,
        "discharged_MWh": result["discharge_MW"].groupby(day).sum() * DT,
        "SOC_max_MWh": result["SOC_MWh"].groupby(day).max(),
        "SOC_end_MWh": result["SOC_MWh"].groupby(day).last(),
        "sales_EUR": result["sales_EUR"].groupby(day).sum(),
        "charging_cost_EUR": result["charging_cost_EUR"].groupby(day).sum(),
        "revenue_EUR": result["revenue_EUR"].groupby(day).sum(),
    })
    throughput = daily["charged_MWh"] * ETA_CH + daily["discharged_MWh"] / ETA_DIS
    daily["cycles"] = throughput / (2 * USABLE_CAPACITY)

    daily.index = pd.to_datetime(daily.index)

    # round and remove "-0.0"
    return daily.round(3) + 0.0


# =========================================================
# FIGURES
# =========================================================

BLUE = "#1f6fd0"      # Scenario 1
ORANGE = "#d9541e"    # Scenario 2
GREY = "#8fa3bf"      # charging
DARK = "#14213a"      # price

plt.rcParams.update({
    "font.size": 11,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.titlelocation": "left",
    "axes.titlesize": 11,
    "axes.titleweight": "bold",
    "axes.formatter.limits": (-7, 7),
})


def plot_period(s1, s2, first_day, n_days, file_name):
    start = pd.Timestamp(first_day)
    end = start + pd.Timedelta(days=n_days)
    a = s1[(s1.index >= start) & (s1.index < end)]
    b = s2[(s2.index >= start) & (s2.index < end)]

    fig, ax = plt.subplots(4, 1, figsize=(13, 9), sharex=True)

    ax[0].step(a.index, a["price"], where="post", color=DARK, lw=1.3)
    ax[0].axhline(0, color="grey", lw=0.8)
    ax[0].set_title("Day-ahead price (EUR/MWh)")

    # discharging is above zero, charging is below zero
    for axis, result, color, name in ((ax[1], a, BLUE, "Scenario 1"), (ax[2], b, ORANGE, "Scenario 2")):
        axis.fill_between(result.index, result["discharge_MW"], step="post", color=color, label="discharging")
        axis.fill_between(result.index, -result["charge_MW"], step="post", color=GREY, label="charging")
        axis.axhline(0, color="grey", lw=0.8)
        axis.set_ylim(-1.1 * PBESS, 1.1 * PBESS)
        axis.set_title(f"{name}: power (MW)")
        axis.legend(loc="lower left", bbox_to_anchor=(0.75, 0.98), ncol=2, frameon=False)

    ax[3].plot(a.index, a["SOC_MWh"], color=BLUE, lw=2.2, label="Scenario 1")
    ax[3].plot(b.index, b["SOC_MWh"], color=ORANGE, lw=1.6, ls="--", label="Scenario 2")
    ax[3].set_ylim(0, 1.05 * RATED_CAPACITY)
    ax[3].set_title("State of charge (MWh)")
    ax[3].legend(loc="lower left", bbox_to_anchor=(0.75, 0.98), ncol=2, frameon=False)

    # shade 12:00-16:00
    for axis in ax:
        for d in range(n_days):
            day = start + pd.Timedelta(days=d)
            axis.axvspan(day + pd.Timedelta(hours=BAN_START), day + pd.Timedelta(hours=BAN_END),
                         color=ORANGE, alpha=0.10, lw=0, zorder=0)

    ax[3].set_xlim(start, end)
    if n_days <= 4:
        ax[3].xaxis.set_major_locator(mdates.HourLocator(byhour=[0, 6, 12, 18]))
        ax[3].xaxis.set_major_formatter(mdates.DateFormatter("%d %b\n%H:%M"))
    else:
        ax[3].xaxis.set_major_locator(mdates.DayLocator())
        ax[3].xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))

    rev1, rev2 = a["revenue_EUR"].sum(), b["revenue_EUR"].sum()
    fig.suptitle(f"{n_days} days from {start:%d %b %Y}     Revenue: Scenario 1 = {rev1:,.0f} EUR, "
                 f"Scenario 2 = {rev2:,.0f} EUR     (shaded: 12:00-16:00)", x=0.01, ha="left")
    fig.tight_layout()
    fig.savefig(FIGURE_DIR / file_name, dpi=150)
    plt.close(fig)


def plot_revenue(daily1, daily2, monthly):
    # monthly revenue and loss
    fig, ax = plt.subplots(2, 1, figsize=(12, 7), sharex=True, height_ratios=[2, 1])
    x = range(len(monthly))
    ax[0].bar([i - 0.2 for i in x], monthly["Scenario 1"], width=0.38, color=BLUE, label="Scenario 1")
    ax[0].bar([i + 0.2 for i in x], monthly["Scenario 2"], width=0.38, color=ORANGE, label="Scenario 2")
    ax[0].set_title("Monthly revenue (EUR)")
    ax[0].legend(loc="upper left", ncol=2, frameon=False)
    ax[0].set_ylim(0, monthly["Scenario 1"].max() * 1.15)

    bars = ax[1].bar(x, monthly["Loss"], width=0.6, color=ORANGE)
    ax[1].bar_label(bars, fmt="{:,.0f}", padding=2)
    ax[1].axhline(0, color="grey", lw=0.8)
    ax[1].margins(y=0.2)
    ax[1].set_title("Loss because of the discharge ban (EUR)")
    ax[1].set_xticks(list(x), monthly.index)
    fig.tight_layout()
    fig.savefig(FIGURE_DIR / "monthly_revenue.png", dpi=150)
    plt.close(fig)

    # daily and cumulative revenue
    fig, ax = plt.subplots(2, 1, figsize=(12, 7), sharex=True)
    ax[0].bar(daily1.index, daily1["revenue_EUR"], width=1.0, color=BLUE)
    ax[0].axhline(0, color="grey", lw=0.8)
    ax[0].set_title("Daily revenue, Scenario 1 (EUR)")

    ax[1].plot(daily1.index, daily1["revenue_EUR"].cumsum(), color=BLUE, lw=2.2, label="Scenario 1")
    ax[1].plot(daily2.index, daily2["revenue_EUR"].cumsum(), color=ORANGE, lw=1.6, ls="--", label="Scenario 2")
    ax[1].set_title("Cumulative revenue (EUR)")
    ax[1].legend(loc="upper left", frameon=False)
    ax[1].xaxis.set_major_locator(mdates.MonthLocator())
    ax[1].xaxis.set_major_formatter(mdates.DateFormatter("%b\n%Y"))
    ax[1].set_xlim(daily1.index[0], daily1.index[-1])
    fig.tight_layout()
    fig.savefig(FIGURE_DIR / "daily_revenue.png", dpi=150)
    plt.close(fig)


def make_figures(s1, s2, daily1, daily2, monthly):
    """Draw all figures and save them in the figures folder."""
    FIGURE_DIR.mkdir(exist_ok=True)

    plot_revenue(daily1, daily2, monthly)

    for first_day, n_days, file_name in PERIODS:
        plot_period(s1, s2, first_day, n_days, file_name)

    print("Figures saved in", FIGURE_DIR.name)


# =========================================================
# MAIN
# =========================================================

def main():

    # only draw the figures again, without solving the model
    if not RUN_OPTIMIZATION:
        data = pd.read_excel(OUTPUT_FILE, sheet_name=None, index_col=0)
        make_figures(data["SCENARIO_1"], data["SCENARIO_2"],
                     data["DAILY_SCENARIO_1"], data["DAILY_SCENARIO_2"],
                     data["MONTHLY_REVENUE"])
        return

    # read prices
    price = read_smard_prices(PRICE_FILE)
    print("Number of prices:", len(price))
    print("Cycle limit on:", USE_CYCLE_LIMIT)

    # run both scenarios
    print("Scenario 1: no restriction")
    s1 = run_scenario(price, discharge_ban=False)
    check_result(s1, discharge_ban=False)

    print("Scenario 2: no discharging 12:00-16:00")
    s2 = run_scenario(price, discharge_ban=True)
    check_result(s2, discharge_ban=True)

    # compare the scenarios
    summary = pd.DataFrame({
        "Scenario 1": summarize(s1),
        "Scenario 2": summarize(s2),
    })
    summary["Change (%)"] = 100 * (summary["Scenario 2"] / summary["Scenario 1"] - 1)

    print()
    print("Results with known prices")
    print(summary.round(2).to_string())

    # extra test: same scenarios, but the battery plans with noisy prices
    if RUN_NOISE_TEST:
        print()
        print("Noise test: Scenario 1")
        n1 = run_scenario(price, discharge_ban=False, price_noise=PRICE_NOISE)
        check_result(n1, discharge_ban=False)

        print("Noise test: Scenario 2")
        n2 = run_scenario(price, discharge_ban=True, price_noise=PRICE_NOISE)
        check_result(n2, discharge_ban=True)

        noise_summary = pd.DataFrame({
            "Scenario 1": summarize(n1),
            "Scenario 2": summarize(n2),
        })
        noise_summary["Change (%)"] = 100 * (noise_summary["Scenario 2"] / noise_summary["Scenario 1"] - 1)

        print()
        print(f"Results with {PRICE_NOISE:.0%} price noise")
        print(noise_summary.round(2).to_string())

    # monthly revenue
    monthly = pd.DataFrame({
        "Scenario 1": s1["revenue_EUR"].groupby(s1.index.strftime("%Y-%m")).sum(),
        "Scenario 2": s2["revenue_EUR"].groupby(s2.index.strftime("%Y-%m")).sum(),
    })
    monthly["Loss"] = monthly["Scenario 1"] - monthly["Scenario 2"]

    # daily results
    daily1 = daily_results(s1)
    daily2 = daily_results(s2)

    # Excel cannot store time zones, so remove them before saving
    s1 = s1.tz_localize(None)
    s2 = s2.tz_localize(None)

    # save results
    with pd.ExcelWriter(OUTPUT_FILE, engine="openpyxl") as writer:
        summary.to_excel(writer, sheet_name="SUMMARY")
        monthly.to_excel(writer, sheet_name="MONTHLY_REVENUE")
        if RUN_NOISE_TEST:
            noise_summary.to_excel(writer, sheet_name="NOISE_TEST")
        daily1.to_excel(writer, sheet_name="DAILY_SCENARIO_1", index_label="date")
        daily2.to_excel(writer, sheet_name="DAILY_SCENARIO_2", index_label="date")
        s1.to_excel(writer, sheet_name="SCENARIO_1", index_label="time_local")
        s2.to_excel(writer, sheet_name="SCENARIO_2", index_label="time_local")

    print()
    print("Results saved in", OUTPUT_FILE.name)

    make_figures(s1, s2, daily1, daily2, monthly)


if __name__ == "__main__":
    main()

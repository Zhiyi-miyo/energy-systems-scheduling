"""Solve Homework 4, Problem 2(d), with the core Gurobi Python API."""

import argparse
from pathlib import Path

import gurobipy as gp
from gurobipy import GRB


def solve_dispatch(*, use_battery=True, show_log=True, time_limit=None, lp_path=None):
    # 1. Store input data by the same keys we will use for the decision variables.
    hours = (1, 2, 3, 4)
    duration_h = 1.0
    demand = dict(zip(hours, (70, 90, 120, 130)))
    solar_available = dict(zip(hours, (60, 50, 10, 0)))
    wind_available = dict(zip(hours, (30, 20, 20, 30)))
    max_output = {"G1": 80, "G2": 50}
    marginal_cost = {"G1": 20, "G2": 60}
    max_power = 20 if use_battery else 0
    max_energy = 40 if use_battery else 0
    eta_charge = eta_discharge = 0.90

    with gp.Model("four_hour_economic_dispatch") as model:
        # 2. Solver parameters affect the solve. Input data describe the system.
        model.Params.OutputFlag = int(show_log)
        if time_limit is not None:
            model.Params.TimeLimit = time_limit  # seconds

        # 3. addVars returns a tupledict of variable objects. For example,
        # generation[2, "G1"] is the object whose Gurobi name is p[2,G1].
        output_bounds = {
            (t, g): max_output[g] for t in hours for g in max_output
        }
        generation = model.addVars(
            hours, list(max_output), lb=0, ub=output_bounds, name="p"
        )
        solar = model.addVars(hours, lb=0, ub=solar_available, name="solar")
        wind = model.addVars(hours, lb=0, ub=wind_available, name="wind")
        charge = model.addVars(hours, lb=0, ub=max_power, name="charge")
        discharge = model.addVars(hours, lb=0, ub=max_power, name="discharge")
        # Include t=0 so the first energy balance uses the same equation as later hours.
        stored = model.addVars((0, *hours), lb=0, ub=max_energy, name="energy")

        # 4. Build a named family of constraints with addConstrs. Keep the
        # balance objects so we can read their shadow prices after optimization.
        balance = model.addConstrs(
            (
                generation.sum(t, "*") + solar[t] + wind[t] + discharge[t] - charge[t]
                == demand[t]
                for t in hours
            ),
            name="balance",
        )
        model.addConstrs(
            (
                stored[t]
                == stored[t - 1]
                + duration_h * (eta_charge * charge[t] - discharge[t] / eta_discharge)
                for t in hours
            ),
            name="battery_energy",
        )
        model.addConstr(stored[0] == 0, name="initial_energy")
        model.addConstr(stored[hours[-1]] == 0, name="final_energy")

        # 5. Cost per MWh times MW times hours gives dollars over the horizon.
        total_cost = gp.quicksum(
            marginal_cost[g] * generation[t, g] * duration_h
            for t in hours
            for g in max_output
        )
        model.setObjective(total_cost, GRB.MINIMIZE)
        if lp_path is not None:
            model.write(str(lp_path))  # inspect indexed names and equations as text

        # 6. Optimize and check Status before reading solution attributes.
        model.optimize()
        if model.Status != GRB.OPTIMAL:
            raise RuntimeError(f"Gurobi did not certify an optimum (status {model.Status}).")

        # 7. X is a variable's optimal value. Pi is a balance constraint's dual.
        # Copy numeric values before closing the Gurobi model.
        schedule = []
        for t in hours:
            schedule.append(
                {
                    "hour": t,
                    "demand_mw": demand[t],
                    "g1_mw": generation[t, "G1"].X,
                    "g2_mw": generation[t, "G2"].X,
                    "solar_mw": solar[t].X,
                    "wind_mw": wind[t].X,
                    "charge_mw": charge[t].X,
                    "discharge_mw": discharge[t].X,
                    "end_energy_mwh": stored[t].X,
                    "solar_curtailed_mw": solar_available[t] - solar[t].X,
                    "wind_curtailed_mw": wind_available[t] - wind[t].X,
                    "price_usd_per_mwh": balance[t].Pi / duration_h,
                }
            )
        return model.ObjVal, schedule


def print_schedule(schedule):
    headings = (
        "Hour", "Load", "G1", "G2", "Solar", "Wind", "Charge", "Discharge",
        "SOC", "Solar cut", "Wind cut", "Price",
    )
    print("Power in MW, end-of-hour SOC in MWh, price in $/MWh")
    print(f"{headings[0]:>4} " + " ".join(f"{heading:>9}" for heading in headings[1:]))
    for row in schedule:
        values = list(row.values())
        print(f"{values[0]:4d} " + " ".join(f"{value:9.2f}" for value in values[1:]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quiet", action="store_true", help="Hide the solver log.")
    parser.add_argument("--time-limit", type=float, help="Time limit per solve in seconds.")
    parser.add_argument("--write-lp", type=Path, help="Write the battery model to a .lp file.")
    args = parser.parse_args()

    battery_cost, battery_schedule = solve_dispatch(
        show_log=not args.quiet, time_limit=args.time_limit, lp_path=args.write_lp
    )
    baseline_cost, baseline_schedule = solve_dispatch(
        use_battery=False, show_log=False, time_limit=args.time_limit
    )
    print("\nWithout battery")
    print_schedule(baseline_schedule)
    print(f"Total cost ${baseline_cost:,.2f}")
    print("\nWith battery")
    print_schedule(battery_schedule)
    print(f"Total cost ${battery_cost:,.2f}")
    print(f"Savings ${baseline_cost - battery_cost:,.2f}")


if __name__ == "__main__":
    main()

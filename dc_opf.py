"""Read a power-system workbook and solve a multi-period DC-OPF with Gurobi."""

import argparse
from math import isfinite
from pathlib import Path

import gurobipy as gp
import gurobipy_pandas as gppd
import pandas as pd
from gurobipy import GRB


DEFAULT_WORKBOOK = Path(__file__).resolve().parent / "data" / "seven_bus.xlsx"


def read_case(path):
    """Read and check the Excel tables before creating model variables."""
    sheets = pd.read_excel(path, sheet_name=None, engine="openpyxl", keep_default_na=False)

    def read_table(sheet, keys, numeric=(), *, links=None):
        # Each unique key becomes a pandas index used for joins and variable names.
        if sheet not in sheets:
            raise ValueError(f"Missing Excel sheet {sheet!r}.")
        links = links or {}
        columns = list(dict.fromkeys([*keys, *numeric, *links]))
        missing = set(columns).difference(sheets[sheet].columns)
        if missing:
            raise ValueError(f"{sheet} is missing columns {sorted(missing)}.")
        table = sheets[sheet].loc[:, columns].copy()
        if table[keys].eq("").any().any() or table.duplicated(keys).any():
            raise ValueError(f"{sheet} must have nonblank, unique keys {keys}.")
        for column in numeric:
            table[column] = pd.to_numeric(table[column], errors="coerce")
            if not table[column].map(isfinite).all():
                raise ValueError(f"{sheet}.{column} must contain finite numbers.")
        for column, valid_ids in links.items():
            unknown = table.loc[~table[column].isin(valid_ids), column].unique()
            if len(unknown):
                raise ValueError(f"{sheet}.{column} contains unknown IDs {list(unknown)}.")
        return table.set_index(keys)

    settings = read_table("Settings", ["reference_bus"], ["base_mva"])
    periods = read_table("Periods", ["time"], ["duration_h"])
    buses = read_table("Buses", ["bus_id"])
    if len(settings) != 1 or settings.iloc[0].base_mva <= 0:
        raise ValueError("Settings must contain one reference bus and a positive base_mva.")
    if periods.empty or (periods.duration_h <= 0).any():
        raise ValueError("Periods must contain at least one row with positive duration_h.")
    reference_bus = settings.index[0]
    if reference_bus not in buses.index:
        raise ValueError("Settings.reference_bus must appear in Buses.")

    branches = read_table(
        "Branches", ["branch_id"], ["x_pu", "limit_mw"],
        links={"from_bus": buses.index, "to_bus": buses.index},
    )
    if ((branches.x_pu <= 0) | (branches.limit_mw < 0)).any():
        raise ValueError("Branches require x_pu > 0 and limit_mw >= 0.")
    if (branches.from_bus == branches.to_bus).any():
        raise ValueError("Every branch must connect two different buses.")
    neighbors = {bus: set() for bus in buses.index}
    for branch in branches.itertuples():
        neighbors[branch.from_bus].add(branch.to_bus)
        neighbors[branch.to_bus].add(branch.from_bus)
    visited, frontier = set(), {reference_bus}
    while frontier:
        bus = frontier.pop()
        visited.add(bus)
        frontier.update(neighbors[bus] - visited)
    if len(visited) != len(buses):
        raise ValueError("All buses must connect to the reference bus through branches.")

    bus_link = {"bus_id": buses.index}
    generators = read_table(
        "Generators", ["generator_id"],
        ["min_mw", "max_mw", "cost_usd_per_mwh", "ramp_up_mw_per_h",
         "ramp_down_mw_per_h", "initial_mw"],
        links=bus_link,
    )
    if ((generators.min_mw < 0) | (generators.initial_mw < 0)
        | (generators.max_mw < generators.min_mw)
        | (generators.ramp_up_mw_per_h < 0) | (generators.ramp_down_mw_per_h < 0)).any():
        raise ValueError("Check Generators output bounds, initial output, and ramp rates.")

    batteries = read_table(
        "Batteries", ["battery_id"],
        ["max_charge_mw", "max_discharge_mw", "min_mwh", "max_mwh",
         "eta_charge", "eta_discharge", "initial_mwh", "final_mwh",
         "discharge_cost_usd_per_mwh"],
        links=bus_link,
    )
    if (batteries[["max_charge_mw", "max_discharge_mw", "min_mwh"]] < 0).any().any():
        raise ValueError("Batteries require nonnegative power limits and min_mwh.")
    for column in ("initial_mwh", "final_mwh"):
        if not batteries[column].between(batteries.min_mwh, batteries.max_mwh).all():
            raise ValueError(f"Batteries.{column} must be between min_mwh and max_mwh.")
    efficiencies = batteries[["eta_charge", "eta_discharge"]]
    if ((efficiencies <= 0) | (efficiencies > 1)).any().any():
        raise ValueError("Battery efficiencies must be in (0, 1].")

    # Profiles contain one row for every period for each listed asset or load bus.
    def read_profile(sheet, asset_key, assets, value_column):
        profile = read_table(
            sheet, ["time", asset_key], [value_column],
            links={"time": periods.index, asset_key: assets},
        )
        expected = pd.MultiIndex.from_product(
            [periods.index, assets], names=["time", asset_key]
        )
        if len(expected.difference(profile.index)):
            raise ValueError(f"{sheet} needs one row per period for every {asset_key}.")
        if (profile[value_column] < 0).any():
            raise ValueError(f"{sheet}.{value_column} must be nonnegative.")
        return profile

    # Buses absent from Load have zero demand throughout the horizon.
    if "Load" not in sheets or "bus_id" not in sheets["Load"]:
        raise ValueError("Load must contain a bus_id column.")
    loaded_buses = pd.Index(sheets["Load"].bus_id.unique())
    if not loaded_buses.isin(buses.index).all():
        raise ValueError("Load.bus_id contains IDs that do not appear in Buses.")
    load = read_profile("Load", "bus_id", loaded_buses, "demand_mw")

    renewables = []
    for technology in ("Wind", "Solar"):
        plants = read_table(technology, ["plant_id"], ["cost_usd_per_mwh"], links=bus_link)
        profile = read_profile(f"{technology}Availability", "plant_id", plants.index, "available_mw")
        # The technology level keeps IDs distinct even if both sheets use the same ID.
        renewables.append(profile.join(plants).assign(technology=technology.lower()))
    renewable = pd.concat(renewables).set_index("technology", append=True)
    renewable = renewable.reorder_levels(["time", "technology", "plant_id"])

    return settings.iloc[0].base_mva, reference_bus, periods, {
        "buses": buses, "branches": branches, "generators": generators,
        "batteries": batteries, "renewables": renewable, "load": load,
    }


def expand_over_time(table, periods):
    """Repeat static data for each period and attach its duration."""
    keys = pd.MultiIndex.from_product([periods.index, table.index])
    return pd.DataFrame(index=keys).join(table).join(periods)


def solve_opf(workbook=DEFAULT_WORKBOOK, *, show_log=True, lp_path=None):
    base_mva, reference_bus, periods, case = read_case(workbook)

    with gp.Model("multi_period_dc_opf") as model:
        model.Params.OutputFlag = int(show_log)

        # 1. Align one variable with each indexed input row. For example,
        # generators.loc[(2, "G1"), "dispatch_mw"] is a Gurobi Var.
        generators = expand_over_time(case["generators"], periods)
        generators = generators.gppd.add_vars(
            model, name="dispatch_mw", lb="min_mw", ub="max_mw"
        )
        renewables = case["renewables"].join(periods)
        renewables = renewables.gppd.add_vars(model, name="renewable_mw", ub="available_mw")
        batteries = expand_over_time(case["batteries"], periods)
        batteries = (
            batteries.gppd.add_vars(model, name="charge_mw", ub="max_charge_mw")
            .gppd.add_vars(model, name="discharge_mw", ub="max_discharge_mw")
            .gppd.add_vars(model, name="stored_mwh", lb="min_mwh", ub="max_mwh")
        )
        buses = expand_over_time(case["buses"], periods).join(case["load"])
        buses["demand_mw"] = buses.demand_mw.fillna(0)
        buses = buses.gppd.add_vars(model, name="angle_rad", lb=-GRB.INFINITY)
        branches = expand_over_time(case["branches"], periods)
        branches = branches.gppd.add_vars(model, name="flow_mw", lb=-GRB.INFINITY)

        # 2. Look up both endpoint angles for every (time, branch_id) row.
        # Reattach the branch index so gppd pairs terms by branch and period.
        def branch_angles(endpoint):
            bus_keys = pd.MultiIndex.from_arrays(
                [branches.index.get_level_values("time"), branches[endpoint]],
                names=buses.index.names,
            )
            return pd.Series(buses.angle_rad.reindex(bus_keys).to_numpy(), index=branches.index)

        angle_difference = branch_angles("from_bus") - branch_angles("to_bus")
        dc_flow = (base_mva / branches.x_pu) * angle_difference
        gppd.add_constrs(model, branches.flow_mw, GRB.EQUAL, dc_flow, name="dc_flow")
        gppd.add_constrs(
            model, branches.flow_mw, GRB.LESS_EQUAL, branches.limit_mw, name="flow_upper"
        )
        gppd.add_constrs(
            model, branches.flow_mw, GRB.GREATER_EQUAL, -branches.limit_mw, name="flow_lower"
        )
        reference_angles = buses.angle_rad.xs(reference_bus, level="bus_id")
        gppd.add_constrs(model, reference_angles, GRB.EQUAL, 0, name="reference_angle")

        # 3. Group power by (time, bus_id). A branch's flow is subtracted
        # at its from-bus and added at its to-bus. Missing groups contribute zero.
        def at_bus(table, variable, bus_column="bus_id"):
            grouped = table.groupby(["time", bus_column])[variable].sum()
            return grouped.reindex(buses.index, fill_value=0)

        supply = (
            at_bus(generators, "dispatch_mw")
            + at_bus(renewables, "renewable_mw")
            + at_bus(batteries, "discharge_mw")
            - at_bus(batteries, "charge_mw")
            + at_bus(branches, "flow_mw", "to_bus")
            - at_bus(branches, "flow_mw", "from_bus")
        )
        # Use a Gurobi expression even at a bus with no connected assets or lines.
        supply = supply.map(lambda value: gp.LinExpr(value))
        balances = gppd.add_constrs(
            model, supply, GRB.EQUAL, buses.demand_mw, name="bus_balance"
        )

        # 4. Shift along the workbook's period order within each asset group.
        # For the first row of each group, substitute the initial input value.
        previous_output = generators.dispatch_mw.groupby(level="generator_id").shift()
        previous_output = previous_output.fillna(generators.initial_mw)
        change = generators.dispatch_mw - previous_output
        gppd.add_constrs(
            model, change, GRB.LESS_EQUAL,
            generators.ramp_up_mw_per_h * generators.duration_h, name="ramp_up",
        )
        gppd.add_constrs(
            model, change, GRB.GREATER_EQUAL,
            -generators.ramp_down_mw_per_h * generators.duration_h, name="ramp_down",
        )
        previous_energy = batteries.stored_mwh.groupby(level="battery_id").shift()
        previous_energy = previous_energy.fillna(batteries.initial_mwh)
        energy_change = batteries.duration_h * (
            batteries.eta_charge * batteries.charge_mw
            - batteries.discharge_mw / batteries.eta_discharge
        )
        gppd.add_constrs(
            model, batteries.stored_mwh, GRB.EQUAL, previous_energy + energy_change,
            name="storage_balance",
        )
        last_period = batteries.loc[batteries.index.get_level_values("time") == periods.index[-1]]
        gppd.add_constrs(
            model, last_period.stored_mwh, GRB.EQUAL, last_period.final_mwh,
            name="terminal_energy",
        )

        # 5. Sum each indexed schedule times its input cost and period duration.
        total_cost = (
            gp.quicksum(generators.dispatch_mw * generators.cost_usd_per_mwh * generators.duration_h)
            + gp.quicksum(renewables.renewable_mw * renewables.cost_usd_per_mwh * renewables.duration_h)
            + gp.quicksum(
                batteries.discharge_mw * batteries.discharge_cost_usd_per_mwh * batteries.duration_h
            )
        )
        model.setObjective(total_cost, GRB.MINIMIZE)
        if lp_path is not None:
            model.write(str(lp_path))
        model.optimize()
        if model.Status != GRB.OPTIMAL:
            raise RuntimeError(f"Gurobi did not certify an optimum (status {model.Status}).")

        # 6. Retrieve numeric Series with the original indexes. The balance's
        # RHS is in MW, so divide Pi by hours to report a price in $/MWh.
        branch_results = branches[["from_bus", "to_bus", "limit_mw"]].copy()
        branch_results["flow_mw"] = branches.flow_mw.gppd.X
        branch_results["binding"] = (
            branch_results.limit_mw - branch_results.flow_mw.abs()
        ).abs() <= model.Params.FeasibilityTol
        battery_results = batteries[["bus_id"]].assign(
            charge_mw=batteries.charge_mw.gppd.X,
            discharge_mw=batteries.discharge_mw.gppd.X,
            stored_mwh=batteries.stored_mwh.gppd.X,
        )
        battery_results["simultaneous"] = (
            (battery_results.charge_mw > model.Params.FeasibilityTol)
            & (battery_results.discharge_mw > model.Params.FeasibilityTol)
        )
        renewable_results = renewables[["bus_id", "available_mw"]].assign(
            dispatch_mw=renewables.renewable_mw.gppd.X
        )
        renewable_results["curtailed_mw"] = (
            renewable_results.available_mw - renewable_results.dispatch_mw
        )
        return model.ObjVal, {
            "Generator dispatch": generators[["bus_id"]].assign(
                dispatch_mw=generators.dispatch_mw.gppd.X
            ),
            "Renewable dispatch and curtailment": renewable_results,
            "Battery schedule": battery_results,
            "Branch flows": branch_results,
            "Bus angles and prices": buses[["demand_mw"]].assign(
                angle_rad=buses.angle_rad.gppd.X,
                lmp_usd_per_mwh=balances.gppd.Pi / buses.duration_h,
            ),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", nargs="?", type=Path, default=DEFAULT_WORKBOOK)
    parser.add_argument("--quiet", action="store_true", help="Hide the solver log.")
    parser.add_argument("--write-lp", type=Path, help="Write the model to a .lp file.")
    args = parser.parse_args()

    objective, results = solve_opf(
        args.workbook, show_log=not args.quiet, lp_path=args.write_lp
    )
    print(f"\nMinimum total operating cost ${objective:,.2f}")
    for title, table in results.items():
        print(f"\n{title}\n{table.round(4).to_string()}")


if __name__ == "__main__":
    main()

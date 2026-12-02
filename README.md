# Energy Systems: Scheduling

These examples show how to turn a power system problem into a Gurobi model and read the results. Start with the four-hour dispatch problem, then use the Excel template to add a transmission network.

## Run the examples

Use Python 3.11 or later. Both examples fit within the size-limited license included with the Gurobi Python package. [Gurobi installation and licensing](https://support.gurobi.com/hc/en-us/articles/4409582394769-Google-Colab-Installation-and-Licensing)

From the folder containing this README, run the following commands. On Windows, use `py -m venv .venv` to create the environment and `.venv\Scripts\Activate.ps1` to activate it in PowerShell.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python economic_dispatch.py
python dc_opf.py
```

Both scripts print a schedule. Add `--quiet` to hide the optimization log or `--write-lp model.lp` to save a text file with the variables, objective, and constraints. The economic-dispatch script also accepts `--time-limit` in seconds.

## A. Four-hour economic dispatch

[`economic_dispatch.py`](economic_dispatch.py) solves Homework 4, Problem 2(d). G1, G2, solar, wind, and a battery share one bus. The model chooses how much power each resource supplies in each hour.

| Input (MW) | Hour 1 | Hour 2 | Hour 3 | Hour 4 |
|---|---:|---:|---:|---:|
| Demand | 70 | 90 | 120 | 130 |
| Available solar | 60 | 50 | 10 | 0 |
| Available wind | 30 | 20 | 20 | 30 |

G1 can produce up to 80 MW at 20 USD/MWh. G2 can produce up to 50 MW at 60 USD/MWh. Solar and wind have zero marginal cost. The battery can charge or discharge at up to 20 MW and store up to 40 MWh. Its charge and discharge efficiencies are both 90%.

### Mathematical formulation

Let $t=1,2,3,4$ and let $\Delta t=1$ hour. The decision variables are continuous.

| Symbol | What the model chooses |
|---|---|
| $p_{t,1},p_{t,2}$ | Power from G1 and G2 (MW) |
| $q_t^{\mathrm{sol}},q_t^{\mathrm{wind}}$ | Solar and wind power used (MW) |
| $u_t,v_t$ | Battery charging power drawn from the grid and discharging power delivered to the grid (MW) |
| $e_t$ | Energy stored at the end of hour $t$ (MWh) |

**Minimize total generation cost.** Multiplying MW by the length of the hour gives MWh. Multiplying MWh by the cost per MWh gives dollars.

```math
\min \sum_{t=1}^{4}\Delta t\,(20p_{t,1}+60p_{t,2}).
```

**Meet demand every hour.** Battery discharge adds to supply. Charging uses electricity.

```math
p_{t,1}+p_{t,2}+q_t^{\mathrm{sol}}+q_t^{\mathrm{wind}}+v_t=D_t+u_t.
```

**Stay within the power and energy limits.** Here $D_t$ is demand, and $S_t$ and $W_t$ are the available solar and wind power in the input table. Curtailment is available power minus power used.

```math
\begin{aligned}
0\le p_{t,1}\le80, \qquad &0\le p_{t,2}\le50,\\
0\le q_t^{\mathrm{sol}}\le S_t, \qquad &0\le q_t^{\mathrm{wind}}\le W_t,\\
0\le u_t\le20, \qquad &0\le v_t\le20,\\
0\le e_t\le40. &
\end{aligned}
```

**Track battery energy.** Each MWh drawn for charging adds 0.9 MWh to storage. Delivering 1 MWh to the grid uses $1/0.9$ MWh from storage. The battery starts and ends empty.

```math
e_t=e_{t-1}+\Delta t\left(0.9u_t-\frac{v_t}{0.9}\right),
\qquad e_0=e_4=0.
```

The script also solves a comparison case with the battery's power and energy limits set to zero.

### How the Python code works

1. **Create and name variables.** `model.addVars(...)` creates a group of variables. In Python, `generation[2, "G1"]` gives you the Gurobi variable for G1 in hour 2. Its name in the exported model is `p[2,G1]`. The model uses the same keys to look up the generator's upper bound.
2. **Add constraints.** `model.addConstrs(...)` creates one balance equation per hour and one battery energy equation per hour. `model.addConstr(...)` adds each endpoint condition. The code saves the balance constraints so it can read their prices later.
3. **Set the objective and solver options.** `gp.quicksum(...)` adds the cost terms, and `model.setObjective(..., GRB.MINIMIZE)` tells Gurobi to minimize them. `model.Params.OutputFlag` controls the log. `model.Params.TimeLimit` sets an optional time limit.
4. **Solve and read the results.** Call `model.optimize()` and check for `GRB.OPTIMAL` before reading the solution. `model.ObjVal` gives total cost. `generation[2, "G1"].X` gives G1's output in hour 2. `balance[2].Pi / duration_h` gives the marginal cost of serving more load in that hour, in USD/MWh.

| Case | Total cost (USD) |
|---|---:|
| Without battery | 5,400.00 |
| With battery | 3,940.74 |
| Savings | 1,459.26 |

The battery charges from surplus renewables in hour 1 and from G1 in hour 2. It delivers 10 MWh in hour 3 and 20 MWh in hour 4, replacing G2 generation. With 81% round-trip efficiency, energy stored from G1 costs about 24.69 USD per MWh delivered. That is cheaper than using G2 at 60 USD/MWh. Generating directly from G1 costs 20 USD/MWh when capacity is available.

## B. Multi-period DC optimal power flow

[`dc_opf.py`](dc_opf.py) solves DC optimal power flow (DC-OPF) for a 7-bus system with four conventional generators, three wind farms, two solar farms, three batteries, and six loads. It schedules generation and storage while accounting for what each line can carry.

```text
    1───2               5────6
     \ /                │    │
      3───── 35 MW ─────4────7
```

Bus 1 is the angle reference. The 3–4 tie line has a 35 MW limit in either direction. Each other line has a 100 MW limit.

| Bus | Generators | Wind and solar | Batteries | Load |
|---:|---|---|---|---|
| 1 | G1 | S2 | | |
| 2 | | W1 | | L1 |
| 3 | G3 | W2 | B2 | L2 |
| 4 | | W3 | | L3 |
| 5 | | S1 | B3 | L4 |
| 6 | G2 | | | L5 |
| 7 | G4 | | B1 | L6 |

### Excel inputs

Copy [the 7-bus workbook](data/seven_bus.xlsx) and edit the copy. Then run `python dc_opf.py path/to/your_case.xlsx`. Keep the sheet and column names. The order of rows in `Periods` sets the order of the schedule. If a listed load bus or renewable plant has zero demand or availability in a period, enter zero in that row.

| Sheet | What to enter |
|---|---|
| `Settings`, `Periods` | System base in MVA, reference bus, and the duration of each period |
| `Buses`, `Branches` | Bus IDs and, for each line, its endpoints, reactance in per unit, and flow limit in MW |
| `Generators` | Bus, minimum and maximum output, cost per MWh, ramp limits, and initial output for each generator |
| `Wind`, `Solar` | Bus and cost per MWh for each plant |
| `Batteries` | Bus, charging and discharging limits, energy limits, efficiencies, initial and final stored energy, and cost per MWh discharged |
| `Load` | Demand in MW for each period at each load bus. Buses absent from this sheet have zero demand. |
| `WindAvailability`, `SolarAvailability` | Available power in MW for each period and plant |

### Mathematical formulation

Use $t=1,\ldots,T$ for periods, $n$ for buses, $\ell$ for lines, $g$ for conventional generators, $r$ for wind and solar plants, and $b$ for batteries. The workbook supplies the duration $\Delta t_t$ in hours for each period.

| Symbol | What the model chooses |
|---|---|
| $p_{t,g},q_{t,r}$ | Conventional and renewable output (MW) |
| $u_{t,b},v_{t,b}$ | Battery charging and discharging power measured at the grid (MW) |
| $e_{t,b}$ | Stored energy at the end of the period (MWh) |
| $f_{t,\ell}$ | Signed power flow on a line (MW) |
| $\theta_{t,n}$ | Bus voltage angle (radians) |

All decision variables are continuous. A positive flow goes from the line's `from_bus` to its `to_bus`. A negative flow goes the other way.

**Minimize operating cost.** The coefficients $c_g$, $c_r$, and $c_b^{\mathrm{dis}}$ are the costs per MWh of conventional generation, renewable generation, and battery discharge. Wind and solar costs are zero in the supplied case. Charging uses energy through the power balance, so the objective already accounts for the cost of generating that energy.

```math
\min \sum_{t=1}^{T}\Delta t_t
\left[
\sum_g c_g p_{t,g}
+\sum_r c_r q_{t,r}
+\sum_b c_b^{\mathrm{dis}}v_{t,b}
\right].
```

**Compute and limit every line flow.** Let $i_\ell$ and $j_\ell$ be the from-bus and to-bus. The lossless DC approximation uses the difference in their angles, the system base $S_{\mathrm{base}}$, and the line reactance $x_\ell$. The limit $F_\ell$ applies in both directions. The equations apply to each line in each period. Set one bus angle to zero each period to fix the reference. [MATPOWER standard DC-OPF formulation](https://matpower.app/manual/matpower/StandardDCOPF.html)

```math
\begin{aligned}
f_{t,\ell}
&=\frac{S_{\mathrm{base}}}{x_\ell}
  (\theta_{t,i_\ell}-\theta_{t,j_\ell}),\\
-F_\ell &\le f_{t,\ell}\le F_\ell,\\
\theta_{t,\mathrm{ref}}&=0.
\end{aligned}
```

In the supplied case, $S_{\mathrm{base}}=100$ MVA and all eight lines have $x_\ell=0.10$ p.u. Each equation therefore uses a coefficient of 1,000 times its own angle difference. The workbook lists the oriented lines as 1–2, 1–3, 2–3, 3–4, 4–5, 4–7, 5–6, and 6–7.

**Meet demand at each bus.** The sets $G_n$, $R_n$, and $B_n$ contain the conventional generators, renewable plants, and batteries at bus $n$. Local generation, net battery discharge, and net imports must meet the local demand $D_{t,n}$. Each line contributes the same signed flow to both endpoint balances, with opposite signs.

```math
\begin{aligned}
&\sum_{g\in G_n}p_{t,g}+\sum_{r\in R_n}q_{t,r}
+\sum_{b\in B_n}(v_{t,b}-u_{t,b})\\
&\quad+\sum_{\ell:\,j_\ell=n}f_{t,\ell}
-\sum_{\ell:\,i_\ell=n}f_{t,\ell}=D_{t,n}
\qquad \text{for every bus and period}.
\end{aligned}
```

**Limit output and ramping.** The workbook gives each generator's output limits $P_g^{\min}$ and $P_g^{\max}$, ramp rates $R_g^{\mathrm{up}}$ and $R_g^{\mathrm{down}}$ in MW/h, and initial output $P_g^0$. Renewable output can range from zero to the available power $A_{t,r}$.

```math
\begin{aligned}
P_g^{\min}\le p_{t,g}&\le P_g^{\max},\\
-R_g^{\mathrm{down}}\Delta t_t
\le p_{t,g}-p_{t-1,g}&\le R_g^{\mathrm{up}}\Delta t_t,\qquad
p_{0,g}=P_g^0,\\
0\le q_{t,r}&\le A_{t,r}.
\end{aligned}
```

**Track each battery.** The workbook supplies the charging and discharging ratings, energy limits, efficiencies $\eta_b^c$ and $\eta_b^d$, and initial and final energy targets. The energy equation uses the previous period's ending energy.

```math
\begin{aligned}
0\le u_{t,b}\le P_b^{c,\max}, \qquad
&0\le v_{t,b}\le P_b^{d,\max},\\
E_b^{\min}\le e_{t,b}&\le E_b^{\max},\\
e_{t,b}&=e_{t-1,b}+\Delta t_t\left(\eta_b^c u_{t,b}-\frac{v_{t,b}}{\eta_b^d}\right),\\
e_{0,b}=E_b^{\mathrm{init}},\qquad &e_{T,b}=E_b^{\mathrm{final}}.
\end{aligned}
```

The separate charging and discharging limits in both examples allow simultaneous operation in the mathematical model. The DC-OPF output flags any battery and period where both values are positive.

### How the Python code works

1. **Read and check Excel.** `read_case` checks sheet names, required columns, row keys, and asset locations. `expand_over_time` repeats input rows for each period. The code matches demand and availability to the right rows using the bus or plant ID and the period.
2. **Add a variable to each row.** `generators.gppd.add_vars(...)` adds a variable column and takes the output limits from the same row. For example, the row keyed by `(2, "G1")` holds G1's inputs and the variable `dispatch_mw[2,G1]`. [gurobipy-pandas basic usage](https://gurobipy-pandas.readthedocs.io/en/stable/usage.html)
3. **Add the equations.** The code looks up both endpoint angles for each line and adds its flow equation, upper limit, and lower limit. It then groups supply and flows by bus to build the power balances. Generator ramps and battery energy equations use the previous period's values. The first period uses the initial values from Excel.
4. **Solve and read the tables.** `.gppd.X` puts the optimized values back on their original rows. `.gppd.Pi` reads the marginal value of each bus balance. Dividing by the period length gives the locational marginal price (LMP), in USD/MWh. This is the local change in system cost per extra MWh of demand at that bus and time. [Gurobi linear constraint attributes](https://docs.gurobi.com/projects/optimizer/en/current/reference/attributes/constraintlinear.html)

The supplied workbook gives a minimum cost of **17,243.50 USD**. The 3–4 tie carries 35 MW from bus 3 to bus 4 in all four hours. In hour 4, G4 supplies 2 MW. The LMP is 32 USD/MWh at bus 3 and 85 USD/MWh at bus 4. The price difference shows the effect of the limited transfer on the cost of serving additional load.

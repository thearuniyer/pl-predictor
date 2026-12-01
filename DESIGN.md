# Technical Design Document — `plpredict`

This document describes the architecture, data pipeline, statistical model, evaluation methodology, and dashboard definitions for `plpredict`.

---

## 1. System Architecture & Data Flow

`plpredict` is structured as an offline-reproducible batch pipeline backed by local raw file caching and DuckDB:

```mermaid
flowchart LR
    FD["football-data.co.uk (E0 CSVs)"] --> RAW["Bronze: data/raw/ (untouched CSV cache)"]
    SPI["538 SPI Archive (spi_matches.csv)"] --> RAW
    RAW -->|"clean.py (canonical names, dates)"| DB["Silver: DuckDB (matches, spi_pl)"]
    DB -->|"checks.py (4 quality gates)"| GATE{"All checks pass?"}
    GATE -->|"No"| FAIL["Exit non-zero"]
    GATE -->|"Yes"| MODEL["model.py (Dixon-Coles fit)"]
    MODEL --> SIM["simulate.py (10,000x Monte Carlo)"]
    MODEL --> BT["backtest.py (28-day walk-forward)"]
    SIM --> DASH["dashboard.py -> docs/data.json"]
    BT --> DASH
    DASH --> SITE["Static Site (docs/index.html)"]
```

### Key Engineering Decisions
- **Bronze layer (`data/raw/`)**: Raw downloads are saved untouched so every downstream step (cleaning, checking, fitting, simulating, backtesting) runs deterministically offline.
- **Canonical team-name resolution (`clean.py`)**: `CANONICAL_ALIASES` maps source-specific spellings (e.g., `"Man United"`, `"Man Utd"` → `"Manchester United"`; `"Spurs"` → `"Tottenham Hotspur"`) so `football-data.co.uk` and FiveThirtyEight SPI join without dropped fixtures.
- **Explicit date parsing**: `football-data.co.uk` mixes `dd/mm/yyyy` (modern) and `dd/mm/yy` (older seasons). Parsing both formats explicitly prevents pandas from silently swapping day and month.
- **Idempotent Silver storage (`storage.py`)**: `matches` has a primary key on `(date, home_team, away_team)` and uses `ON CONFLICT ... DO UPDATE`, so re-runs never duplicate rows and score corrections overwrite stale values.
- **Quality gates (`checks.py`)**: Four SQL checks run after every refresh (`result_matches_score`, `impossible_values`, `season_completeness`, `duplicate_fixtures`). Any failure exits non-zero.

---

## 2. Statistical Model: Time-Decayed Dixon-Coles

### Why Poisson Goals + Dixon-Coles instead of a Direct Classifier?
A direct 3-class classifier (Home / Draw / Away) only outputs match-outcome probabilities. Modelling **goal counts** directly gives two major advantages:
1. **Scoreline-level probabilities**: Goal distributions naturally produce expected goals ($\lambda, \mu$) and full score matrices $P(X=i, Y=j)$.
2. **Season simulation**: Monte Carlo season simulation requires simulated goals scored and conceded to compute **goal difference** and **goals for** tie-breakers in the Premier League table.

### Model Formulation (`model.py`)
Each team $i$ has two latent log-strength parameters:
- **Attack ($\alpha_i$)**: propensity to score (higher = stronger attack).
- **Defence ($\delta_i$)**: propensity to prevent goals (higher = stronger defence).

For a match between home team $h$ and away team $a$, expected goals are:

$$\lambda_{ha} = \exp(\alpha_h - \delta_a + \gamma)$$
$$\mu_{ha} = \exp(\alpha_a - \delta_h)$$

where $\gamma$ (`home_adv`) is the league-wide home advantage parameter.

#### Low-Score Correction ($\tau$)
Independent Poisson models slightly underpredict `0–0` and `1–1` draws and overpredict `1–0` and `0–1` scorelines. Following Dixon & Coles (1997), a single correlation parameter $\rho \in [-0.3, 0.3]$ adjusts the four low-score cells:

$$\tau(x, y) = \begin{cases} 1 - \lambda \mu \rho & \text{if } (x, y) = (0, 0) \\ 1 + \lambda \rho & \text{if } (x, y) = (0, 1) \\ 1 + \mu \rho & \text{if } (x, y) = (1, 0) \\ 1 - \rho & \text{if } (x, y) = (1, 1) \\ 1 & \text{otherwise} \end{cases}$$

#### Time Decay, Identifiability & Regularization
- **Exponential time decay**: Each historical match of age $d$ days is weighted by $w = 0.5^{d / H}$ with default half-life $H = 365$ days, so ratings track current form without discarding long-term strength.
- **Zero-sum centering**: $\alpha$ and $\delta$ are centred around $0$ because only rating differences are identifiable.
- **Ridge penalty**: An L2 penalty (`ridge = 1e-3`) shrinks extreme ratings for teams with few matches.
- **Promoted-team prior**: Teams with no prior Premier League history receive the **25th-percentile** attack and defence ratings (`default_attack`, `default_defence`). *(Known simplification; Championship/squad-value priors are on the roadmap.)*

---

## 3. Season Simulation & Backtesting

### Monte Carlo Season Simulation (`simulate.py`)
1. Seed every team's points, goals for, and goals against from all already-played matches in the target season.
2. For each remaining unplayed `(home, away)` pairing, sample 10,000 scorelines from the fitted `DixonColes.score_matrix(home, away)` (truncated at `MAX_GOALS = 10` per side).
3. Rank all 20 teams per simulation using **Points → Goal Difference → Goals For** (plus tiny random jitter to break exact ties).
4. Aggregate across the 10,000 runs to obtain `exp_points`, `exp_position`, `p_title`, `p_top4`, and `p_relegation`.

### Walk-Forward Backtest & Metrics (`backtest.py`)
To prevent lookahead bias, `walk_forward` steps through a season in **28-day blocks**. For each block, it refits the model using **only matches played strictly before the block start date** (requiring at least 380 prior matches).

Predictions are evaluated with four proper scoring / calibration metrics (lower is better for all):
- **Brier Score**: Mean squared error across the `(H, D, A)` probability vector, $\frac{1}{N}\sum_i \sum_{k \in \{H,D,A\}} (p_{ik} - o_{ik})^2$.
- **Ranked Probability Score (RPS)**: Penalizes probability mass placed further from the realized outcome on the ordered scale `Home > Draw > Away`.
- **Log Loss**: $-\frac{1}{N}\sum_i \log(p_{i, \text{actual}})$; heavily penalizes overconfident misses.
- **Expected Calibration Error (ECE)**: Weighted average of $|\text{observed frequency} - \text{mean predicted probability}|$ across 10 probability bins.

---

## 4. Dashboard Variable Glossary (`docs/`)

### Summary Strip & Model Parameters
| Variable | Meaning |
| :--- | :--- |
| **Matches Played** | Completed fixtures in the current season vs. total 380 double round-robin fixtures. |
| **Title Favourite** | Club with the highest simulated `WIN LEAGUE` probability. |
| **Home Advantage** | Fitted `home_adv` ($\gamma$) in log-goals ($\exp(\gamma) \approx$ multiplicative home scoring boost). |
| **Dixon-Coles ρ** | Low-score correlation parameter ($\rho$) adjusting `0–0`, `1–0`, `0–1`, `1–1` probabilities. |

### Season Forecast Table
| Column | Meaning |
| :--- | :--- |
| **MP / GD / PTS** | Current real-world Matches Played, Goal Difference, and League Points. |
| **ATT** | Fitted attack log-strength ($\alpha_i$). Positive = above-average scoring rate; `0.00` = league average. |
| **DEF** | Fitted defence log-strength ($\delta_i$). Positive = concedes fewer goals than average. |
| **PROJ. PTS** | Mean final points across 10,000 Monte Carlo season simulations (`exp_points`). |
| **WIN LEAGUE** | Percentage of simulations where the club finishes 1st (`p_title`). |
| **TOP 4** | Percentage of simulations where the club finishes 1st–4th (`p_top4`). |
| **RELEGATE** | Percentage of simulations where the club finishes 18th–20th (`p_relegation`). |

### Remaining Matches & Track Record
| Variable | Meaning |
| :--- | :--- |
| **xG (e.g., `1.84 – 0.92 xG`)** | Model expected goals ($\lambda, \mu$) for Home vs. Away. |
| **Pre-Match Probs (H / D / A)** | Stacked bar showing Home Win %, Draw %, and Away Win %. |
| **Pick / Hit** | Model's highest-probability outcome (`Home`/`Draw`/`Away`) and whether it matched the actual result (`✓ Hit` / `✗ Miss`). |

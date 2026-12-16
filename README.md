# Payment Schedule Service

A small Python service that takes a **purchase amount, APR and term** and returns an
installment payment schedule where **every cent is either principal or interest**.
No fees, no prepayment penalty, and the totals reconcile exactly.

```text
POST /schedule   {"amount": "10000.00", "apr": "6", "term_months": 36, "start_date": "2025-01-15"}
→ regular_payment 304.22 · final_payment 304.18 · total_interest 951.88 · fees 0.00 · 36 installments
```

## Quickstart

```bash
pip install -e ".[dev]"
```

```bash
pytest -q
```

```bash
uvicorn payment_schedule.api:app --reload    # interactive docs at http://127.0.0.1:8000/docs
```

## API

| Endpoint | Body | Returns |
|---|---|---|
| `POST /schedule` | `amount`, `apr` (percent), `term_months`, `start_date`, optional `day_count` (`30/360` default, or `actual/365`) | `regular_payment`, `final_payment`, `total_interest`, `total_paid`, `fees` (always `0.00`), `installments[]` |
| `POST /payoff` | same + `after_payment` (0 = before the first installment) | `payoff_amount`, `interest_saved`, `payments_skipped`, `prepayment_penalty` (always `0.00`) |
| `GET /health` | | `{"status": "ok"}` |

Every installment row has `number`, `due_date`, `payment`, `interest`, `principal`, `balance`.
Money goes out as JSON **strings** (`"304.22"`), never floats. Invalid input gets a `422` with a
readable message, never a `500`.

## Architecture

```text
            HTTP JSON
               │
   ┌───────────▼────────────┐   api.py      validation (pydantic), JSON ⇄ types,
   │  FastAPI layer         │               LoanError → 422. No math here.
   └───────────┬────────────┘
               │ Loan (frozen dataclass)
   ┌───────────▼────────────┐   engine.py   payment formula, schedule simulation,
   │  Amortization engine   │               payoff quotes, self-checked invariants
   └─────┬─────────────┬────┘
         │             │
   ┌─────▼─────┐ ┌─────▼─────┐
   │ money.py  │ │ dates.py  │   rounding rules · due-date arithmetic
   └───────────┘ └───────────┘
```

The engine has no web dependency, so it can sit behind a CLI, a queue worker or a
batch job without changes. The API is stateless: same input, same output, which makes it
trivial to cache, scale horizontally or replay.

## Design trade-offs

### 1. `Decimal`, not `float` (and not integer cents)

`0.1 + 0.2 == 0.30000000000000004` in binary floating point, and those errors compound
over 360 installments. Options:

| Option | Pro | Con |
|---|---|---|
| `float` | fast, everywhere | wrong; can't represent 0.10 exactly |
| `int` cents | exact, fast | rate math (`(1+r)^-n`) still needs fractions; easy to mix up units |
| **`Decimal`** ✅ | exact base-10, configurable precision | slower (irrelevant here) |

The payment formula runs at **50 significant digits**, then rounds once. The engine refuses
`float` input outright (`TypeError`), so a float can't sneak in through a refactor.

### 2. Rounding rules

There are three separate rounding decisions, and each has its own rule:

| What | Rule | Why |
|---|---|---|
| Level payment | **round up** to the cent (`ROUND_CEILING`) | the final payment is then ≤ the others, so the last payment never surprises upward |
| Per-period interest | **round half up** | it's what people check with a calculator; banker's rounding (half-even) cuts aggregate bias but looks wrong on a single statement |
| Final payment | **whatever is left**: `balance + interest` | the balance lands on exactly `0.00` |

So the schedule always reconciles. The engine checks this after every build, with real
`raise`s rather than `assert`s (which `python -O` strips out):

```
sum(principal) == amount
sum(payments)  == amount + sum(interest)
each payment   == its interest + its principal
final balance  == 0.00
```

**Cost of rounding up:** on a $200k, 6.5%, 30-year loan the payment is 1264.14 (exact:
1264.136…). The overpaid fractions of a cent compound, so the final payment is **$4.58
smaller** (1259.56), not ~$3.60 as you'd guess from "< 1¢ × 360".

### 3. Numerical conditioning (the surprising one)

One cent of payment moves the final balance by about `((1+r)^n − 1) / r` cents:

| Loan | 1¢ of payment moves the final balance by |
|---|---|
| 6% / 3 yr | ~$0.39 |
| 6.5% / 30 yr | ~$11 |
| 20% / 30 yr | ~$230 |
| 20% / 40 yr | ~$1,670 |

At high rate × term, **no single whole-cent payment amortizes cleanly**. So the engine:

1. Rounds the payment **up**. If that lasts the full term, done.
2. If rounding up would pay the loan off early, steps the payment **down** a cent at a
   time. The final payment is then *larger* than the others, and the response shows it.
3. **Refuses** if the final payment would be more than **2× the regular payment**. That's the
   line US Truth in Lending rules (Reg Z) draw for a "balloon payment". A balloon is
   exactly the kind of hidden cost this service exists to prevent.
4. **Refuses** if the payment doesn't cover interest (the balance would grow).

What that means for a $10,000 loan (`regular/final`):

| APR | 5 yr | 10 yr | 20 yr | 30 yr | 40 yr |
|---|---|---|---|---|---|
| 5% | 188.72/188.20 | 106.07/105.38 | 66.00/64.19 | 53.69/47.13 | 48.22/47.88 |
| 20% | 264.94/264.85 | 193.26/191.69 | 169.89/147.25 | 167.10/**208.49** | refused |
| 36% | 361.33/361.32 | 308.90/307.86 | 300.25/245.00 | refused | refused |

Every realistic consumer loan works. Only the pathological corners refuse, with a
message that says to shorten the term.

**Alternative considered:** keep sub-cent balances internally and round only for display.
Rejected, because the displayed rows would no longer add up, and it doesn't remove the
sensitivity: that comes from the *payment* being whole cents, not from the interest rounding.

### 4. Leap years and day count

Leap years matter in exactly two places, and they're kept separate:

**Due dates (always).** Payment *k* is due *k* months after the start date, computed
from the **start date**, never from the previous due date:

```
start 2024-01-31 → 2024-02-29 → 2024-03-31 → 2024-04-30      ✅ anchored
start 2024-01-31 → 2024-02-29 → 2024-03-29 → 2024-04-29      ❌ chained: drifts forever
```

Short months clamp to their last day. The Gregorian rules are tested: 2024 and 2000 are
leap years, 2100 is not.

**Interest (depends on `day_count`).**

| `day_count` | Interest per period | Leap-year Feb vs common Feb |
|---|---|---|
| `30/360` (default) | `balance × APR / 12` | **identical**: every month is 1/12 of a year |
| `actual/365` | `balance × APR × days / 365` | **one more day** of interest (29 vs 28 days) |

`30/360` is the default because it's predictable: the borrower can verify any row
with a calculator, and the level payment formula assumes equal periods. `actual/365` is
closer to how daily simple-interest loans (many auto loans) accrue. Because its periods are
unequal, the final payment absorbs the difference. *Not* implemented: `actual/actual`
(dividing by 366 in leap years), which mostly shows up in bond markets.

### 5. Early payoff

`POST /payoff` quotes payoff **right after a scheduled payment**:

- `payoff_amount` = remaining principal. Interest that hasn't accrued is never charged.
- `prepayment_penalty` is always `0.00` and exists only to say so explicitly.
- Invariant (tested): `payments made + payoff_amount == amount + interest actually charged`.

**Trade-off:** mid-period payoff (on day 17 of 30) would need per-diem accrual, which under
`30/360` raises its own convention questions. Quoting on due dates keeps every number exact
and verifiable. Per-diem payoff is the natural next feature.

### 6. Validation in two layers

| Layer | Catches | Example |
|---|---|---|
| pydantic (`api.py`) | shape and range | `amount: "100.005"`, `term_months: 0`, unknown `day_count` |
| engine (`Loan.__post_init__`, `build_schedule`) | business rules, including ones only knowable by simulating | balloon, negative amortization, loan too small for term |

The engine validates again even though the API already did. It's a library too, and the
API is only one of its possible callers.

Limits: amount 0.01 to 10,000,000.00 in whole cents · APR 0 to 100% · term 1 to 600 months.

## Edge cases and where they're tested

| Edge case | Behavior | Test |
|---|---|---|
| Rounding remainder | final payment absorbs it; balance ends at exactly 0.00 | `test_every_cent_is_accounted_for` |
| Interest exactly at ½ cent | rounds up (0.015 → 0.02) | `test_interest_rounds_half_up` |
| Payment rounding direction | up, so final ≤ regular when possible | `test_payment_is_rounded_up_so_final_payment_is_never_larger` |
| 0% APR | no division by zero; 1000/3 → 333.34, 333.34, 333.32 | `test_zero_apr_*` |
| Huge exponent (100% APR, 600 mo) | 50-digit precision, no float underflow | `test_level_payment_uses_high_precision_before_rounding` |
| Ill-conditioned loan | step down 1¢, or refuse a balloon | `test_step_down_*`, `test_balloon_final_payment_is_refused` |
| Payment ≤ interest | refused (negative amortization) | `test_negative_amortization_is_refused` |
| $1 over 30 years | refused, not silently shortened | `test_tiny_loan_on_long_term_is_rejected_*` |
| Jan 31 start | Feb 29 / Feb 28, then back to the 31st | `test_add_months`, `test_month_end_start_never_drifts_*` |
| Leap February interest | same under 30/360; +1 day under actual/365 | `test_30_360_*`, `test_actual_365_leap_*` |
| Payoff at 0 / mid / end | principal / remaining balance / 0.00 | `test_payoff_*` |
| Sub-cent amount, floats | 422 at the API; `TypeError` in the engine | `test_sub_cent_amount_rejected`, `test_floats_are_refused_*` |

## Not in scope (deliberately)

- **Persistence / auth.** The service is a pure calculator. Storing loans is a separate
  component with different failure modes.
- **Weekly or biweekly terms, skip-a-payment, variable rates.** Each changes the period
  model rather than adding a branch to it.
- **APR vs. note rate.** Real APR (Reg Z) folds fees into the rate. Since fees are zero
  here, the two are the same number, which is rather the point.

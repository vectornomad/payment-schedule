"""HTTP layer. Translates JSON <-> engine types and nothing else.

Run it:  uvicorn payment_schedule.api:app --reload
Docs:    http://127.0.0.1:8000/docs
"""

from datetime import date
from decimal import Decimal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import engine
from .engine import DayCount, LoanError

app = FastAPI(
    title="Payment Schedule Service",
    version="0.1.0",
    description="Installment schedules where every cent is principal or interest. Fees: always 0.00.",
)


class LoanRequest(BaseModel):
    # Decimal fields accept "1234.56" or 1234.56; send strings if your client uses floats.
    amount: Decimal = Field(gt=0, max_digits=10, decimal_places=2, examples=["12000.00"])
    apr: Decimal = Field(ge=0, le=100, decimal_places=4, description="Annual rate in percent, 6.5 = 6.5%")
    term_months: int = Field(ge=1, le=engine.MAX_TERM_MONTHS)
    start_date: date = Field(description="Loan origination date; payment k is due k months later")
    day_count: DayCount = DayCount.THIRTY_360

    def to_loan(self) -> engine.Loan:
        return engine.Loan(self.amount, self.apr, self.term_months, self.start_date, self.day_count)


class PayoffRequest(LoanRequest):
    after_payment: int = Field(ge=0, description="Pay off right after this installment (0 = before the first)")


class InstallmentOut(BaseModel):
    number: int
    due_date: date
    payment: Decimal
    interest: Decimal
    principal: Decimal
    balance: Decimal


class ScheduleOut(BaseModel):
    regular_payment: Decimal
    final_payment: Decimal
    total_interest: Decimal
    total_paid: Decimal
    fees: Decimal
    installments: list[InstallmentOut]


class PayoffOut(BaseModel):
    after_payment: int
    payoff_amount: Decimal
    interest_saved: Decimal
    payments_skipped: int
    prepayment_penalty: Decimal = Decimal("0.00")


@app.exception_handler(LoanError)
async def loan_error_handler(_: Request, exc: LoanError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/schedule", response_model=ScheduleOut)
def create_schedule(req: LoanRequest) -> ScheduleOut:
    s = engine.build_schedule(req.to_loan())
    return ScheduleOut(
        regular_payment=s.regular_payment,
        final_payment=s.final_payment,
        total_interest=s.total_interest,
        total_paid=s.total_paid,
        fees=s.fees,
        installments=[InstallmentOut(**vars(i)) for i in s.installments],
    )


@app.post("/payoff", response_model=PayoffOut)
def create_payoff(req: PayoffRequest) -> PayoffOut:
    quote = engine.payoff_quote(engine.build_schedule(req.to_loan()), req.after_payment)
    return PayoffOut(**vars(quote))

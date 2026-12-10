from fastapi import APIRouter, Depends, status, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import date
from typing import Optional
from app.database import get_db
from app.middleware.auth import get_current_user
from app.core.categories import category_key, is_known_category, normalize_category
from app.models.bill import CategoryFeedback
from app.models.expense import Expense
from app.models.user import User
from app.schemas.expense import (CategorySuggestOut, CategorySuggestRequest, ExpenseCreate, ExpenseOut, ExpenseParseOut,
                                 ExpenseParseRequest)
from app.ml import category_model
from app.middleware.ratelimit import rate_limited
from app.services.expense_parser import ParseFailed, parse_expenses
from app.tools import queries
from sqlalchemy.future import select
from sqlalchemy import desc, func
from app.schemas.expense import ExpenseUpdate
router = APIRouter(prefix="/expenses", tags=["expenses"])
from sqlalchemy import desc, asc
from sqlalchemy.sql import func


@router.get("/", response_model=list[ExpenseOut])
async def list_expenses(

    skip: int = 0,
    limit: int = 50,

    category: str | None = None,

    sort: str = "expense_date",
    order: str = "desc",

    from_date: date | None = Query(None),
    to_date: date | None = Query(None),

    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):

    # Allowed fields (prevent SQL injection)
    sort_map = {
        "expense_date": Expense.expense_date,
        "amount": Expense.amount,
        "category": Expense.category,
    }

    if sort not in sort_map:
        raise HTTPException(400, detail="Invalid sort field")

    sort_column = sort_map[sort]
    order_func = desc if order == "desc" else asc


    # ---------------- FILTERS ----------------
    # The same user/date/category conditions the data tools use (category matched case-insensitively).

    query = select(Expense).where(
        *queries.expense_scope(current_user.id, from_date, to_date, category)
    )


    # ---------------- SORT + PAGINATION ----------------

    query = (
        query
        .order_by(order_func(sort_column))
        .offset(skip)
        .limit(limit)
    )


    result = await db.execute(query)

    return result.scalars().all()



@router.post(
    "/",
    response_model=ExpenseOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_expense(
    expense: ExpenseCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):

    new_expense = Expense(
        user_id=current_user.id,
        amount=expense.amount,
        category=expense.category.lower() if expense.category else None,
        description=expense.description,
        expense_date=expense.expense_date or date.today(),
        extra_data=expense.extra_data,
    )

    db.add(new_expense)

    # V8: the user changed the suggested category -> a training row for the next fine-tune (same rule as bill confirm).
    predicted = expense.predicted_category
    if (expense.description and predicted and is_known_category(predicted)
            and category_key(predicted) != category_key(expense.category)):
        db.add(CategoryFeedback(
            user_id=current_user.id,
            text=expense.description[:255],
            predicted=normalize_category(predicted),
            final=expense.category,
            source="form",
        ))

    await db.commit()
    await db.refresh(new_expense)

    return new_expense


@router.post("/parse", response_model=ExpenseParseOut)
async def parse_expense_text(
    body: ExpenseParseRequest,
    current_user: User = Depends(get_current_user),
    _: None = Depends(rate_limited(20)),
):
    """Read a typed or spoken sentence and return expense DRAFTS. Nothing is saved here."""
    try:
        drafts = await parse_expenses(body.text)
    except ParseFailed as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ExpenseParseOut(drafts=drafts)


@router.post("/suggest-category", response_model=CategorySuggestOut)
async def suggest_category(
    body: CategorySuggestRequest,
    current_user: User = Depends(get_current_user),
    _: None = Depends(rate_limited(60)),
):
    """Suggest one of the 7 categories for an expense description (V8). Nothing is saved; the form shows it and the
    user keeps or changes it. Always answers: the LLM first, the local model if it fails, the keyword map last.
    Not traced in Langfuse: the form calls it as the user types, which would bury the useful traces."""
    return CategorySuggestOut(**category_model.suggest_dict(await category_model.suggest(body.text)))


@router.put("/{expense_id}", response_model=ExpenseOut)
async def update_expense(
    expense_id: int,
    expense: ExpenseUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):

    result = await db.execute(
        select(Expense).where(
            Expense.id == expense_id,
            Expense.user_id == current_user.id,
        )
    )

    db_expense = result.scalar_one_or_none()

    if not db_expense:
        raise HTTPException(status_code=404, detail="Expense not found")

    data = expense.model_dump(exclude_unset=True)
    if "category" in data and data["category"]:
        data["category"] = data["category"].lower()

    for key, value in data.items():
        setattr(db_expense, key, value)
    
    db_expense.updated_at = func.now()

    await db.commit()
    await db.refresh(db_expense)

    return db_expense

@router.delete("/{expense_id}", status_code=204)
async def delete_expense(
    expense_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):

    result = await db.execute(
        select(Expense).where(
            Expense.id == expense_id,
            Expense.user_id == current_user.id,
        )
    )

    db_expense = result.scalar_one_or_none()

    if not db_expense:
        raise HTTPException(status_code=404, detail="Expense not found")

    await db.delete(db_expense)
    await db.commit()

    return None

@router.get("/stats")
async def expense_stats(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):

    total, _ = await queries.spend_sum(db, current_user.id, from_date, to_date)
    rows = await queries.category_totals(db, current_user.id, from_date, to_date)

    return {
        "total": total,
        "by_category": dict(rows)
    }

from datetime import date
from typing import Optional, Dict, Any

from pydantic import BaseModel, Field, field_validator


class ExpenseCreate(BaseModel):
    amount: float = Field(gt=0)
    category: str = Field(max_length=100)
    description: Optional[str] = Field(None, max_length=255)
    expense_date: Optional[date] = None
    extra_data: Optional[Dict[str, Any]] = None
    # V8: the category the form suggested (POST /expenses/suggest-category). Not stored on the expense; when the user
    # picked something else, the create route records the correction in category_feedback.
    predicted_category: Optional[str] = Field(None, max_length=100)

    @field_validator("category", "description", mode="before")
    @classmethod
    def clean_text(cls, v):
        if v is None:
            return v

        v = v.strip()

        if not v:
            raise ValueError("Field cannot be empty")

        return v

    @field_validator("predicted_category", mode="before")
    @classmethod
    def optional_text(cls, v):
        if v is None:
            return None
        v = str(v).strip()
        return v or None



class ExpenseUpdate(BaseModel):
    amount: Optional[float] = Field(None, gt=0)
    category: Optional[str] = Field(None, max_length=100)
    description: Optional[str] = Field(None, max_length=255)
    expense_date: Optional[date] = None
    extra_data: Optional[Dict[str, Any]] = None
    @field_validator("category", "description", mode="before")
    @classmethod
    def clean_text(cls, v):
        if v is None:
            return v

        v = v.strip()

        if not v:
            raise ValueError("Field cannot be empty")

        return v


class ExpenseOut(BaseModel):
    id: int
    amount: float
    category: str
    description: Optional[str]
    expense_date: date
    extra_data: Optional[Dict[str, Any]]

    class Config:
        from_attributes = True


class ExpenseParseRequest(BaseModel):
    """A typed or spoken sentence to turn into expense drafts (POST /expenses/parse)."""
    text: str = Field(min_length=1, max_length=500)

    @field_validator("text")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Text cannot be empty")
        return v


class ExpenseDraft(BaseModel):
    """One expense found in the text. Nothing is saved until the user confirms it."""
    amount: float = Field(gt=0)
    category: str
    description: Optional[str] = None
    expense_date: date
    # V8: who chose the category. "parser" = the parse model itself; otherwise the category model that filled in
    # when the parser gave none of the 7 (llm | finetuned | embed_lr | keyword). needs_review: ask the user to check.
    category_source: str = "parser"
    needs_review: bool = False


class ExpenseParseOut(BaseModel):
    drafts: list[ExpenseDraft]


class CategorySuggestRequest(BaseModel):
    """An expense description to suggest a category for (POST /expenses/suggest-category). The same 255-character
    limit as Expense.description."""
    text: str = Field(min_length=1, max_length=255)

    @field_validator("text")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Text cannot be empty")
        return v


class CategorySuggestOut(BaseModel):
    """V8 app/ml/category_model.py's answer. needs_review: the model is unsure, ask instead of pre-filling."""
    category: str
    confidence: Optional[float] = None      # a local model's probability; null for the LLM and the keyword map
    source: str                             # llm | finetuned | embed_lr | keyword
    needs_review: bool

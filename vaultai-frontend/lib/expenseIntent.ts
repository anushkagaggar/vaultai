// Recognising "log this expense" messages in the chat, and the offline fallback parser (V6).
//
// isExpenseMessage decides whether a chat message is about recording spending (so it goes to the expense
// parser) or is a plan request (so it goes to /plans/chat). It is deliberately conservative: a plan word such
// as "budget" or "invest" always wins, because wrongly saving a plan request as an expense is the costly mistake.
//
// parseExpenseFallback is only used when the AI parser (POST /expenses/parse) is unreachable. The result is
// still shown on the confirm card, nothing is saved without the user's say-so.

import { todayLocal } from "./bills";
import { CATEGORIES, DEFAULT_CATEGORY } from "./categories";
import type { ExpenseDraft } from "./backend";

const CATEGORY_KEYWORDS: Record<string, string> = {
  food: "Food", grocery: "Food", groceries: "Food", restaurant: "Food", eat: "Food", lunch: "Food", dinner: "Food", breakfast: "Food",
  transport: "Transport", cab: "Transport", uber: "Transport", ola: "Transport", auto: "Transport", bus: "Transport", train: "Transport", fuel: "Transport", petrol: "Transport",
  shopping: "Shopping", clothes: "Shopping", clothing: "Shopping", amazon: "Shopping", flipkart: "Shopping",
  utilities: "Utilities", electricity: "Utilities", water: "Utilities", internet: "Utilities", wifi: "Utilities", mobile: "Utilities", recharge: "Utilities",
  health: "Health", medicine: "Health", doctor: "Health", hospital: "Health", pharmacy: "Health", gym: "Health",
  entertainment: "Entertainment", movie: "Entertainment", netflix: "Entertainment", game: "Entertainment",
};

// Words that mean "this is a planning question", whatever else the message says.
const PLAN_WORDS = /\b(budget|invest|investment|investing|goal|plan|simulate|what.?if|save|saving|savings|afford|emergency fund|debt|loan|emi|retire|retirement|income|salary)\b|बजट|निवेश|लक्ष्य|बचत|योजना|कर्ज|लोन/i;

// Something was spent or should be recorded. Devanagari words sit outside \b because \b only understands ASCII letters.
const ACTION_WORDS = /\b(add|log|logged|record|recorded|spent|spend|bought|purchased|paid|kharch|kharcha|kharche|diye|diya|liye|jodo|jod|daalo|dalo|likho|darj)\b|खर्च|ख़र्च|खरीद|दिए|दिया|लिए|आड|ऐड|एड|जोड़|दर्ज|लिख|डाल/i;

// A number: digits, Devanagari digits, or a spoken magnitude (Whisper sometimes writes numbers out).
const HAS_AMOUNT = /\d|[०-९]|\b(hundred|thousand|lakh|hazaar|hazar|sau)\b|हज़ार|हजार|सौ|लाख/i;

/** True if the message mentions an amount at all (used as a safety net when the plan router cannot place a message). */
export function mentionsAmount(text: string): boolean {
  return HAS_AMOUNT.test(text);
}

export function isExpenseMessage(text: string): boolean {
  return ACTION_WORDS.test(text) && HAS_AMOUNT.test(text) && !PLAN_WORDS.test(text);
}

function dateOffsetFromToday(days: number): string {
  const date = new Date();
  date.setDate(date.getDate() - days);
  return date.toLocaleDateString("en-CA");        // YYYY-MM-DD in the user's own timezone
}

/** Best-effort parse without the AI: first amount, a category keyword, "today" / "yesterday" or dd/mm/yyyy. */
export function parseExpenseFallback(text: string): ExpenseDraft | null {
  let rest = text;

  let expense_date = todayLocal();
  const explicit = rest.match(/(\d{1,2})[\/\-](\d{1,2})[\/\-](\d{4})/);
  if (explicit) {
    expense_date = `${explicit[3]}-${explicit[2].padStart(2, "0")}-${explicit[1].padStart(2, "0")}`;
    rest = rest.replace(explicit[0], " ");           // so its digits are not mistaken for the amount
  } else if (/\b(day before yesterday|parso)\b|परसों/i.test(rest)) {
    expense_date = dateOffsetFromToday(2);
  } else if (/\b(yesterday|kal)\b|कल/i.test(rest)) {
    expense_date = dateOffsetFromToday(1);
  }

  const amountMatch =
    rest.match(/(?:₹|rs\.?\s*)(\d[\d,]*(?:\.\d+)?)/i) ??
    rest.match(/(\d[\d,]*(?:\.\d+)?)\s*(?:₹|rs\.?|rupees?|rupaye|रुपये)/i) ??
    rest.match(/(\d[\d,]*(?:\.\d+)?)/);
  if (!amountMatch) return null;
  const amount = parseFloat(amountMatch[1].replace(/,/g, ""));
  if (!Number.isFinite(amount) || amount <= 0) return null;

  const lower = text.toLowerCase();
  let category: string = DEFAULT_CATEGORY;
  for (const [keyword, value] of Object.entries(CATEGORY_KEYWORDS)) {
    if (lower.includes(keyword)) { category = value; break; }
  }
  if (!(CATEGORIES as readonly string[]).includes(category)) category = DEFAULT_CATEGORY;

  // Description: the words after the amount that are not filler.
  const FILLER = new Set(["today", "yesterday", "add", "expense", "log", "record", "spent", "bought", "paid", "for", "using", "via", "on", "the", "a", "an", "my", "i", "rs", "rupees", "rupee", "kal"]);
  const afterAmount = rest.slice((amountMatch.index ?? 0) + amountMatch[0].length);
  const words = afterAmount.split(/\s+/).filter((w) => w.length > 1 && !FILLER.has(w.toLowerCase()) && !/^\d/.test(w) && !/[\/:₹]/.test(w));
  const description = words.slice(0, 4).join(" ") || null;

  return { amount, category, description, expense_date };
}

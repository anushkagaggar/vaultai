// Single list of expense categories for the UI.
// Mirrors backend/app/core/categories.py: keep both in sync when you add or rename a category.
export const CATEGORIES = [
  "Food",
  "Transport",
  "Shopping",
  "Utilities",
  "Health",
  "Entertainment",
  "Other",
] as const;

export type Category = (typeof CATEGORIES)[number];

export const DEFAULT_CATEGORY: Category = "Other";

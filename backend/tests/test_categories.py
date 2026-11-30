from app.core.categories import (
    CATEGORIES,
    DEFAULT_CATEGORY,
    category_key,
    is_known_category,
    normalize_category,
)


def test_categories_are_the_agreed_seven():
    assert CATEGORIES == [
        "Food",
        "Transport",
        "Shopping",
        "Utilities",
        "Health",
        "Entertainment",
        "Other",
    ]
    assert DEFAULT_CATEGORY in CATEGORIES


def test_normalize_is_case_and_space_insensitive():
    assert normalize_category("food") == "Food"
    assert normalize_category("  TRANSPORT ") == "Transport"


def test_normalize_unknown_or_empty_falls_back():
    assert normalize_category("pets") == "Other"
    assert normalize_category("") == "Other"
    assert normalize_category(None) == "Other"
    assert normalize_category("pets", default="Shopping") == "Shopping"


def test_is_known_category():
    assert is_known_category("Health")
    assert is_known_category("health")
    assert not is_known_category("pets")
    assert not is_known_category(None)


def test_category_key_matches_stored_form():
    # The API stores categories lower-cased.
    assert category_key("  Food ") == "food"

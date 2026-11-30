import os

import pytest

from app.core.files import MAX_FILENAME_LENGTH, safe_filename, safe_join


def test_safe_filename_keeps_normal_names():
    assert safe_filename("Sample Expense Entries.txt") == "Sample Expense Entries.txt"
    assert safe_filename("report (1).pdf") == "report (1).pdf"


def test_safe_filename_drops_directory_parts():
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("..\\..\\windows\\system.ini") == "system.ini"
    assert safe_filename("/abs/path/bill.pdf") == "bill.pdf"


def test_safe_filename_cleans_odd_characters_and_hidden_names():
    assert safe_filename("bill<>|?.pdf") == "bill____.pdf"
    assert safe_filename(".hidden") == "hidden"
    assert safe_filename("..") == "document"
    assert safe_filename("") == "document"
    assert safe_filename(None) == "document"


def test_safe_filename_keeps_non_latin_letters():
    assert safe_filename("बिल.pdf") == "बिल.pdf"


def test_safe_filename_keeps_extension_when_truncating():
    name = ("a" * 400) + ".pdf"
    result = safe_filename(name)

    assert result.endswith(".pdf")
    assert len(result) <= MAX_FILENAME_LENGTH


def test_safe_join_allows_files_inside_directory(tmp_path):
    result = safe_join(str(tmp_path), "bill.pdf")

    assert result == os.path.abspath(os.path.join(str(tmp_path), "bill.pdf"))


@pytest.mark.parametrize("bad", ["../x.txt", "../../x.txt", "sub/../../x.txt"])
def test_safe_join_blocks_escape(tmp_path, bad):
    with pytest.raises(ValueError):
        safe_join(str(tmp_path), bad)

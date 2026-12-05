"""Pure share-code helpers."""

import pytest

from app.services.problem_shares import ALPHABET, _new_code, display_code, normalize_code


def test_code_round_trips_display_and_normalization():
    code = _new_code()
    assert len(code) == 12
    assert all(ch in ALPHABET for ch in code)
    rendered = display_code(code)
    assert rendered.startswith("CA-")
    assert len(rendered) == 17
    assert normalize_code(rendered) == code
    assert normalize_code(rendered.lower().replace("-", " ")) == code


def test_code_rejects_invalid_values():
    for value in ("", "CA-1234", "CA-1234-5678-90OU", "U" * 12):
        with pytest.raises(ValueError, match="INVALID_SHARE_CODE"):
            normalize_code(value)

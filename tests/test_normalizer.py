from app.services.text_normalizer import normalize, normalize_text


def test_original_text_is_always_preserved():
    result = normalize("brickwork ho gya")
    assert result.original_text == "brickwork ho gya"


def test_ho_gya_normalizes_to_completed():
    result = normalize("brickwork ho gya")
    assert "completed" in result.normalized_text.lower()


def test_cement_kal_ayega_normalizes_to_expected_arrival():
    result = normalize("cement kal ayega")
    assert "expected to arrive" in result.normalized_text.lower()
    assert "tomorrow" in result.normalized_text.lower()


def test_cement_not_arrived_yet():
    result = normalize("cement abhi tak nhi aaya")
    normalized = result.normalized_text.lower()
    assert "not" in normalized
    assert "arrived" in normalized


def test_rain_delay_phrase():
    result = normalize("baarish ki wajah se kaam ruk gaya")
    normalized = result.normalized_text.lower()
    assert "rain" in normalized
    assert "due to" in normalized
    assert "stopped" in normalized


def test_no_repeated_words_after_normalization():
    result = normalize("Ground floor brickwork complete ho gaya.")
    normalized = result.normalized_text.lower()
    assert "completed completed" not in normalized


def test_normalize_text_convenience_wrapper_matches_normalize():
    text = "slab ka kaam complete"
    assert normalize_text(text) == normalize(text).normalized_text


def test_untouched_english_text_stays_readable():
    result = normalize("Plastering will start tomorrow")
    assert "plastering" in result.normalized_text.lower()
    assert "start" in result.normalized_text.lower()


# --- Regression: verb-specific "<verb> ho gaya" idioms must beat the generic "ho gaya" ---

import pytest


@pytest.mark.parametrize("text,expected", [
    ("brickwork start ho gaya", "brickwork started"),
    ("brickwork shuru ho gaya", "brickwork started"),
    ("brickwork shuru ho gya", "brickwork started"),
    ("brickwork complete ho gaya", "brickwork completed"),
    ("brickwork ho gya", "brickwork completed"),
    ("aaj se shuru ho gaya", "started today"),
    ("kaam band ho gaya", "work stopped"),
    ("brickwork band ho gaya", "brickwork stopped"),
])
def test_ho_gaya_idioms_normalize_by_their_verb(text, expected):
    result = normalize(text)
    assert result.normalized_text == expected
    assert result.original_text == text          # original is never lost


def test_started_rule_is_reachable_not_shadowed_by_generic_completion():
    assert "completed" not in normalize("shuru ho gaya").normalized_text

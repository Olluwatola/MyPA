from src.app.core.privacy.redact import Redactor


def test_a_nickname_is_the_user() -> None:
    redactor = Redactor("Oluwatola Odunlami", [], "Tola, TJ")
    masked = redactor.redact("Hi Tola,\ncan TJ send it?")

    assert "Tola" not in masked and "TJ" not in masked
    own = [redactor.tokens[token] for token in redactor.own_tokens]
    assert {"Tola", "TJ"} <= set(own)
    assert redactor.restore(masked) == "Hi Tola,\ncan TJ send it?"

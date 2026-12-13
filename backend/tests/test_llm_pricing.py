from decimal import Decimal

from src.app.core.llm.pricing import MODEL_PRICES, cost_for


class TestCostFor:
    def test_known_model_prices_input_and_output_separately(self):
        # gpt-5: $1.25 / 1M input, $10 / 1M output.
        # 2,000,000 input -> $2.50 ; 500,000 output -> $5.00 ; total $7.50 (exact Decimal).
        assert cost_for("gpt-5", prompt_tokens=2_000_000, completion_tokens=500_000) == Decimal("7.50")

    def test_unknown_model_is_zero_not_a_crash(self, caplog):
        assert cost_for("some-brand-new-model", prompt_tokens=1000, completion_tokens=1000) == Decimal(0)
        assert "No price for model" in caplog.text

    def test_gemini_model_is_priced(self):
        # gemini-3.5-flash: $0.30 / 1M input, $2.50 / 1M output.
        assert cost_for("gemini-3.5-flash", prompt_tokens=1_000_000, completion_tokens=1_000_000) == Decimal("2.80")

    def test_default_openrouter_models_are_priced(self):
        # Every default OpenRouter tier model must be in the table, or its calls are logged at $0.
        from src.app.core.config import LlmTierSettings

        # Code defaults, not the local .env (which may name any model).
        for tier in ("HIGH", "MEDIUM", "LOW"):
            assert LlmTierSettings.model_fields[f"LLM_TIER_{tier}_OPENROUTER_MODEL"].default in MODEL_PRICES

    def test_zero_token_call_is_zero(self):
        assert cost_for("claude-opus-5", prompt_tokens=0, completion_tokens=0) == Decimal(0)

    def test_self_hosted_model_is_free_but_known(self):
        # Tokens still recorded elsewhere; the cost itself is 0 and emits no unknown-model warning.
        assert "llama3.1:8b" in MODEL_PRICES
        assert cost_for("llama3.1:8b", prompt_tokens=5000, completion_tokens=5000) == Decimal(0)

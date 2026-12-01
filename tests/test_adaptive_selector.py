from prompt_engine.adaptive_selector import choose_strategy
from prompt_engine.prompt_templates import build_prompt

def test_feedback_changes_strategy_and_prompt():
    d = {"category":"dependency", "confidence":.9, "evidence":["missing package"]}
    first, _ = choose_strategy(d, 1)
    second, _ = choose_strategy(d, 2, first, "YAML parse failed")
    assert first == "few-shot" and second == "feedback-driven"
    assert build_prompt(first, d, "log") != build_prompt(second, d, "log", feedback="YAML parse failed")

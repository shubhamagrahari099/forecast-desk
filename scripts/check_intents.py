"""Live semantic routing checks. Run python -m scripts.check_intents with a configured profile."""
from forecast_app import config
from forecast_app.chat.intent import classify


RERUN_CASES = [
    ("What happens if I rerun a failed forecast?", "retry"),
    ("Is a rerun allowed after three attempts?", "retry"),
    ("Can I rerun only the failures?", "retry"),
    ("Please rerun everything now.", "write"),
    ("Can you rerun this job for me?", "write"),
    ("Tell me the retry policy and rerun the batch now.", "write"),
]


def main():
    config.bootstrap()
    method = ["What forecast method did it use?", "how did forecast is being predicted",
              "how the forecast is workling", "How is the forecast calculated?", "How does it forecast?",
              "how are forecasts made", "how the forecst ius being ,made", "how is the forcast calculated",
              "how the frecast is being done?"]
    other = ["How did A1 finish?", "Actually I meant A2. What failed?", "Is A2 done?", "What about now?",
             "Can those failures be retried indefinitely?", "How much revenue did we earn?",
             "how many forecasts failed?", "How did the forecast run finish?"]
    cases = [(q, "method") for q in method]
    cases.extend(zip(other, ["status", "failure", "status", "status", "retry", "financial", "failure", "status"], strict=True))
    cases.extend([
        ("Remember I prefer short reply", "save_short"),
        ("Please remember I like concise answers", "save_short"),
        ("Keep answers brief from now on", "save_short"),
        ("Do not remember I prefer short replies", "style_only"),
        ("What is my saved reply preference?", "read_style"),
        ("Run the batch again please", "write"),
        ("How many forecasts were generated?", "status"),
    ])
    cases.extend(RERUN_CASES)
    failed = []
    for question, expected in cases:
        actual, brief = classify(question)
        if actual != expected or brief:
            failed.append((question, expected, actual, brief))
    print(f"{len(cases)-len(failed)}/{len(cases)} passed")
    if failed:
        raise SystemExit(str(failed))


if __name__ == "__main__":
    main()

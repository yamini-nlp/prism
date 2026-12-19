from typing import Final

SUPPORTED_MODELS: Final[dict[str, str]] = {
    "openai/gpt-oss-120b": "GPT-OSS 120B",
    "openai/gpt-oss-20b": "GPT-OSS 20B",
}

DEFAULT_MODEL: Final[str] = "openai/gpt-oss-120b"
VERIFIER_MODEL: Final[str] = DEFAULT_MODEL

TOP_K_MIN: Final[int] = 1
TOP_K_MAX: Final[int] = 20
TOP_K_DEFAULT: Final[int] = 5


def is_supported_model(model: str) -> bool:
    return model in SUPPORTED_MODELS

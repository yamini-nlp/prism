from typing import Final

SUPPORTED_MODELS: Final[dict[str, str]] = {
    "openai/gpt-oss-120b": "GPT-OSS 120B",
    "openai/gpt-oss-20b": "GPT-OSS 20B",
}

DEFAULT_MODEL: Final[str] = "openai/gpt-oss-120b"
VERIFIER_MODEL: Final[str] = DEFAULT_MODEL
DEFAULT_JUDGE_MODEL: Final[str] = "qwen/qwen3.8-27b"

TOP_K_MIN: Final[int] = 1
TOP_K_MAX: Final[int] = 20
TOP_K_DEFAULT: Final[int] = 5


def is_supported_model(model: str) -> bool:
    return model in SUPPORTED_MODELS


def judge_request_options(model: str) -> dict[str, str]:
    if model.startswith("openai/gpt-oss"):
        return {"reasoning_effort": "low"}
    if model.startswith("qwen/"):
        return {"reasoning_effort": "none", "reasoning_format": "hidden"}
    return {}

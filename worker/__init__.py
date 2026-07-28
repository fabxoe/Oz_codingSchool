"""Pneumonia inference worker package."""

__all__ = ["PneumoniaEnsemble"]


def __getattr__(name: str):
    """AI dependency group이 설치된 실제 추론 시점에만 모델을 import한다."""
    if name == "PneumoniaEnsemble":
        from .model import PneumoniaEnsemble

        return PneumoniaEnsemble
    raise AttributeError(name)

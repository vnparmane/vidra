from typing import Protocol

from ..domain.pipeline import analyze


class AnalysisEngine(Protocol):
    def analyze(self, site: dict, scenes: list[dict]) -> tuple[list[dict], list[dict]]: ...


class SpectralPersistenceEngine:
    def analyze(self, site, scenes):
        return analyze(site, scenes)
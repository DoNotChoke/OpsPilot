"""Settings of the generated history (generator/config.yaml)."""

import math
from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

CONFIG = Path(__file__).with_name("config.yaml")


class Size(BaseModel):
    """How much is made: a share of the shop's requests, and the time between two metrics."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    scale: float = Field(gt=0)
    metrics_seconds: int = Field(gt=0, le=3600)


class Config(BaseModel):
    """Everything besides the measured profile that decides what a day looks like."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    seed: int
    first_day: date
    days: int = Field(default=1, gt=0)
    jitter: float = Field(ge=0, le=0.5)
    swing: float = Field(ge=0, lt=1)
    peak_hour: int = Field(default=14, ge=0, le=23)
    weekend: float = Field(gt=0)
    sizes: dict[str, Size]

    def load(self, day: date, hour: int) -> float:
        """Traffic of an hour compared with the average of a working day."""
        wave = 1 + self.swing * math.cos(2 * math.pi * (hour - self.peak_hour) / 24)
        return wave * (self.weekend if day.weekday() >= 5 else 1)


def load_config(path: Path = CONFIG) -> Config:
    """Read the settings."""
    return Config.model_validate(yaml.safe_load(path.read_text()))

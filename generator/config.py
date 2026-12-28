"""Settings of the generated history (generator/config.yaml)."""

import math
from datetime import date
from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

CONFIG = Path(__file__).with_name("config.yaml")


def _ordered(value: tuple[float, float]) -> tuple[float, float]:
    """A range must begin with its smaller end."""
    if not 0 <= value[0] <= value[1]:
        raise ValueError("a range must go from a smaller to a larger number")
    return value


Share = Annotated[float, Field(ge=0, le=1)]
Range = Annotated[tuple[float, float], AfterValidator(_ordered)]


class Size(BaseModel):
    """How much is made: a share of the shop's requests, and the time between two metrics."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    scale: float = Field(gt=0)
    metrics_seconds: int = Field(gt=0, le=3600)


class Defects(BaseModel):
    """How dirty the data is. Without values it is clean."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    duplicate_spans: Share = 0
    late_spans: Share = 0
    late_minutes: Range = (2, 55)  # at most until the end of the next hour
    json_logs_from: date | None = None
    hot_user: Share = 0
    skewed_hours: Share = 0
    skew_seconds: Range = (0.5, 5)


class Incidents(BaseModel):
    """How often something breaks, and how often something changes. Without values never."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    per_day: int = Field(default=0, ge=0, le=12)
    minutes: Range = (10, 40)
    with_change: Share = 0
    decoys: Share = 0
    harmless_changes: int = Field(default=0, ge=0)
    stray_errors: Share = 0

    @model_validator(mode="after")
    def _fits(self) -> Self:
        """Incidents never overlap: each has its own part of the day, with 10 minutes to spare."""
        if self.per_day * (self.minutes[1] + 11) > 24 * 60:
            raise ValueError("so many incidents of this length do not fit into a day")
        return self


class Release(BaseModel):
    """A new version of a service that is slower from this day on."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    day: date
    service: str
    version: str
    slower: float = Field(gt=0)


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
    defects: Defects = Defects()
    incidents: Incidents = Incidents()
    release: Release | None = None

    def load(self, day: date, hour: int) -> float:
        """Traffic of an hour compared with the average of a working day."""
        wave = 1 + self.swing * math.cos(2 * math.pi * (hour - self.peak_hour) / 24)
        return wave * (self.weekend if day.weekday() >= 5 else 1)


def load_config(path: Path = CONFIG) -> Config:
    """Read the settings."""
    return Config.model_validate(yaml.safe_load(path.read_text()))

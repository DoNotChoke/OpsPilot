"""The only actions there are. ADR 0005 explains the limits; changing them needs an ADR."""

from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

NAMESPACE = "shop"
FLAG_MAP = "flagd-config"
MAX_REPLICAS = 5
Risk = Literal["low", "medium", "high"]
DeploymentName = Literal[
    "ad",
    "cart",
    "checkout",
    "currency",
    "email",
    "frontend",
    "frontend-proxy",
    "image-provider",
    "payment",
    "product-catalog",
    "quote",
    "recommendation",
    "shipping",
]
DEPLOYMENTS: tuple[str, ...] = get_args(DeploymentName)


class NotAllowedError(Exception):
    """The action is refused; the message tells the model why."""


class Strict(BaseModel):
    """No unknown fields and no converted types."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Workload(Strict):
    """A service of the shop that keeps no data."""

    namespace: Literal["shop"]
    kind: Literal["Deployment"]
    name: DeploymentName


class FlagMap(Strict):
    """The file with the feature flags."""

    namespace: Literal["shop"]
    kind: Literal["ConfigMap"]
    name: Literal["flagd-config"]


class Revision(Strict):
    """Without a number: the previous version."""

    revision: int | None = Field(default=None, ge=1)


class Replicas(Strict):
    """Never zero, which would be a deletion in disguise."""

    replicas: int = Field(ge=1, le=MAX_REPLICAS)


class NoParams(Strict):
    """Nothing to choose."""


class FlagOff(Strict):
    """All flags are fault switches, so they can only be turned off."""

    flag: str = Field(min_length=1, max_length=100)
    value: Literal["off"]


class Rollback(Strict):
    """Back to an older pod template."""

    kind: Literal["rollback"]
    target: Workload
    params: Revision


class Scale(Strict):
    """Another number of pods."""

    kind: Literal["scale"]
    target: Workload
    params: Replicas


class Restart(Strict):
    """New pods from the same template."""

    kind: Literal["restart"]
    target: Workload
    params: NoParams


class ToggleFlag(Strict):
    """Turn a feature flag off."""

    kind: Literal["toggle_flag"]
    target: FlagMap
    params: FlagOff


Allowed = Rollback | Scale | Restart | ToggleFlag
ALLOWED: TypeAdapter[Allowed] = TypeAdapter(Annotated[Allowed, Field(discriminator="kind")])


def check(action: object) -> Allowed:
    """The action as a typed object, or NotAllowedError for everything else."""
    try:
        return ALLOWED.validate_python(action)
    except ValidationError as err:
        problems = []
        for error in err.errors(include_url=False, include_input=False):
            where = ".".join(str(part) for part in error["loc"][1:])  # the first part is the kind
            problems.append(f"{where}: {error['msg']}" if where else error["msg"])
        raise NotAllowedError(f"Not on the allowlist. {'; '.join(problems)}"[:600]) from err

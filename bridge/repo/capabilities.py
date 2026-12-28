"""What a flavour must be granted where it runs (the vocabulary is arkitekt-spec's).

Kabinet stores and shows capabilities; the deployer grants them. So a kind kabinet does not
know is kept too: only the deployer has to know it, and it refuses what it cannot grant.
"""

import json

from pydantic import BaseModel, ConfigDict, Field

#: The first arkitekt-spec with every kind an approval speaks of (`internet` came last). A
#: release written by an older one that names none says nothing, rather than "none".
STATED_SINCE = (14, 14)


class CapabilityModel(BaseModel):
    """One capability, of any kind: the keys of all of them, each read where its kind has it."""

    kind: str
    name: str
    description: str | None = None
    required: bool = True
    target: str | None = None
    read_only: bool | None = Field(default=None, alias="readOnly")
    device_class: str | None = Field(default=None, alias="class")
    cap: str | None = None
    min: int | None = None
    hosts: list[str] = Field(default_factory=list)

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


def fingerprint(stored: dict) -> str:
    """What is agreed to when a capability is: all of it but the words that explain it."""
    return json.dumps(
        {k: v for k, v in stored.items() if k != "description"}, sort_keys=True
    )

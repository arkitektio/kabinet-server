"""Which release a running one can be updated to, and what that one asks for besides."""

import re
from dataclasses import dataclass
from typing import cast

from bridge import models
from bridge.approvals import (
    release_capabilities,
    release_requirements,
    release_settings,
)
from bridge.repo.capabilities import fingerprint


@dataclass
class Update:
    """A newer release, and what it asks for that the one before it did not."""

    release: models.Release
    scopes: list[str]
    requirements: list[dict]
    settings: list[dict]
    capabilities: list[dict]


def version_key(version: str) -> tuple[tuple[int, ...], bool] | None:
    """What orders releases by version, a pre-release before its release; None if it is no version."""
    match = re.fullmatch(r"v?(\d+(?:\.\d+)*)([-+].*|[a-z].*)?", version)
    if match is None:
        return None
    rest = match[2] or ""
    numbers = tuple(int(part) for part in match[1].split("."))
    while numbers and numbers[-1] == 0:  # 1.2 is 1.2.0
        numbers = numbers[:-1]
    return numbers, not rest or rest.startswith("+")


def newer_release(release: models.Release) -> models.Release | None:
    """The app's newest installable release if it is newer than ``release``.

    On a channel that is the channel's latest build. Otherwise it goes by version and not by
    date (one scan stores many at once), and pre-releases are left out.
    """
    others = models.Release.objects.filter(
        app=release.app, channel=release.channel, flavours__isnull=False
    ).distinct()
    if release.channel is not None:
        return (
            others.filter(released_at__gt=release.released_at)
            .order_by("-released_at")
            .first()
        )
    running = version_key(str(release.version))
    if running is None:
        return None
    newer = [
        (key, other)
        for other in others.exclude(pk=release.pk)
        if (key := version_key(other.version)) is not None and key[1] and key > running
    ]
    return max(newer, key=lambda found: found[0])[1] if newer else None


def _scopes(release: models.Release) -> list[str]:
    return cast("list[str]", release.scopes or [])


def update_of(release: models.Release) -> Update | None:
    newer = newer_release(release)
    if newer is None:
        return None
    services = {r.get("service") for r in release_requirements(release)}
    settings = {
        (s.get("key"), s.get("kind"), bool(s.get("secret")))
        for s in release_settings(release)
    }
    granted = {fingerprint(c) for c in release_capabilities(release) or []}
    return Update(
        release=newer,
        scopes=sorted(set(_scopes(newer)) - set(_scopes(release))),
        requirements=[
            r for r in release_requirements(newer) if r.get("service") not in services
        ],
        settings=[
            s
            for s in release_settings(newer)
            if (s.get("key"), s.get("kind"), bool(s.get("secret"))) not in settings
        ],
        capabilities=[
            c
            for c in release_capabilities(newer) or []
            if fingerprint(c) not in granted
        ],
    )

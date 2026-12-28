"""``Release.update``: what a running app can move to, and what that asks for besides."""

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext

from bridge import models
from tests.utils import execute

UPDATE = """
    query ($id: ID!) {
        release(id: $id) {
            update { release { version } scopes requirements { service } settings { key } capabilities { kind name } asksForMore }
        }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_update_is_the_highest_version_and_names_what_it_adds(
    authenticated_context: HttpContext, flavour_id: str
) -> None:
    def _publish() -> tuple[int, int]:
        flavour = models.Flavour.objects.select_related("release", "image").get(
            id=flavour_id
        )
        running = flavour.release
        running.version = "1.9.0"
        running.save()

        def release(version: str, channel: str | None = None) -> models.Release:
            made = models.Release.objects.create(
                app=running.app, version=version, scopes=running.scopes, channel=channel
            )
            models.Flavour.objects.create(
                release=made,
                name="vanilla",
                image=flavour.image,
                requirements=flavour.requirements,
            )
            return made

        # Stored as one scan does, sorted by tag: the newest is not the last one.
        newest = release("1.10.0")
        release("1.2.0")
        release("2.0.0-rc.1")
        release("main-abc", channel="main")
        return running.pk, newest.pk

    running, newest = await sync_to_async(_publish)()

    update = (await execute(UPDATE, authenticated_context, {"id": str(running)}))[
        "release"
    ]["update"]
    assert update == {
        "release": {"version": "1.10.0"},
        "scopes": [],
        "requirements": [],
        "settings": [],
        "capabilities": [],
        "asksForMore": False,
    }

    def _ask_for_more() -> None:
        release = models.Release.objects.get(id=newest)
        release.scopes = [*release.scopes, "write:everything"]
        release.save()
        flavour = release.flavours.get()
        flavour.requirements = [{"key": "new", "service": "live.arkitekt.new"}]
        flavour.inspection = {"settings": [{"key": "token", "secret": True}]}
        flavour.capabilities = [{"kind": "internet", "name": "models", "hosts": []}]
        flavour.save()

    await sync_to_async(_ask_for_more)()
    update = (await execute(UPDATE, authenticated_context, {"id": str(running)}))[
        "release"
    ]["update"]
    assert update["scopes"] == ["write:everything"] and update["asksForMore"]
    assert [r["service"] for r in update["requirements"]] == ["live.arkitekt.new"]
    assert [s["key"] for s in update["settings"]] == ["token"]
    assert update["capabilities"] == [{"kind": "internet", "name": "models"}]

    assert (await execute(UPDATE, authenticated_context, {"id": str(newest)}))[
        "release"
    ]["update"] is None

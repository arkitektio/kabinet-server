"""A backend is a deployer on a device, whichever release of it runs."""

from types import SimpleNamespace
from typing import cast

import pytest
from asgiref.sync import sync_to_async
from authentikate.models import App, Client, Device, Release
from kante.context import HttpContext
from kante.types import Info

from bridge import models
from bridge.utils import afind_declared_backend, aget_backend_for_info
from tests.test_pods import DECLARE_BACKEND
from tests.utils import execute


class _Info:
    """What the resolvers read of an ``Info``: who calls, and as which client."""

    def __init__(self, context: HttpContext, client: Client) -> None:
        self.context = SimpleNamespace(
            request=SimpleNamespace(
                user=context.request.user,
                organization=context.request.organization,
                client=client,
            )
        )


def _info(context: HttpContext, client: Client) -> Info:
    return cast("Info", _Info(context, client))


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_new_release_of_the_deployer_keeps_its_backend(
    authenticated_context: HttpContext,
) -> None:
    """lok gives a release a client id of its own; the pods must not go with the old one."""
    request = authenticated_context.request

    @sync_to_async
    def client(client_id: str, version: str, device: str) -> Client:
        app, _ = App._default_manager.get_or_create(identifier="plugin_engine")
        release, _ = Release._default_manager.get_or_create(app=app, version=version)
        row, _ = Device._default_manager.get_or_create(device_id=device)
        return Client._default_manager.create(
            client_id=client_id, release=release, device=row
        )

    old, new = await client("old", "1.0", "host"), await client("new", "2.0", "host")
    elsewhere = await client("elsewhere", "2.0", "other-host")

    # Declared before instance ids: found by its name, once.
    backend = await models.Backend.objects.acreate(
        user=request.user,
        organization=request.organization,
        client=old,
        name="Docker on lab",
        kind="docker",
    )

    async def found(as_client: Client, instance_id: str) -> int | None:
        row = await afind_declared_backend(
            _info(authenticated_context, as_client), "Docker on lab", instance_id
        )
        return row and row.pk

    assert await found(new, "lab") == backend.pk
    backend.client, backend.instance_id = new, "lab"
    await backend.asave()

    assert await found(old, "lab") == backend.pk
    assert await found(new, "another") is None
    assert await found(elsewhere, "lab") is None

    mine = await aget_backend_for_info(_info(authenticated_context, new))
    assert mine.pk == backend.pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_lookup_makes_no_backend(authenticated_context: HttpContext) -> None:
    """An empty backend would tell the deployer that every container is an orphan."""
    with pytest.raises(Exception, match="declare it first"):
        await execute(
            'query { myPodAt(localId: "x") { id } }', authenticated_context, {}
        )
    assert not await models.Backend.objects.aexists()

    declare = {"input": {"name": "n", "kind": "docker", "instanceId": "lab"}}
    first = await execute(DECLARE_BACKEND, authenticated_context, declare)
    again = await execute(DECLARE_BACKEND, authenticated_context, declare)
    assert first["declareBackend"]["id"] == again["declareBackend"]["id"]

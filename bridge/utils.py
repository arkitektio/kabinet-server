from typing import cast

from django.db.models import Q, QuerySet
from graphql import GraphQLError
from kante.types import Info

from bridge import models


def _own_backends(info: Info) -> QuerySet:
    """The caller's backends, the last declared first."""
    return models.Backend.objects.filter(
        user=info.context.request.user,
        organization=info.context.request.organization,
    ).order_by("-last_heartbeat", "-pk")


async def aget_backend_for_info(info: Info) -> models.Backend:
    """The backend the calling client declared.

    Never made here: a deployer reads "no such pod" off a backend as leave to remove a
    container, which an empty one made by the lookup would say of all of them.
    """
    backend = (
        await _own_backends(info).filter(client=info.context.request.client).afirst()
    )
    if backend is None:
        raise GraphQLError("This client has no backend: declare it first.")
    return cast("models.Backend", backend)


async def afind_declared_backend(
    info: Info, name: str, instance_id: str | None
) -> models.Backend | None:
    """The backend a declaration is about, if there is one.

    With an ``instance_id`` that is the same app's on the same device, whichever release
    declared it: lok gives every release a client id of its own. One from before instance
    ids is known by its name.
    """
    client = info.context.request.client
    own = _own_backends(info)
    if instance_id is None:
        return cast("models.Backend | None", await own.filter(client=client).afirst())

    own = own.filter(
        Q(client=client)
        | Q(
            client__device__client=client,
            client__release__app__releases__clients=client,
        )
    )
    return cast(
        "models.Backend | None",
        await own.filter(instance_id=instance_id).afirst()
        or await own.filter(instance_id=None, name=name).afirst(),
    )

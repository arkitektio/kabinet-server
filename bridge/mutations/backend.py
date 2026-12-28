import strawberry
from asgiref.sync import sync_to_async
from authentikate.strawberry.directives import has_org_role
from graphql import GraphQLError
from kante.types import Info

from bridge import inputs, models, types
from bridge.scoping import aget_for_org
from bridge.utils import afind_declared_backend
from kabinet_server.contract import ADMIN
from kabinet_server.service import service


async def declare_backend(
    info: Info, input: inputs.DeclareBackendInput
) -> types.Backend:
    """Declare (register or update) the caller's backend. Declaring it again is its heartbeat."""
    parsed = input.to_pydantic()

    request = info.context.request
    declared: dict[str, object] = {
        "client": request.client,
        "name": parsed.name,
        "kind": parsed.kind,
    }
    if parsed.instance_id is not None:
        declared["instance_id"] = parsed.instance_id

    backend = await afind_declared_backend(info, parsed.name, parsed.instance_id)
    if backend is None:
        return await models.Backend.objects.acreate(
            user=request.user, organization=request.organization, **declared
        )

    declared_kind = backend.kind != parsed.kind
    for field, value in declared.items():
        setattr(backend, field, value)
    await backend.asave()

    if declared_kind:
        await sync_to_async(_restore_placed)(backend)

    return backend


def _restore_placed(backend: models.Backend) -> None:
    """Store the new ``@kabinet/backend_kind`` of what runs on the backend: a save of the backend saves none of them."""
    service.restore(models.Deployment.objects.filter(backend=backend))
    service.restore(models.Pod.objects.filter(backend=backend))


async def delete_backend(info: Info, id: strawberry.ID) -> strawberry.ID:
    """Delete a backend: only the user who runs it, or a Kabinet admin."""
    backend = await aget_for_org(models.Backend, info, id=id)
    if backend.user_id != info.context.request.user.id and not has_org_role(
        info, ADMIN
    ):
        raise GraphQLError("Only the backend's owner or a Kabinet admin may delete it.")
    await backend.adelete()

    return id

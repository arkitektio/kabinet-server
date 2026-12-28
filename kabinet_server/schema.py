from typing import Any

import strawberry
import strawberry_django
from arkitekt_service.collaborations import graphql as collaboration_types
from arkitekt_service.graphql import (
    CollaborationGate,
    TelemetryExtension,
    annotate_schema,
)
from authentikate.strawberry import AuthExtension, AuthSubscribeExtension
from authentikate.strawberry.extension import AuthentikateExtension
from django.db.models import Model
from kante.types import Info
from kante.unions import unionElementOf
from koherent.strawberry.extension import KoherentExtension
from strawberry.schema.config import StrawberryConfig
from strawberry_django.optimizer import DjangoOptimizerExtension

from bridge import mutations, queries, scoping, subscriptions, types
from bridge.repo.types import selector_types
from bridge.scalars import scalar_map as bscalar_map
from embeddings.strawberry import scalar_map as escalar_map
from kabinet_server.contract import APPROVER, DEPLOYER
from kabinet_server.logs import QuietErrorsSchema
from kabinet_server.service import SHAREABLE
from kabinet_server.service import service as kabinet_service
from rekuest_core.constants import input_union_types, interface_types
from rekuest_core.scalars import scalar_map as rscalar_map


def field(scope: str = "kabinet_read", guests: bool = False, **kwargs: Any) -> Any:  # noqa: ANN401 - as strawberry_django.field: the value of `x: T = field()`
    """A field an app needs ``scope`` for (``kabinet_read``, unless it says otherwise).

    ``guests`` opens a field that hands out no models to guests of the organization: its resolver
    reads only what is in their collaborations. The gate closes every other such field to them."""
    return strawberry_django.field(
        extensions=[AuthExtension(scopes=[scope], allow_scoped=guests)], **kwargs
    )


def _shareable(model: type[Model], id: object, info: Info) -> Model:
    """The object a full member puts in a collaboration: an app, a release, a flavour, an action or a
    repository of the organization. Deployments, pods and catalogs are never shared."""
    if model not in SHAREABLE:
        raise ValueError(f"{model.__name__} is never shared")
    return scoping.get_for_org(model, info, id=id)


#: The collaborations of kabinet's apps, which a guest of the organization is granted.
collaboration_api = collaboration_types.resolvers(fetch=_shareable)


def mutation(
    scope: str = "kabinet_deploy", roles: list[str] | None = None, **kwargs: Any
) -> Any:  # noqa: ANN401 - as strawberry_django.mutation: the value of `x: T = mutation()`
    """A write: an app needs ``scope`` for it, a member one of ``roles`` (``kabinet_deployer`` unless it
    says otherwise; ``kabinet_admin`` holds every role)."""
    return strawberry_django.mutation(
        extensions=[AuthExtension(scopes=[scope], any_role_of=roles or [DEPLOYER])],
        **kwargs,
    )


def subscription(**kwargs: Any) -> Any:  # noqa: ANN401 - as strawberry.subscription: the value of `x: T = subscription()`
    """A subscription: what it streams is read, so an app needs ``kabinet_read`` for it."""
    return strawberry.subscription(
        extensions=[AuthSubscribeExtension(scopes=["kabinet_read"])], **kwargs
    )


@strawberry.type
class Query:
    """The root query type"""

    app: types.App = field(
        resolver=queries.app, description="Return a single app by its ID."
    )
    github_repo: types.GithubRepo = field(
        resolver=queries.github_repo,
        description="Return a single tracked GitHub repository by its ID.",
    )
    catalogs: list[types.Catalog] = field(
        resolver=queries.catalogs_list,
        description="List the organization's catalogs (curated lists of repositories, e.g. arkitekt.live's): the ones the hub's config names and the ones it added, reading again the ones not read for a while.",
    )
    catalog: types.Catalog = field(
        resolver=queries.catalog,
        description="Return a single catalog by its ID, read again first when it was not read for a while.",
    )
    catalog_entry: types.CatalogEntry = field(
        resolver=queries.catalog_entry,
        description="Return a single catalog entry by its ID.",
    )
    catalog_entries: list[types.CatalogEntry] = field(
        description="List the repositories the organization's catalogs list, as they were last read. `catalogs` adds the config's catalogs and reads stale ones again."
    )
    oci_repo: types.OciRepo = field(
        resolver=queries.oci_repo,
        description="Return a single imported OCI repository by its ID.",
    )
    definition: types.Definition = field(
        resolver=queries.definition,
        description="Return a single action definition by its ID.",
    )
    release: types.Release = field(
        resolver=queries.release, description="Return a single app release by its ID."
    )
    resource: types.Resource = field(
        resolver=queries.resource,
        description="Return a single backend resource by its ID.",
    )
    flavour: types.Flavour = field(
        resolver=queries.flavour,
        description="Return a single flavour (a buildable variant of a release) by its ID.",
    )
    flavour_blok: types.FlavourBlok | None = field(
        guests=True,
        resolver=queries.flavour_blok,
        description="Return a single blok a flavour's app brings by its ID (`<flavour id>:<key>`), or null when there is none.",
    )
    repo_blok: types.RepoBlok = field(
        resolver=queries.repo_blok,
        description="Return a single blok a repository publishes by its ID.",
    )
    deployment: types.Deployment = field(
        resolver=queries.deployment, description="Return a single deployment by its ID."
    )
    backend: types.Backend = field(
        resolver=queries.backend, description="Return a single backend by its ID."
    )
    pod: types.Pod = field(
        resolver=queries.pod, description="Return a single pod by its ID."
    )
    pod_for_agent = field(
        resolver=queries.pod_for_agent,
        description="Return the pod that a given agent (client) is running for a deployment.",
    )
    me: types.User = field(
        resolver=queries.me, description="Return the currently authenticated user."
    )
    flavours: list[types.Flavour] = field(
        description="List all flavours visible to the current organization."
    )
    apps: list[types.App] = field(
        description="List all apps visible to the current organization."
    )
    app_store_totals: types.AppStoreTotals = field(
        resolver=queries.app_store_totals,
        description="The store's totals over every app `filters` keeps (as `apps` takes them): apps, actions, flavours, running deployments, and how many apps require each service.",
    )
    releases: list[types.Release] = field(
        description="List all app releases visible to the current organization."
    )
    resources: list[types.Resource] = field(
        description="List all backend resources visible to the current organization."
    )
    deployments: list[types.Deployment] = field(
        description="List all deployments visible to the current organization."
    )
    github_repos: list[types.GithubRepo] = field(
        description="List all tracked GitHub repositories visible to the current organization."
    )
    oci_repos: list[types.OciRepo] = field(
        description="List all imported OCI repositories visible to the current organization."
    )
    repo_bloks: list[types.RepoBlok] = field(
        description="List the bloks the tracked GitHub repositories publish on their own, visible to the current organization."
    )
    definitions: list[types.Definition] = field(
        description="List all action definitions visible to the current organization."
    )
    pods: list[types.Pod] = field(
        description="List all pods visible to the current organization."
    )

    backends: list[types.Backend] = field(
        description="List all backends visible to the current organization."
    )
    release_approvals: list[types.ReleaseApproval] = field(
        description="List all release approvals of the current organization."
    )
    release_approval: types.ReleaseApproval = field(
        resolver=queries.release_approval,
        description="Return a single release approval by its ID.",
    )

    my_pod_at = field(
        resolver=queries.my_pod_at,
        description="Let a backend discover one of its own pods by local identifier.",
    )

    collaborations: list[collaboration_types.Collaboration] = field(
        resolver=collaboration_api.collaborations,
        description="List the organization's collaborations that hold something of kabinet (a guest: the collaborations granted to them)",
    )
    collaboration: collaboration_types.Collaboration = field(
        resolver=collaboration_api.collaboration,
        description="Get a single collaboration by its key (lok's): what was put in it here",
    )
    collaborations_stats: collaboration_types.CollaborationStats = field(
        resolver=collaboration_api.collaborations_stats,
        description="Count the collaborations `collaborations` lists, and the objects in them",
    )

    # Stats
    github_repo_stats: types.GithubRepoStats = field(
        resolver=types.GithubRepoStatsResolver,
        description="Stats about github repos",
    )


@strawberry.type
class Mutation:
    """The root mutation type"""

    scan_repo: types.GithubRepo = mutation(
        scope="kabinet_repos",
        resolver=mutations.scan_repo,
        description="Scan a tracked GitHub repository for app manifests and update its flavours.",
    )
    rescan_repos: list[types.GithubRepo] = mutation(
        scope="kabinet_repos",
        resolver=mutations.rescan_repos,
        description="Rescan every tracked repository for new or updated releases: the GitHub repositories (their app manifests and bloks) and the imported OCI repositories.",
    )

    import_repo: types.OciRepo = mutation(
        scope="kabinet_repos",
        resolver=mutations.import_repo,
        description="Import an OCI repository that carries an app's releases (e.g. ghcr.io/org/app), or read an imported one again.",
    )

    import_catalog_entry: types.CatalogEntry = mutation(
        scope="kabinet_repos",
        resolver=mutations.import_catalog_entry,
        description="Import the repository a catalog entry names into the organization: an OCI entry as `importRepo`, a GitHub entry as `createGithubRepo`.",
    )
    create_catalog: types.Catalog = mutation(
        scope="kabinet_repos",
        resolver=mutations.create_catalog,
        description="Add a catalog (a curated list of repositories, JSON or YAML at a URL) to the organization and read it, or read an added one again. A URL that is not a readable catalog is refused.",
    )
    delete_catalog: strawberry.ID = mutation(
        scope="kabinet_repos",
        resolver=mutations.delete_catalog,
        description="Remove a catalog the organization added, with its entries; what was imported from it stays. A catalog the hub's config names cannot be removed.",
    )
    refresh_catalog: types.Catalog = mutation(
        scope="kabinet_repos",
        resolver=mutations.refresh_catalog,
        description="Read a catalog again now, however recently it was read.",
    )

    create_app_image = mutation(
        scope="kabinet_repos",
        resolver=mutations.create_app_image,
        description="Register a built app image, creating its release and flavour as needed.",
    )

    create_github_repo: types.GithubRepo = mutation(
        scope="kabinet_repos",
        resolver=mutations.create_github_repo,
        description="Start tracking a new GitHub repository so it can be scanned for apps.",
    )
    create_deployment: types.Deployment = mutation(
        resolver=mutations.create_deployment,
        description="Schedule a flavour onto a backend, creating a new deployment.",
    )
    update_deployment: types.Deployment = mutation(
        resolver=mutations.update_deployment,
        description="Update the status of an existing deployment.",
    )
    create_pod: types.Pod = mutation(
        resolver=mutations.create_pod,
        description="Register a running pod for a deployment on a backend.",
    )
    update_pod: types.Pod = mutation(
        resolver=mutations.update_pod,
        description="Update the status of an existing pod.",
    )
    dump_logs: types.LogDump = mutation(
        resolver=mutations.dump_logs,
        description="Attach a captured log dump to a pod.",
    )
    declare_backend: types.Backend = mutation(
        resolver=mutations.declare_backend,
        description="Declare (register or update) your backend. Declaring it again is its heartbeat.",
    )
    declare_resource: types.Resource = mutation(
        resolver=mutations.declare_resource,
        description="Declare (register or update) a resource on one of your backends.",
    )

    delete_pod: strawberry.ID = mutation(
        resolver=mutations.delete_pod,
        description="Delete a pod and return its ID.",
    )
    delete_backend = mutation(
        resolver=mutations.delete_backend,
        description="Delete a backend and return its ID.",
    )

    # --- Collaborations ----------------------------------------------------
    add_to_collaboration = mutation(
        scope="kabinet_share",
        resolver=collaboration_api.add_to_collaboration,
        description="Put an app, an action definition or a repository in a collaboration (lok's, by its key), with what it needs to be seen: an app brings its releases and flavours, their images and the actions they provide. Deployments, pods, approvals and catalogs are never shared. The collaboration's row here is made the first time something is put in",
    )
    add_many_to_collaboration = mutation(
        scope="kabinet_share",
        resolver=collaboration_api.add_many_to_collaboration,
        description="Put several objects in a collaboration (by its key) at once, a whole before its parts, each with what it needs to be seen: all of them, or none",
    )
    share_workflow = mutation(
        scope="kabinet_share",
        resolver=collaboration_api.share_workflow,
        description="Put what a workflow (its root task) created in kabinet in a collaboration, as it is now: what it makes later is not. A release, flavour or action made for an app made before the workflow, and not shared, is left out and reported; `dryRun` only says what would be put in",
    )
    remove_from_collaboration = mutation(
        scope="kabinet_share",
        resolver=collaboration_api.remove_from_collaboration,
        description="Take an object out of a collaboration, with what it brought that nothing else there needs",
    )
    delete_collaboration = mutation(
        scope="kabinet_share",
        resolver=collaboration_api.delete_collaboration,
        description="Take everything kabinet put in a collaboration (by its key) out of it: whoever was granted it sees nothing of it here any more. lok's collaboration, and its grants, stay",
    )
    approve_release: types.ReleaseApproval = mutation(
        scope="kabinet_approve",
        roles=[APPROVER],
        resolver=mutations.approve_release,
        description="Record a standing approval of a release (backed by a lok mandate) so deployers may install it.",
    )
    revoke_approval: types.ReleaseApproval = mutation(
        scope="kabinet_approve",
        roles=[APPROVER],
        resolver=mutations.revoke_approval,
        description="Withdraw a release approval.",
    )


@strawberry.type
class Subscription:
    """The root subscription type"""

    # Both fields used to be declared as `messages.PodUpdateMessage` while the resolvers
    # built `PodEvent`, a type that was in no schema at all -- so even once the resolvers
    # could stream, nothing they produced would serialize. `PodUpdateMessage` was never
    # constructed anywhere and is gone; `PodEvent` is the shape the publisher actually
    # has, since a delete leaves nothing but an ID behind.
    pod: subscriptions.PodEvent = subscription(
        resolver=subscriptions.pod,
        description="Subscribe to lifecycle events for a single pod.",
    )
    pods: subscriptions.PodEvent = subscription(
        resolver=subscriptions.pods,
        description="Subscribe to lifecycle events for every pod visible to the current organization, or only those of one resource or backend.",
    )


class Schema(QuietErrorsSchema, strawberry.Schema):
    """strawberry.Schema, logging expected resolver errors as one line and bugs with a traceback (see logs.py)."""


schema = Schema(
    query=Query,
    mutation=Mutation,
    subscription=Subscription,
    schema_directives=[unionElementOf],
    extensions=[
        TelemetryExtension,
        AuthentikateExtension,
        # A guest of the organization is handed only what is in their collaborations.
        CollaborationGate,
        KoherentExtension,
        DjangoOptimizerExtension,
    ],
    types=[
        types.Selector,
        types.CudaSelector,
        types.CPUSelector,
        types.RocmSelector,
        types.RAMSelector,
        types.LabelSelector,
        types.OneApiSelector,
    ]
    + interface_types
    + input_union_types
    + selector_types,
    config=StrawberryConfig(scalar_map={**rscalar_map, **bscalar_map, **escalar_map}),
)
annotate_schema(schema, kabinet_service)

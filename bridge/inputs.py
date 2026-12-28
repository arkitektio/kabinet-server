import datetime

import strawberry
from pydantic import BaseModel, Field
from strawberry.experimental import pydantic

from bridge import enums, scalars
from rekuest_core.inputs import models as rmodels
from rekuest_core.inputs import types as rtypes
from rekuest_core.scalars import ActionHash

from .enums import PodStatus


class ScanRepoInputModel(BaseModel):
    """Input for scanning a tracked GitHub repository."""

    id: str = Field(description="The ID of the GitHub repository to scan.")


@pydantic.input(
    ScanRepoInputModel,
    description="Input for scanning a tracked GitHub repository for app manifests.",
)
class ScanRepoInput:
    """Input for scanning a tracked GitHub repository."""

    id: str


class ImportRepoInputModel(BaseModel):
    """Input for importing an OCI repository that carries an app's releases."""

    reference: str = Field(
        description="The repository, e.g. 'ghcr.io/org/app'. No tag, no digest."
    )
    channels: list[str] | None = Field(
        default=None,
        description="The channels to follow besides the releases, e.g. ['main']. Omit to keep what is followed.",
    )


@pydantic.input(
    ImportRepoInputModel,
    description="Input for importing an OCI repository, or reading an imported one again.",
)
class ImportRepoInput:
    """Input for importing an OCI repository that carries an app's releases."""

    reference: str
    channels: list[str] | None = None


class CreateCatalogInputModel(BaseModel):
    """Input for adding a catalog to the organization."""

    url: str = Field(
        description="Where the catalog file (JSON or YAML) is read from, an http(s) URL."
    )


@pydantic.input(
    CreateCatalogInputModel,
    description="Input for adding a catalog to the organization, or reading an added one again.",
)
class CreateCatalogInput:
    """Input for adding a catalog to the organization."""

    url: str


class DeleteCatalogInputModel(BaseModel):
    """Input for removing a catalog from the organization."""

    id: str = Field(description="The ID of the catalog to remove.")


@pydantic.input(
    DeleteCatalogInputModel,
    description="Input for removing a catalog the organization added.",
)
class DeleteCatalogInput:
    """Input for removing a catalog from the organization."""

    id: str


class RefreshCatalogInputModel(BaseModel):
    """Input for reading a catalog again."""

    id: str = Field(description="The ID of the catalog to read.")


@pydantic.input(
    RefreshCatalogInputModel, description="Input for reading a catalog again now."
)
class RefreshCatalogInput:
    """Input for reading a catalog again."""

    id: str


class ImportCatalogEntryInputModel(BaseModel):
    """Input for importing the repository a catalog entry names."""

    id: str = Field(description="The ID of the catalog entry.")
    channels: list[str] | None = Field(
        default=None,
        description="For an OCI entry, the channels to follow besides the releases. Omit for the ones the catalog gives.",
    )


@pydantic.input(
    ImportCatalogEntryInputModel,
    description="Input for importing the repository a catalog entry names into the organization.",
)
class ImportCatalogEntryInput:
    """Input for importing the repository a catalog entry names."""

    id: str
    channels: list[str] | None = None


class CreateGithubRepoInputModel(BaseModel):
    """Input for tracking a new GitHub repository."""

    name: str | None = Field(
        default=None, description="An optional human-readable name for the repository."
    )
    user: str | None = Field(
        default=None,
        description="The GitHub owner (user or organization) of the repository.",
    )
    branch: str | None = Field(
        default=None, description="The branch to scan for app manifests."
    )
    repo: str | None = Field(default=None, description="The repository name on GitHub.")
    identifier: str | None = Field(
        default=None,
        description="An optional identifier (e.g. 'user/repo') used to derive the other fields.",
    )
    auto_scan: bool = Field(
        default=True,
        description="Whether to scan the repository immediately after adding it.",
    )


@pydantic.input(
    CreateGithubRepoInputModel,
    description="Input for tracking a new GitHub repository.",
)
class CreateGithubRepoInput:
    """Input for tracking a new GitHub repository."""

    name: str | None = None
    user: str | None = None
    branch: str | None = None
    repo: str | None = None
    identifier: str | None = None
    auto_scan: bool | None = True


class PullFlavourInputModel(BaseModel):
    """Input for pulling a flavour's image."""

    id: str = Field(description="The ID of the flavour to pull.")


@pydantic.input(
    PullFlavourInputModel,
    description="Input for pulling (downloading) a flavour's Docker image.",
)
class PullFlavourInput:
    """Input for pulling a flavour's image."""

    id: strawberry.ID


class CreateSetupInputModel(BaseModel):
    """Input for creating a deployment setup for a release."""

    release: str = Field(description="The ID of the release to set up.")
    flavour: str | None = Field(
        default=None,
        description="An optional specific flavour to use; otherwise one is matched automatically.",
    )
    fakts_url: str | None = Field(
        default="lok:80",
        description="The Fakts endpoint the app should connect to for configuration.",
    )
    fakts_token: str | None = Field(
        default=None, description="The Fakts token the app should use to authenticate."
    )
    command: str | None = Field(
        default="arkitekt prod run", description="The command used to start the app."
    )
    auto_pull: bool = Field(
        default=True, description="Whether to pull the image as part of the setup."
    )


@pydantic.input(
    CreateSetupInputModel,
    description="Input for creating a deployment setup for a release.",
)
class CreateSetupInput:
    """Input for creating a deployment setup for a release."""

    release: strawberry.ID
    flavour: strawberry.ID | None = None
    fakts_url: str | None = None
    fakts_token: str | None = None
    command: str | None = "arkitekt prod run"
    auto_pull: bool | None = True


class DeploySetupInputModel(BaseModel):
    """Input for deploying a previously created setup."""

    setup: str = Field(description="The ID of the setup to deploy.")


@pydantic.input(
    DeploySetupInputModel, description="Input for deploying a previously created setup."
)
class DeploySetupInput:
    """Input for deploying a previously created setup."""

    setup: strawberry.ID


class CreatePodInputModel(BaseModel):
    deployment: strawberry.ID = Field(
        description="The ID of the deployment this pod is an instance of."
    )
    local_id: strawberry.ID = Field(
        description="The identifier of the pod as known to the backend."
    )
    resource: strawberry.ID | None = Field(
        default=None, description="The resource this pod is scheduled onto, if any."
    )
    client_id: str | None = Field(
        default=None,
        description="The OAuth2 client ID this pod authenticates as, if any.",
    )


@pydantic.input(
    CreatePodInputModel,
    description="Input for registering a running pod for a deployment.",
)
class CreatePodInput:
    """Input for registering a running pod for a deployment."""

    deployment: strawberry.ID
    local_id: strawberry.ID
    resource: strawberry.ID | None = None
    client_id: str | None = None


class UpdatePodInputModel(BaseModel):
    """Input for updating a pod's status."""

    pod: strawberry.ID | None = Field(
        default=None,
        description="The ID of the pod to update; required unless 'local_id' is given.",
    )
    local_id: strawberry.ID | None = Field(
        default=None, description="The backend-local identifier of the pod to update."
    )
    status: str = Field(description="The new status of the pod.")


@pydantic.input(UpdatePodInputModel, description="Input for updating a pod's status.")
class UpdatePodInput:
    """Input for updating a pod's status."""

    pod: strawberry.ID | None = None
    local_id: strawberry.ID | None = None
    status: PodStatus


class CreateDeploymentInputModel(BaseModel):
    """Input for creating a deployment."""

    local_id: str = Field(
        description="The identifier of the deployment as known to the backend."
    )
    flavour: str = Field(description="The ID of the flavour to deploy.")
    approval: str = Field(
        description="The release approval this deployment is made under."
    )
    last_pulled: datetime.datetime | None = Field(
        default=None, description="When the flavour's image was last pulled, if known."
    )
    secret_params: dict[str, str] | None = Field(
        default=None,
        description="Secret parameters passed to the deployment (e.g. credentials).",
    )


@pydantic.input(
    CreateDeploymentInputModel,
    description="Input for creating a deployment of a flavour on a backend.",
)
class CreateDeploymentInput:
    """Input for creating a deployment."""

    local_id: strawberry.ID
    flavour: strawberry.ID
    approval: strawberry.ID
    last_pulled: datetime.datetime | None = None
    secret_params: scalars.UntypedParams | None = None


class UpdateDeploymentInputModel(BaseModel):
    """Input for updating a deployment's status."""

    deployment: strawberry.ID = Field(description="The ID of the deployment to update.")
    status: str = Field(description="The new status of the deployment.")


@pydantic.input(
    UpdateDeploymentInputModel, description="Input for updating a deployment's status."
)
class UpdateDeploymentInput:
    """Input for updating a deployment's status."""

    deployment: strawberry.ID
    status: PodStatus


class DumpLogsInputModel(BaseModel):
    """Input for attaching a log dump to a pod."""

    pod: str = Field(description="The ID of the pod the logs belong to.")
    logs: str = Field(description="The captured log output to store.")


@pydantic.input(
    DumpLogsInputModel, description="Input for attaching a log dump to a pod."
)
class DumpLogsInput:
    """Input for attaching a log dump to a pod."""

    pod: strawberry.ID
    logs: str


class DeclareBackendInputModel(BaseModel):
    """Input for declaring (registering) a backend."""

    name: str = Field(description="The human-readable name of the backend.")
    kind: str = Field(description="The kind of backend (its runtime type).")
    instance_id: str | None = Field(
        default=None,
        description="What tells this installation of the app from others on its device. With it, a new release of the app keeps the backend.",
    )


@pydantic.input(
    DeclareBackendInputModel,
    description="Input for declaring (registering or updating) a backend.",
)
class DeclareBackendInput:
    """Input for declaring (registering) a backend."""

    name: str
    kind: str
    instance_id: str | None = None


class QualifierInputModel(BaseModel):
    """A qualifier that describes some property of the action"""

    key: str = Field(description="The key of the qualifier.")
    value: str = Field(description="The value of the qualifier.")


class DeclareResourceInputModel(BaseModel):
    """Input for declaring a resource on a backend."""

    backend: str = Field(
        description="The ID of the backend to declare the resource on."
    )
    name: str | None = Field(
        default=None, description="An optional human-readable name for the resource."
    )
    local_id: str = Field(
        description="The identifier of the resource as known to the backend."
    )
    qualifiers: list[QualifierInputModel] | None = Field(
        default=None,
        description="Free-form key/value qualifiers describing the resource.",
    )


@pydantic.input(
    QualifierInputModel,
    description="A qualifier that describes some property of the action",
)
class QualifierInput:
    """A qualifier that describes some property of the action"""

    key: str
    value: str


@pydantic.input(
    DeclareResourceInputModel,
    description="Input for declaring (registering or updating) a resource on a backend.",
)
class DeclareResourceInput:
    """Input for declaring a resource on a backend."""

    backend: strawberry.ID
    local_id: str
    name: str | None = None
    qualifiers: list[QualifierInput] | None = None


class PortDemandInputModel(BaseModel):
    """A demand on the ports (args or returns) of an action."""

    kind: enums.DemandKind = Field(
        description="The kind of the demand. You can ask for args or returns"
    )
    matches: list[rmodels.PortMatchInputModel] | None = Field(
        default=None, description="The matches of the demand. "
    )
    force_length: int | None = Field(
        default=None,
        description="Require that the action has a specific number of ports. This is used to identify the demand in the system.",
    )
    force_non_nullable_length: int | None = Field(
        default=None,
        description="Require that the action has a specific number of non-nullable ports. This is used to identify the demand in the system.",
    )
    force_structure_length: int | None = Field(
        default=None,
        description="Require that the action has a specific number of structure ports. This is used to identify the demand in the system.",
    )


@pydantic.input(
    PortDemandInputModel,
    description="A demand on the ports (args or returns) of an action.",
)
class PortDemandInput:
    kind: enums.DemandKind
    matches: list[rtypes.PortMatchInput] | None = None
    force_length: int | None = None
    force_non_nullable_length: int | None = None
    force_structure_length: int | None = None


class DeletePodInputModel(BaseModel):
    """Input for deleting a pod."""

    id: str = Field(description="The ID of the pod to delete.")


@pydantic.input(DeletePodInputModel, description="Input for deleting a pod.")
class DeletePodInput:
    id: strawberry.ID


class ActionDemandInputModel(BaseModel):
    """The input for creating an action demand."""

    key: str | None = Field(
        default=None,
        description="The key of the action. This is used to identify the action in the system.",
    )
    hash: str | None = Field(
        default=None,
        description="The hash of the action. This is used to identify the action in the system.",
    )
    name: str | None = Field(
        default=None,
        description="The name of the action. This is used to identify the action in the system.",
    )
    description: str | None = Field(
        default=None,
        description="The description of the action. This can described the action and its purpose.",
    )
    arg_matches: list[rmodels.PortMatchInputModel] | None = Field(
        default=None,
        description="The demands for the action args and returns. This is used to identify the demand in the system.",
    )
    return_matches: list[rmodels.PortMatchInputModel] | None = Field(
        default=None,
        description="The demands for the action args and returns. This is used to identify the demand in the system.",
    )
    protocols: list[str] | None = Field(
        default=None,
        description="The protocols that the action has to implement. This is used to identify the demand in the system.",
    )
    force_arg_length: int | None = Field(
        default=None,
        description="Require that the action has a specific number of args. This is used to identify the demand in the system.",
    )
    force_return_length: int | None = Field(
        default=None,
        description="Require that the action has a specific number of returns. This is used to identify the demand in the system.",
    )


@pydantic.input(
    ActionDemandInputModel, description="The input for creating an action demand."
)
class ActionDemandInput:
    key: str | None = None
    hash: ActionHash | None = None
    name: str | None = None
    description: str | None = None
    arg_matches: list[rtypes.PortMatchInput] | None = None
    return_matches: list[rtypes.PortMatchInput] | None = None
    protocols: list[strawberry.ID] | None = None
    force_arg_length: int | None = None
    force_return_length: int | None = None


class SchemaDemandInputModel(BaseModel):
    """The input for creating a schema (state) demand."""

    key: str | None = Field(
        default=None,
        description="The key of the state. This is used to identify the state in the system.",
    )
    hash: str | None = Field(default=None, description="The hash of the state.")
    matches: list[rmodels.PortMatchInputModel] | None = Field(
        default=None,
        description="The demands for the action args and returns. This is used to identify the demand in the system.",
    )
    protocols: list[str] | None = Field(
        default=None,
        description="The protocols that the action has to implement. This is used to identify the demand in the system.",
    )


@pydantic.input(
    SchemaDemandInputModel,
    description="The input for creating a schema (state) demand.",
)
class SchemaDemandInput:
    key: str | None = None
    hash: ActionHash | None = None
    matches: list[rtypes.PortMatchInput] | None = None
    protocols: list[strawberry.ID] | None = None


class ApproveReleaseInputModel(BaseModel):
    """Input for recording a standing approval of a release."""

    release: str = Field(description="The release to approve.")
    mandate: str = Field(
        description="The lok agent mandate (createMandate) that lets the deployer issue mandate keys that run this release as you."
    )
    agent: str = Field(description="Identifier of the deployer app the mandate names.")
    digest: str = Field(
        description="The release's approvalDigest you reviewed; refused if the release changed since."
    )
    backends: list[str] | None = Field(
        default=None,
        description="Backends allowed to deploy under this approval. Omit for any.",
    )


@pydantic.input(
    ApproveReleaseInputModel,
    description="Record that you pre-authorized a release (via a lok mandate) so deployers may install it.",
)
class ApproveReleaseInput:
    release: strawberry.ID
    mandate: strawberry.ID
    agent: str
    digest: str
    backends: list[strawberry.ID] | None = None


class RevokeApprovalInputModel(BaseModel):
    id: str


@pydantic.input(
    RevokeApprovalInputModel,
    description="Withdraw a release approval. Revoke the lok mandate as well to stop running pods.",
)
class RevokeApprovalInput:
    id: strawberry.ID

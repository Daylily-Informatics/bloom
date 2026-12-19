# Bloom

Bloom records the identity, location and history of laboratory containers and their contents. Operators can search for a record, move a container between authorized locations and inspect the resulting lineage. The browser and automated clients use the same service APIs.

## Where does each record come from?

```mermaid
flowchart LR
    UI[Browser] --> API[Bloom API]
    Client[Authorized service] --> API
    API --> Grant[Verified identity and native tenant grant]
    Grant --> Store[TapDB objects, lineage and receipts]
    Store --> View[Labware view and history]
    API --> Files[Dewey file revisions]
    API --> Labels[Configured print provider]
```

## Start with a configured installation

Use Python 3.12 or newer. The [package metadata](pyproject.toml) pins the TapDB, Cognito and CLI dependencies. Follow [setup and configuration](docs/how-tos.md) to activate the checkout, supply the required absolute paths and select an identity provider. The deployment owner supplies its own configuration, authorized registries, tenant assignments and staff domains. A public source repository gives no access to a deployment.

For an authorized read, start with `GET /api/v1/auth/me` and `GET /api/v1/labware/catalog`. A catalog entry supplies the template coordinates used by the instances endpoint. Use the complete identifier returned by Bloom at `GET /api/v1/labware/objects/{euid}` to inspect the object and revision. The [API reference](docs/apis.md) describes permissions and operation receipts.

## Client compatibility

Bloom 18.0.0 uses the native TapDB application model. Deployments moving from [Bloom 10.1.4](https://github.com/Daylily-Informatics/bloom/tree/10.1.4) need to update clients using retired object, graph and workflow routes. The [architecture](docs/architecture.md) and [retired route table](docs/gui.md#retired-ui-and-helper-routes) explain the boundary. Database migration, deployment and credential enrollment are separate operator actions.

| Integration | Contract |
| --- | --- |
| Browser and broker | Register the service as `bloom` with the exact HTTPS `/auth/daylily/callback` URL. Direct Cognito uses `/auth/callback`. |
| Administrator appointments and Atlas staff | Use an operation-bound `X-DAYLILY-Delegation` approval. Atlas delegation requires the verified `daylily:internal-user` claim. Native grants remain tenant-scoped. |
| Dewey and Ekman | Scoped service requests identify Bloom with `X-DAYLILY-Service-ID: bloom`. [Revision readers](docs/sequence-transfers.md) distinguish the ordinary instrument credential from the dedicated testing grant. |
| Tenant DAG readers | Use `X-DAYLILY-Tenant-ID` where the [native DAG reader](docs/native-auth.md#explicit-tenant-reads) requires explicit selection. |
| Printing | [Provider status](bloom_lims/docs/printer_config.md) distinguishes acceptance from external dispatch. |

## Reference

- [Native identity and permissions](docs/native-auth.md) and [database lifecycle](docs/database-lifecycle.md)
- [Browser workspace](docs/gui.md), [labware model](docs/labware-api.md) and [lab actions](docs/lab_actions.md)
- [Layout and playback](docs/labware_layout.md), [shared allocations](docs/pooling-claims.md) and [workflow evidence](docs/workflow-evidence.md)

## Source and license

The [project license](LICENSE) is unchanged. Package metadata now references the same file. Deployment-specific configuration, historical data exports and retired examples are excluded.

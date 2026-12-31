# dsp-core

> [!IMPORTANT]
> This repository is one module of the **DSP (Data Sharing Platform)**, part of the RER ecosystem. Full project documentation lives in **[dsp-docs](https://github.com/Rural-Environmental-Registry/dsp-docs)**. The information below covers this module only, and only briefly.
>
> **[Go to the DSP documentation](https://rural-environmental-registry.github.io/dsp-docs)**

## Where this module fits in the DSP

```mermaid
flowchart LR
  browser["BROWSER<br/>Public map consultation."]
  gw["GATEWAY<br/>nginx · single HTTP entry.<br/>/dsp/ · /dsp-backend/ · GeoServers."]

  srcDb[("YOUR DATABASE<br/>Your organization's DB to migrate from.<br/>Source for the DSP.")]
  jobMig["JOB-DATA-MIGRATION<br/>Spring Batch ETL.<br/>source → dsp-db + geoserver-db."]
  jobGeo["JOB-GEO-FILE-GENERATION<br/>Pre-generates download files."]

  dspDb[("DSP DB<br/>Operational: business + bbox/centroid.")]
  gsDb[("GEOSERVER DB<br/>Full geometry dsp.*<br/>Read by both GeoServers.")]
  objStor[("OBJECT STORAGE<br/>SeaweedFS S3.<br/>")]

  be["DSP BACKEND<br/>REST API and business rules."]
  fe["DSP FRONTEND<br/>Web platform UI.<br/>Consultation, maps, sharing."]

  gsEx["GEOSERVER-EXHIBITION<br/>Publishes layers for viewing.<br/>WMS/WFS map service."]
  gsDl["GEOSERVER-DOWNLOAD<br/>WFS for download export.<br/>Used by the backend."]

  subgraph thisRepo ["This repository"]
    core["CORE<br/>CONFIG · SETUP · START.<br/>Prepares DBs and orchestrates modules."]
  end

  browser --> gw
  gw -->|/dsp/| fe
  gw -->|/dsp-backend/| be
  gw -->|/geoserver-exhibition/| gsEx

  jobMig -->|read| srcDb
  jobMig -->|"business + bbox/centroid"| dspDb
  jobMig -->|"full geom"| gsDb
  core -.config/schema/build.-> jobMig
  core -.-> jobGeo
  core -.-> dspDb
  core -.-> gsDb
  core -.-> objStor
  core -.-> gw
  core -.-> be
  core -.-> fe
  core -.-> gsEx
  core -.-> gsDl

  dspDb --> be
  gsDb --> gsEx
  gsDb --> gsDl
  gsDb --> jobGeo
  jobGeo -->|"pre-generated CSV"| objStor
  be -->|WFS downloads| gsDl
  be -->|CSV when available| objStor

  classDef plain fill:#ffffff,color:#334155,stroke:#cbd5e1,stroke-width:1px
  classDef here fill:#fef08a,color:#713f12,stroke:#ca8a04,stroke-width:2px

  class browser,gw,srcDb,jobMig,jobGeo,dspDb,gsDb,objStor,be,fe,gsEx,gsDl plain
  class core here

  style thisRepo fill:#fef9c3,stroke:#ca8a04,stroke-width:2px,color:#713f12
```

## Reference measurement (1M properties)

Simulated Brazil load: time and disk per stage — [measurement-1m-properties.md](measurement-1m-properties.md).

## Purpose

Operational entry point of the DSP. It prepares databases, GeoServer, the nginx gateway and adopter configuration, and orchestrates the other modules via Docker Compose.

## Responsibilities

- Prepare databases, GeoServers, the gateway and object storage
- Generate adopter configuration (`./config.sh`)
- Orchestrate setup and startup of the other DSP modules (`./setup.sh`, `./start.sh`)

## Technologies

Docker Compose, Bash, Python 3.

## Promotion and deploy flow

Each item is marked **in use** or **in rollout** (not working yet, tracked by the pilot plan).

Structure:

- GitHub Actions in the build workflow pinned by commit SHA, and Dependabot (`github-actions`) keeping them up to date: **in use**. See [`docker-build.yaml`](.github/workflows/docker-build.yaml) and [`dependabot.yml`](.github/dependabot.yml).
- Reusable workflows hosted by this repository and called by the DSP service repositories (pinned by SHA): [`verificacao-promocao.yml`](.github/workflows/verificacao-promocao.yml) (`Verificacao_Promocao`) is **in use** as a reusable workflow, and its call by the service repositories is **in rollout** (pending tasks 1.2 and 2.3); `fluxo-central-deploy.yml` is **in rollout**. The sibling check [`check-irmaos-dsp.yml`](.github/workflows/check-irmaos-dsp.yml) (`Check_Irmaos_DSP`, read-only, `workflow_call` with the outputs `aprovado`, `pendentes` and `motivo`) is available and **in use** as a reusable workflow. The promotion check runs the same `rerdeploy.irmaos_dsp` module directly as a job step (rule R6, only in this repository), not as a nested workflow call.
- Python package `scripts/rerdeploy/`: the modules `kustomize_images` (line-based edit of the `images:` block of a `kustomization.yaml`), `pr_infra` (branch, title, body and plan of the infrastructure pull request), `sanitizar` (masks private keys, tokens, `10.x.x.x` IPs and internal hosts in reports and comments), `retry` (one build retry per commit for transient failures, and API calls with 5, 15 and 45 second backoff) and `infra_config` (read-only access, with the automation GitHub App token, to the image mapping and the authorized-logins list kept in the private infrastructure repository) are **in use** as modules, covered by unit tests in `tests/unit/`. The `build_result` module and its schema (`scripts/rerdeploy/schema/build-result.schema.json`), which build and validate `build-result.json` (the 9 image digests and the 4 sibling SHAs), are **in use** as a module, and recording it in the build (`docker-build.yaml`) is **in use** too (published as artifact `build-result` on `release/dev` builds; the first real build on `release/dev` confirms it). The `promocao` module (rules R1 to R9 of the promotion check, the single PR comment, and the approve, merge and dismiss actions of the GitHub App) is **in use** as a module, covered by unit tests. The `status` module (status vocabulary `SUCESSO`, `FALHA` and `NAO_VERIFICADO`, aggregation of the stages, and the execution report with its schema `scripts/rerdeploy/schema/relatorio-execucao.schema.json`) is **in use** as a module, covered by unit tests; the reports are written on the operator's workstation by the Kiro skill, never in this repository. Reading the infrastructure configuration from the other workflows is **in rollout**, as are the remaining modules.
- Test workflow [`testes.yml`](.github/workflows/testes.yml) (pytest, actionlint, and zizmor failing only on actions not pinned by a full commit SHA, configured in [`zizmor.yml`](.github/zizmor.yml)): **in use**, runs on every pull request.
- The [`config/manifesto.yaml`](config/manifesto.yaml) manifest (minimal version, validated by [`schema/manifesto.schema.json`](schema/manifesto.schema.json)): **in use** as a file, read by the promotion check. The remaining fields are **in rollout**.

Process:

- Changes go to `develop` first; promotion is a pull request from `develop` to `release/dev`: **in use** (manual).
- Automatic promotion check (`verificacao-promocao.yml`): the reusable workflow is **in use**; the calls from the service repositories are **in rollout**. It evaluates the promotion pull request with deterministic rules and posts a single comment with the result.
- Approval by author: a pull request opened by the DTP team is approved and merged by the automation GitHub App once the checks are green; a pull request opened by anyone else needs approval from a different person, who also merges: **in rollout**.
- Merge through the `app` route (GitHub App): **in rollout**. The image build in `docker-build.yaml` is **in use**.
- After the build, image tags are updated through a pull request to the infrastructure repository (private), only in the DEV image list: **in rollout**.
- No branch protection rule is changed by this flow; the rules are applied by the workflows and checks: **in use**.

## License

[GNU General Public License v3.0](LICENSE)

<small><strong>Copyright © 2026 Government of Brazil — Ministry of Management and Innovation in Public Services</strong></small>

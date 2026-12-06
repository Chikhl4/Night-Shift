# Night Shift: design and acceptance plan

Phase 1 of the AI Infrastructure & Security individual project.

The design is deliberately small: one HTTPS API, one database, one worker. The same three parts run in Docker Compose on my laptop and on AWS (ECS Fargate + RDS). Diagrams are written in Mermaid so they render directly on GitHub.

Supplied data is in [`synthetic-data/`](synthetic-data/). Extra acceptance inputs and a small script that prints the expected report for any fixture are in [`acceptance/`](acceptance/).

---

## 1. Objective, scope and assumptions

### Objective

Every night, each maintenance team submits batches of vibration readings. The system validates each batch, applies alert rule v1 (`vibration_mm_s >= 8.0` is `alert`, anything lower is `normal`) and publishes one report per batch. In the morning a reviewer reads the alerts and signs the report off. Later, an auditor can see what happened to any batch.

### Who needs the report, and by when

| Who | Needs | Deadline (assumption) |
| --- | --- | --- |
| Night operator of each team | To know the batch was accepted and the report is published, or why it failed | Before the end of their shift (report within 15 minutes of submitting) |
| Morning reviewer | All reports of the night, with alert IDs | Every report published by 06:00, review starts 07:00 |
| Auditor | History of one batch: attempts, rejections, publication, sign-off | Any time during the retention period |

### What counts as a valid batch

A batch is identified by the pair **(team_id, batch_id)**. Two teams may use the same `batch_id` (for example `multi-5`), so `batch_id` alone is never a key.

A batch is valid only if **all** of these are true. The worker checks the whole batch before it labels anything:

- `team_id` and `batch_id` are present, non-empty strings, and `team_id` matches the team of the person submitting it.
- `readings` is a non-empty array (the design load is 1,000 readings; I accept up to 10,000).
- Every reading has a `reading_id` that is unique inside the batch.
- Every `vibration_mm_s` is a number (not a string, not `null`, not a boolean) and is `>= 0`.

If any row breaks a rule, the whole batch is rejected with a diagnostic that lists each problem. Nothing is half-published.

### What counts as a complete result

A report is complete when it contains all of the following, and it is published as a single database write:

```json
{
  "team_id": "team-1",
  "batch_id": "shift-01",
  "rule_version": "v1",
  "artifact_version": "nightshift-worker:1.0.0@sha256:<image digest>",
  "counts": { "normal": 1, "alert": 2 },
  "alert_reading_ids": ["r2", "r3"],
  "reading_count": 3,
  "input_sha256": "<hash of the submitted batch>",
  "published_at": "2026-12-04T22:14:03Z"
}
```

I chose plain JSON with explicit counts and a sorted list of alert IDs because an operator can check it by eye: `normal + alert = reading_count`, and every ID in the list is a reading whose value is 8.0 or more. For the acceptance example (r1 7.9, r2 8.0, r3 8.1) the operator sees `normal: 1`, `alert: 2`, `["r2", "r3"]`.

### Retention

| Data | Kept for | Why |
| --- | --- | --- |
| Raw submitted batch (original JSON + SHA-256) | 90 days | Needed to reprocess or to settle a dispute shortly after the shift |
| Reports and acknowledgements | 1 year | Maintenance history |
| Audit events | 2 years | Longer than reports, so a disputed sign-off can still be traced |

### Local versus AWS, and who operates each part

| Part | Runs locally (Docker Compose) | What I would check on AWS | Operated by |
| --- | --- | --- | --- |
| HTTPS entry | Nginx with a certificate from my own local CA | Application Load Balancer with an ACM certificate | Platform team (me, for this project) |
| API | `api` container | ECS Fargate service in private subnets | Platform team |
| Worker | `worker` container | ECS Fargate service, restart and replacement behaviour | Platform team; runs unattended |
| Database | `postgres:16` container with a named volume | RDS PostgreSQL, backups and Multi-AZ failover | Platform team |
| Raw batch storage | Folder on a named volume | S3 bucket with a lifecycle rule (90 days) | Platform team |
| Sign-in | Cognito emulator (Floci, as in Phase 2) | Amazon Cognito user pool and hosted sign-in | Security / identity admin creates users and groups |
| Submitting batches | — | — | Night operator of each team |
| Sign-off | — | — | Morning reviewer |

Out of scope: changing the rule, editing a published report, real-time streaming, and the client program that collects readings from machines.

---

## 2. Actions, roles and communication

### Roles

- **Night operator** (`operator`, one per team): sends their team's batches, tracks them, retries them.
- **Worker** (`worker`, a service account): validates, labels and publishes.
- **Reviewer** (`reviewer`): reads reports and alerts, signs off.
- **Auditor** (`auditor`): read-only access to reports, acknowledgements and audit events.

Each user belongs to one Cognito group (their role). Operators also carry a `custom:team_id` attribute, which becomes a claim in their token.

### Role–action matrix

✅ allowed, ❌ denied. The scope column says which teams/batches the permission covers.

| Action | Operator | Worker | Reviewer | Auditor | Scope of an "allowed" |
| --- | --- | --- | --- | --- | --- |
| A1 Submit batch | ✅ | ❌ | ❌ | ❌ | Operator: own team only (`team_id` in path must equal token claim) |
| A2 View batch status | ✅ | ✅ | ✅ | ✅ | Operator: own team. Worker, reviewer, auditor: all teams |
| A3 Retry batch | ✅ | ❌ | ❌ | ❌ | Operator: own team, only a batch in `failed` or stuck `processing` |
| A4 Process and publish report | ❌ | ✅ | ❌ | ❌ | Worker: any batch it has claimed from the queue |
| A5 Read report and alerts | ✅ | ❌ | ✅ | ✅ | Operator: own team. Reviewer, auditor: all teams |
| A6 Acknowledge (sign off) report | ❌ | ❌ | ✅ | ❌ | Reviewer: any published report, once |
| A7 Read audit trail | ❌ | ❌ | ❌ | ✅ | Auditor: all teams |

**Justified denial: an operator cannot acknowledge a report, not even their own team's.** The sign-off is the independent check on the night's work. If the person who sent the readings could also sign them off, a mistake or a hidden alert could pass without a second pair of eyes. Separating "submit" and "sign off" is the reason the reviewer role exists. The same idea is why the worker (which produces the report) cannot acknowledge it, and why the auditor stays read-only, so the evidence they inspect cannot be changed by them.

### Interfaces

All calls go to one base URL (`https://nightshift.localhost:8443` locally, `https://nightshift.example.com` on AWS) over HTTPS with a bearer access token. The worker does not take inbound calls. It talks to PostgreSQL directly.

| Action | Caller | Input | Receiving endpoint | Protocol | Response / completion signal | Caller waits for completion? |
| --- | --- | --- | --- | --- | --- | --- |
| A1 Submit | Operator's script or browser | Batch JSON (`team_id`, `batch_id`, `readings`) | `PUT /teams/{team_id}/batches/{batch_id}` | HTTPS (TLS 1.2+) :443/8443 | `202 Accepted` + status URL. `200` if the identical batch already has a report. `409` if the same key is sent with different content | **No.** It returns once the batch is stored and queued |
| A2 Status | Any role | team_id, batch_id | `GET /teams/{team_id}/batches/{batch_id}` | HTTPS | `200` with `queued`, `processing`, `published` or `failed` + diagnostic | Yes (short read) |
| A3 Retry | Operator | team_id, batch_id | `POST /teams/{team_id}/batches/{batch_id}/retry` | HTTPS | `202 Accepted`. `200` if already published (nothing to do) | **No.** Poll A2 |
| A4 Process | Worker | Next job from the `jobs` table (`SELECT … FOR UPDATE SKIP LOCKED`) | PostgreSQL | PostgreSQL protocol over TLS :5432 | Transaction commit: report row exists and batch status is `published` (or `failed` with diagnostic) | Worker waits for its own commit |
| A5 Read report | Operator, reviewer, auditor | team_id, batch_id | `GET /teams/{team_id}/batches/{batch_id}/report` | HTTPS | `200` report JSON, or `404` if not published yet | Yes |
| A6 Acknowledge | Reviewer | team_id, batch_id, optional comment | `POST /teams/{team_id}/batches/{batch_id}/report/ack` | HTTPS | `201 Created` the first time, `200` with the same ack on a repeat click | Yes |
| A7 Audit | Auditor | team_id, batch_id | `GET /teams/{team_id}/batches/{batch_id}/events` | HTTPS | `200` list of events in time order | Yes |

### Audit trail

Only the system writes audit events. The API writes them for requests (including denied ones) and the worker writes them for processing. No role has an endpoint to create, change or delete an event. The database user used by the services can only `INSERT` and `SELECT` on `audit_events`, so not even a bug can update old events.

Events recorded:

| Event | Written by | Outcome values |
| --- | --- | --- |
| `batch.submitted` | API | `accepted`, `duplicate`, `conflict`, `invalid_request` |
| `batch.retried` | API | `accepted`, `already_published` |
| `batch.processing_started` | Worker | `ok` |
| `batch.rejected` | Worker | `failed` (diagnostic summary) |
| `report.published` | Worker | `ok` |
| `report.acknowledged` | API | `created`, `already_acknowledged` |
| `access.denied` | API | `401` (no/invalid token) or `403` (wrong role/team) |

Each event has: `event_id`, `occurred_at` (UTC), `team_id`, `batch_id`, `report_id` (if any), `actor` (Cognito `sub` and username, or `worker`), `actor_role`, `action`, `outcome`, `detail` (short text, for example "duplicate reading_id r1") and `request_id`.

Never stored in events: passwords, tokens, cookies, authorization headers, and raw readings. The event points to the batch by key and to the stored input by its SHA-256 hash, so the original evidence can be found without copying it.

Events are kept **2 years**, then deleted by a nightly job. That job is the only thing allowed to delete, and it writes its own summary event.

---

## 3. Architecture design and diagrams

### Components in one picture

```mermaid
flowchart LR
  op[Night operator] -->|HTTPS 443| proxy[HTTPS entry<br/>Nginx / ALB]
  rv[Reviewer] -->|HTTPS 443| proxy
  au[Auditor] -->|HTTPS 443| proxy
  op & rv & au -.->|OIDC sign-in| idp[Cognito<br/>token issuer]
  proxy -->|HTTP 8000| api[API]
  api -->|SQL 5432| db[(PostgreSQL)]
  api -->|store raw batch| raw[(Raw batch store<br/>volume / S3)]
  worker[Worker] -->|SQL 5432| db
  worker -->|read raw batch| raw
  api -.->|JWKS keys| idp
```

### 3.1 Data flow and database design

**One reading's journey.** Reading `r2` (8.0) of `team-1 / shift-01`:

```mermaid
flowchart TD
  A[Operator PUTs batch team-1/shift-01] --> B{API: token valid and<br/>team claim = team-1?}
  B -- no --> X1[403 + access.denied event<br/>nothing stored]
  B -- yes --> C[Store raw JSON + SHA-256<br/>insert batch row status=queued<br/>insert job row<br/>one transaction]
  C --> D[202 Accepted]
  C --> E[Worker claims job<br/>status=processing]
  E --> F{Whole batch valid?<br/>ids unique, values numeric >= 0}
  F -- no --> X2[status=failed + diagnostic<br/>batch.rejected event<br/>no report]
  F -- yes --> G[Label every reading<br/>r2: 8.0 >= 8.0 → alert]
  G --> H[One transaction:<br/>insert report + report_alerts<br/>status=published<br/>report.published event]
  H --> I[Report visible to GET /report]
```

**What survives a worker restart.** Everything that matters is committed in PostgreSQL (on a named volume locally, on RDS on AWS) or in the raw store: the raw batch, its batch row, the job row, any published report, acks and events. The only thing lost is the worker's in-memory work on the batch it was holding. Because the report is written in one transaction, a crash leaves either no report or a full report, never half of one. The job row still says `processing` with an old `lease_until`, so after the lease expires (5 minutes) any worker picks it up again, or the operator presses retry.

**Data model.**

```mermaid
erDiagram
  TEAMS ||--o{ BATCHES : submits
  BATCHES ||--|{ READINGS : contains
  BATCHES ||--o| REPORTS : "has at most one (per rule version)"
  REPORTS ||--o{ REPORT_ALERTS : lists
  REPORTS ||--o| ACKNOWLEDGEMENTS : "signed off once"
  BATCHES ||--o{ AUDIT_EVENTS : "history of"
  BATCHES ||--o| JOBS : "queued as"

  TEAMS {
    text team_id PK
    text name
  }
  BATCHES {
    text team_id PK,FK
    text batch_id PK
    text status "queued|processing|published|failed"
    char64 input_sha256
    text raw_object_key
    int reading_count
    text diagnostic
    int attempts
    timestamptz submitted_at
    text submitted_by
  }
  READINGS {
    text team_id PK,FK
    text batch_id PK,FK
    text reading_id PK
    numeric vibration_mm_s "CHECK >= 0"
  }
  JOBS {
    text team_id PK,FK
    text batch_id PK,FK
    timestamptz lease_until
    text claimed_by
  }
  REPORTS {
    uuid report_id PK
    text team_id FK "UNIQUE(team_id,batch_id,rule_version)"
    text batch_id FK
    text rule_version
    text artifact_version
    int normal_count
    int alert_count
    timestamptz published_at
  }
  REPORT_ALERTS {
    uuid report_id PK,FK
    text reading_id PK
  }
  ACKNOWLEDGEMENTS {
    uuid report_id PK,FK "one ack per report"
    text reviewer_sub
    timestamptz acknowledged_at
    text comment
  }
  AUDIT_EVENTS {
    bigint event_id PK
    timestamptz occurred_at
    text team_id
    text batch_id
    uuid report_id
    text actor
    text actor_role
    text action
    text outcome
    text detail
    text request_id
  }
```

**Mapping to the store.** I use PostgreSQL (one database, one table per box above). It is the simplest store that gives me composite primary keys, unique constraints and multi-row transactions, which are exactly what "one result per batch" needs. The `jobs` table doubles as the queue, so there is no separate message broker to run. Raw batches are files (`raw/{team_id}/{batch_id}/{sha256}.json`) on a volume locally and objects in S3 on AWS.

**How a reader finds one team's report and history.**
- Report: `SELECT … FROM reports WHERE team_id = 'team-2' AND batch_id = 'multi-5' AND rule_version = 'v1'`, plus `report_alerts` by `report_id`. This uses the unique index, so it is one lookup.
- History: `SELECT … FROM audit_events WHERE team_id = 'team-2' AND batch_id = 'multi-5' ORDER BY occurred_at` (index on `(team_id, batch_id, occurred_at)`).
- Because every key includes `team_id`, team-2's `multi-5` can never be confused with team-3's `multi-5`.

**How keys and write rules keep a single result on retry.**
1. `batches` primary key `(team_id, batch_id)`: a second PUT with the **same** content (same SHA-256) does not create a new batch. The API answers with the existing status. A PUT with **different** content for the same key is refused with `409 Conflict` and an audit event, so the original evidence is never overwritten.
2. `reports` unique `(team_id, batch_id, rule_version)`: the worker publishes with `INSERT … ON CONFLICT DO NOTHING` inside the same transaction that sets `status = 'published'`. If a retried worker reaches the insert after another one already did, nothing new is written.
3. `acknowledgements` primary key `report_id`: a second click hits the key and the API returns the existing ack (`200`) instead of creating another.
4. `readings` primary key `(team_id, batch_id, reading_id)`: a duplicate `reading_id` cannot be stored, and it is also caught earlier by validation.

### 3.2 Processing sequence

**When does a report become visible?** Only when the worker's publish transaction commits. Before that, `GET /report` returns `404` and the status is `queued` or `processing`. There is no moment when a partial report can be read.

Successful run, and the step that repeats after an interruption:

```mermaid
sequenceDiagram
  autonumber
  participant O as Night operator
  participant A as API
  participant D as PostgreSQL
  participant S as Raw store
  participant W as Worker
  O->>A: PUT /teams/team-1/batches/shift-01 (Bearer token, JSON)
  A->>A: validate token, role=operator, team claim=team-1
  A->>S: write raw JSON (key includes SHA-256)
  A->>D: BEGIN, insert batch(queued) + job + audit batch.submitted, COMMIT
  A-->>O: 202 Accepted, Location: /teams/team-1/batches/shift-01
  W->>D: claim job (FOR UPDATE SKIP LOCKED), status=processing, lease 5 min
  W->>S: read raw JSON, check SHA-256
  W->>W: validate whole batch, apply rule v1
  Note over W: ⚡ Interruption here (worker killed)<br/>nothing published, job lease still held
  W--xD: (no commit)
  Note over D: lease expires, or operator calls POST …/retry (audit batch.retried)
  W->>D: claim the same job again (attempts = 2)
  W->>S: read raw JSON again
  W->>W: validate and label again (same input → same result)
  W->>D: BEGIN, insert report ON CONFLICT DO NOTHING + alerts, status=published, audit report.published, delete job, COMMIT
  O->>A: GET /teams/team-1/batches/shift-01/report
  A->>D: select report
  A-->>O: 200 {normal:1, alert:2, alert_reading_ids:[r2,r3]}
```

Steps 6–8 are the ones repeated after the interruption. Because the input is stored and the rule is deterministic, repeating them gives the same report.

### 3.3 Network flow and topology

**Network flow (local).** Batch submission and report lookup, with direction, protocol and port.

```mermaid
flowchart LR
  subgraph Laptop
    cli[Operator / reviewer<br/>curl or browser]
  end
  subgraph docker[Docker network nightshift-net]
    ng[nginx<br/>:443 inside]
    api[api<br/>:8000]
    db[(postgres<br/>:5432)]
    wk[worker<br/>no listening port]
  end
  idp[Floci Cognito<br/>127.0.0.1:14566]
  cli -->|1. PUT batch / GET report<br/>HTTPS TCP 8443 → 443| ng
  ng -->|2. HTTP TCP 8000| api
  api -->|3. SQL TCP 5432| db
  wk -->|4. SQL TCP 5432 poll + publish| db
  cli -->|0. OIDC sign-in HTTP 14566| idp
  api -->|JWKS fetch HTTP 4566| idp
  ng -->|response| cli
```

On AWS the same flow is: client → **HTTPS 443** → ALB → **HTTP 8000** → API task → **PostgreSQL TLS 5432** → RDS. The worker task opens **5432** to RDS and **HTTPS 443** to S3 through a VPC gateway endpoint. Both tasks reach Cognito's JWKS over **HTTPS 443** through the NAT gateway.

**Network topology.**

```mermaid
flowchart TB
  internet((Internet))
  subgraph local[Laptop - local design]
    host[Host loopback 127.0.0.1<br/>PUBLIC ENTRY: 8443]
    subgraph dn[Docker bridge nightshift-net 172.20.0.0/16]
      ng2[nginx]
      api2[api]
      wk2[worker]
      db2[(postgres)]
    end
    host -->|443| ng2
    ng2 -->|8000| api2
    api2 -->|5432| db2
    wk2 -->|5432| db2
  end
  subgraph aws[AWS VPC 10.0.0.0/16, eu-west-1, 2 AZs]
    igw[Internet gateway]
    subgraph pub[Public subnets 10.0.0.0/24, 10.0.1.0/24]
      alb[ALB :443<br/>PUBLIC ENTRY]
      nat[NAT gateway]
    end
    subgraph app[Private app subnets 10.0.10.0/24, 10.0.11.0/24]
      apit[API tasks :8000<br/>internal]
      wkt[Worker tasks]
    end
    subgraph data[Private data subnets 10.0.20.0/24, 10.0.21.0/24]
      rds[(RDS PostgreSQL :5432<br/>internal)]
    end
    s3ep[S3 gateway endpoint]
  end
  cognito[Cognito hosted sign-in<br/>AWS public endpoint]
  internet --> igw --> alb --> apit
  apit --> rds
  wkt --> rds
  wkt --> s3ep
  apit --> nat --> igw
  internet --> cognito
  subgraph k8s[Kubernetes alternative: pod network 10.42.0.0/16]
    ing[Ingress :443 PUBLIC]
    svc[Service api ClusterIP :80]
    p1[api pods]
    p2[worker pods]
  end
  ing --> svc --> p1
  p1 -->|5432 via node network| rds
  p2 -->|5432 via node network| rds
```

- Public entry points: `127.0.0.1:8443` locally (bound to loopback only), the ALB on 443 on AWS, the Ingress on Kubernetes, and the Cognito hosted sign-in.
- Internal only: API port 8000, PostgreSQL 5432, the worker (no port at all). Security groups only allow ALB → API on 8000 and API/worker → RDS on 5432.

### 3.4 Execution lifecycle

The worker is a long-running loop: claim one job, process it, commit, repeat. It keeps no state of its own.

```mermaid
stateDiagram-v2
  [*] --> Starting: container start
  Starting --> Idle: connected to DB
  Idle --> Working: claimed a job (lease 5 min)
  Working --> Idle: commit published or failed
  Working --> Gone: crash / kill / node lost
  Idle --> Stopping: SIGTERM
  Working --> Stopping: SIGTERM (finish current batch, max 30 s)
  Stopping --> [*]
  Gone --> [*]
  note right of Gone: restart policy or ECS / Deployment starts a replacement. Lease expires and the job is claimed again.
```

- **Start:** Compose (`restart: unless-stopped`) or ECS starts the container. It connects to the database and begins polling.
- **Finish:** after each commit it goes back to polling. On `SIGTERM` it finishes the current batch (or gives up after 30 s without committing).
- **Replaced:** a new container starts. It has no memory of the old one and does not need it.
- **State that survives:** raw batches, batch rows, jobs, reports, acknowledgements, audit events (all in PostgreSQL or the raw store). **State that is lost:** only the in-memory work on the current batch, which is redone.

**Local deployment (Docker Compose):** services `nginx`, `api` (2 replicas possible), `worker` (2 replicas), `postgres` with volume `pgdata`, and volume `raw`. Only `nginx` publishes a port (`127.0.0.1:8443:443`).

**Kubernetes equivalent (sketch):**

```yaml
# api: Deployment (2 replicas) + Service ClusterIP :80 -> 8000, behind an Ingress with TLS
# worker: Deployment (2 replicas), no Service, readiness = DB reachable
# postgres: use RDS (external Service) or a StatefulSet with a PersistentVolumeClaim
# secrets: DB password in a Secret, mounted as env; never in the image
apiVersion: apps/v1
kind: Deployment
metadata: { name: worker }
spec:
  replicas: 2
  selector: { matchLabels: { app: worker } }
  template:
    metadata: { labels: { app: worker } }
    spec:
      terminationGracePeriodSeconds: 30
      containers:
        - name: worker
          image: nightshift-worker:1.0.0
          envFrom: [ { secretRef: { name: nightshift-db } } ]
```

A killed worker Pod is replaced by the Deployment controller, exactly like ECS replaces a stopped task.

### 3.5 AWS services diagram

```mermaid
flowchart LR
  user[Operator / reviewer / auditor]
  cog[Amazon Cognito<br/>user pool + hosted sign-in]
  r53[Route 53]
  acm[ACM certificate]
  alb[Application Load Balancer]
  ecsapi[ECS Fargate: API]
  ecswk[ECS Fargate: worker]
  rds[(RDS PostgreSQL)]
  s3[(S3: raw batches)]
  ecr[ECR: images]
  cw[CloudWatch Logs + alarms]
  sm[Secrets Manager]
  user -->|1. sign in, get tokens OIDC code flow| cog
  user -->|2. DNS lookup| r53
  user -->|3. HTTPS PUT batch / GET report + Bearer token| alb
  acm -.->|TLS certificate| alb
  alb -->|4. HTTP forward| ecsapi
  ecsapi -->|5. GET JWKS, verify token| cog
  ecsapi -->|6. PutObject raw batch| s3
  ecsapi -->|7. INSERT batch, job, audit| rds
  ecswk -->|8. claim job, INSERT report| rds
  ecswk -->|9. GetObject raw batch| s3
  ecr -.->|pull image| ecsapi & ecswk
  sm -.->|DB password| ecsapi & ecswk
  ecsapi & ecswk -->|logs, metrics| cw
```

**⭐ Operation I would compare locally and on AWS:** step 8, *the worker publishes one report after a forced restart*. Locally: `docker kill worker` during processing, then check one report row. On AWS: stop the ECS worker task during processing, then check the same. I would compare time-to-recovery and that the report count stays 1.

**Where managed user accounts and hosted sign-in fit:** Amazon Cognito (step 1). Users, groups (operator, reviewer, auditor) and the `custom:team_id` attribute live in the user pool. The hosted sign-in page does the password check, so the API never sees a password.

One sentence per service:
- **Route 53:** gives the API a stable DNS name. Chosen because it integrates with ACM and the ALB.
- **ACM:** issues and renews the public TLS certificate for free. Chosen so I never handle the private key.
- **Application Load Balancer:** the only public entry, terminates HTTPS and spreads requests over API tasks. Chosen because it does path-based HTTP routing and health checks.
- **ECS Fargate (API and worker):** runs the same containers as my laptop without managing servers. Chosen over EKS because two small services do not justify a Kubernetes control plane.
- **RDS PostgreSQL:** the same database as locally, with backups and Multi-AZ. Chosen because the design relies on transactions and unique keys.
- **S3:** keeps the original batch JSON intact, with a 90-day lifecycle rule. Chosen because it is cheap, durable storage for evidence.
- **ECR:** stores the versioned worker and API images, which gives `artifact_version` a digest. Chosen because ECS pulls from it natively.
- **Secrets Manager:** holds the database password. Chosen so no secret is in an image or in Git.
- **CloudWatch:** collects logs and alarms when a batch stays in `processing` or `failed`. Chosen because ECS sends logs there by default.
- **Cognito:** managed users, groups and OIDC tokens. Chosen because it is the AWS-managed sign-in and matches the Phase 2 lab.

### 3.6 Security

**One protected call across trust boundaries:** a reviewer acknowledges a report.

```mermaid
sequenceDiagram
  autonumber
  participant B as Reviewer browser / curl<br/>(untrusted network)
  participant C as Cognito / Floci<br/>TOKEN ISSUER
  participant N as nginx https://nightshift.localhost:8443<br/>cert signed by Night Shift Local CA
  participant A as API<br/>ENFORCES PERMISSION
  participant D as PostgreSQL
  B->>C: OIDC authorization code flow + PKCE, username/password
  C-->>B: authorization code → exchanged for ID + access token (JWT)
  B->>N: TLS handshake: verify chain to trusted local CA, dates, hostname
  B->>N: POST /teams/team-2/batches/multi-5/report/ack, Authorization: Bearer <access token>
  Note over B,N: Trust boundary 1: Internet/loopback → HTTPS entry
  N->>A: forward over internal Docker network
  Note over N,A: Trust boundary 2: proxy → application
  A->>C: GET /{pool}/.well-known/jwks.json (cached)
  A->>A: verify signature, iss, client_id, token_use=access, exp
  A->>A: permission check: group reviewer may do A6 on any team
  A->>D: INSERT ack ON CONFLICT DO NOTHING + audit event
  Note over A,D: Trust boundary 3: application → data
  A-->>B: 201 Created (or 200 if already acknowledged)
```

Labelled pieces: **caller** = reviewer's browser/curl; **HTTPS endpoint** = `https://nightshift.localhost:8443`; **trusted CA** = "Night Shift Local CA" (my own); **token issuer** = Cognito user pool (Floci locally); **enforcer** = the API's authorization middleware.

**Server identity.** Local endpoint: `https://nightshift.localhost:8443`. I create my own CA with OpenSSL:

```bash
openssl req -x509 -new -nodes -newkey rsa:2048 -days 365 \
  -keyout ca.key -out ca.crt -subj "/CN=Night Shift Local CA"
openssl req -new -nodes -newkey rsa:2048 -keyout server.key -out server.csr \
  -subj "/CN=nightshift.localhost"
printf "subjectAltName=DNS:nightshift.localhost\nextendedKeyUsage=serverAuth\n" > san.ext
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -days 90 -out server.crt -extfile san.ext
```

The client (curl with `--cacert ca.crt`, or a browser after importing `ca.crt`) checks three things:
1. **Chain:** `server.crt` is signed by `ca.crt`, which is in its trust list. `openssl verify -CAfile ca.crt server.crt` → `OK`.
2. **Validity period:** today is between `notBefore` and `notAfter` (90 days for the server cert, 365 for the CA). `openssl x509 -in server.crt -noout -dates`.
3. **Hostname:** the requested name `nightshift.localhost` is in the certificate's Subject Alternative Name. Requesting `https://127.0.0.1:8443` instead fails, because the IP is not in the SAN.

Without `--cacert` (untrusted CA), curl stops with `SSL certificate problem: unable to get local issuer certificate` and no request reaches the API. `ca.key` and `server.key` stay out of Git.

**User identity and access.**
1. The user opens the app and is redirected to the Cognito hosted sign-in (`/oauth2/authorize`, `response_type=code`, scopes `openid email`, PKCE).
2. After the password check, Cognito redirects back with a one-time code. The client exchanges it at `/oauth2/token` for an ID token (who you are) and an access token (what the API accepts).
3. Each API call carries `Authorization: Bearer <access token>`.
4. **Where the token is validated:** the API's middleware, on every request, before any handler runs. It checks the signature with the pool's JWKS, `iss` = the pool URL, `client_id` = our app, `token_use` = `access`, and `exp` in the future. Any failure → `401` + `access.denied` event.
5. **Where permission is checked:** the same middleware, next step. It reads `cognito:groups` (role) and `custom:team_id`, then applies the role–action matrix from section 2. For operators, `team_id` in the URL must equal the claim. Failure → `403` + `access.denied` event.

---

## 4. Infrastructure under different loads

**Baseline:** API + worker containers + PostgreSQL (Compose locally, ECS Fargate + RDS on AWS).
**Alternative:** fully serverless: API Gateway + Lambda + SQS + DynamoDB.

**Why the baseline wins for this workload.** The design load is tiny: 100 batches × ~49 KB ≈ **4.9 MB per shift**, 100,000 readings, 8,026 of them alerts (measured with `acceptance/expected.py` on `08-multi-100000.json`). Labelling 1,000 numbers takes milliseconds. At peak, 10 batches arrive at once, which is 10 small HTTP requests. One worker could do the whole night in well under a minute. The baseline keeps all "one result" rules in plain SQL constraints and transactions, runs the same way on my laptop and AWS, and costs about the same as serverless at this size. Serverless would need DynamoDB conditional writes and SQS deduplication to get the same guarantees, and it is harder to reproduce locally. It wins only at very spiky, very large scale.

**Same time window (one 8-hour night), fixed batch size of 1,000 readings (~49 KB):**

| Batch requests per night | Readings | Data | Likely bottleneck | Resources needed |
| --- | --- | --- | --- | --- |
| 1 | 1,000 | 49 KB | None (TLS handshake + sign-in dominate) | Baseline: 1 API, 1 worker, smallest DB (db.t4g.micro) |
| A few (≈5) | 5,000 | 0.25 MB | None | Same |
| Tens (≈100, design load) | 100,000 | 4.9 MB | None. Peak of 10 at once is fine | Same, 2 workers for availability |
| Hundreds (≈500) | 500,000 | 25 MB | Still none. Watch DB connections | Same, 2 API + 2 workers |
| Thousands (≈5,000) | 5 M | 245 MB | DB writes of readings rows (5 M inserts) and connection count | Bigger DB (db.t4g.medium), connection pool (RDS Proxy), 4 workers, COPY for bulk insert |
| Millions (≈1,000,000) | 1 billion | 49 GB | Per-request API overhead, DB storage and insert rate (~35,000 rows/s) | Change design: upload batches straight to S3 (pre-signed URL), SQS queue, many workers or Lambda, store readings in S3/Parquet and only reports/acks/events in the DB |

**When I would change the infrastructure.**
- **Up to hundreds:** no change. Cost is roughly a small RDS instance + 2–4 tiny Fargate tasks + ALB, about **$60–90/month**.
- **Thousands:** scale up, not out: a bigger RDS class, RDS Proxy and more worker tasks. Same code. Roughly **$150–250/month**.
- **Millions:** this is the point where I would change the design: stop storing every reading row in PostgreSQL, move ingestion to S3 + SQS, and auto-scale workers. The change costs development time (new ingestion path, new tests) and roughly **$1,000+/month** in storage, requests and compute. I would only do it if the load really appears, because it adds parts to run.

(All figures are rough estimates for a design exercise, not quotes.)

---

## 5. Acceptance plan

Fixtures:
- [`acceptance/01-threshold.json`](acceptance/01-threshold.json): the brief's example (team-1, shift-01, r1 7.9, r2 8.0, r3 8.1).
- [`synthetic-data/04-multi-5.json`](synthetic-data/04-multi-5.json): five teams, shared batch ID `multi-5`, one reading each (the five-reading fixture).
- [`acceptance/02-malformed.json`](acceptance/02-malformed.json): duplicate ID, negative value, string value.
- [`synthetic-data/08-multi-100000.json`](synthetic-data/08-multi-100000.json): sizing only.

Expected reports can be regenerated with `python acceptance/expected.py <fixture>`.

Users for the tests: `op-team-1` and `op-team-2` (operators), `reviewer-1`, `auditor-1`. `$CA` = `ca.crt`, `$URL` = `https://nightshift.localhost:8443`.

### 5.1 Batch results

| # | Input | Action | Expected output | Evidence I would use to judge |
| --- | --- | --- | --- | --- |
| B1 | `01-threshold.json` as `op-team-1` | `PUT $URL/teams/team-1/batches/shift-01`, poll status, then `GET …/report` | `202`, then status `published`; report `counts {normal:1, alert:2}`, `alert_reading_ids ["r2","r3"]`, `rule_version v1`, `artifact_version` = worker image tag+digest | Report JSON. Check `1 + 2 = 3` readings and that 8.0 (exactly at the threshold) is an alert |
| B2 | `04-multi-5.json`, 5 batches | Submit all five **at the same time** (5 parallel `curl` jobs, each as its team's operator) | 5 reports, all `batch_id = multi-5`, one per team. team-2 alert `[r2]`, team-3 alert `[r3]`. team-1, 4, 5 have `alert: 0` | `SELECT team_id, alert_count FROM reports WHERE batch_id='multi-5'` → 5 rows, alerts only on team-2 and team-3. 5 `report.published` events |
| B3 | team-2's batch from `04-multi-5.json` again (identical) | Replay `PUT /teams/team-2/batches/multi-5` | `200` with the existing status. Still 5 reports. team-2 report unchanged (same `report_id`, `published_at`) | Count query still 5. `report_id` before = after. Event `batch.submitted outcome=duplicate` |
| B4 | team-2 `multi-5` with the value changed to 9.0 | `PUT` same key, different content | `409 Conflict`. Original report unchanged | Response code, unchanged report, event `outcome=conflict` |

### 5.2 Recovery

| # | Input | Action | Expected output | Evidence |
| --- | --- | --- | --- | --- |
| R1 | `01-threshold.json` as team-1 / `shift-03` | Make the worker sleep before publishing (test flag `PAUSE_BEFORE_PUBLISH=30`), submit, then `docker compose kill worker` while status is `processing` | Status stays `processing`. `GET …/report` → `404`. **No** report row | `SELECT count(*) FROM reports WHERE batch_id='shift-03'` → 0. No `report.published` event |
| R2 | same batch | `docker compose up -d worker` (a **new** container, so the worker is replaced), operator calls `POST …/retry` | `202`, then `published`. Exactly **one** report: normal 1, alert 2, `[r2, r3]`. `attempts = 2` | Count query → 1. Report matches B1. Events in order: submitted, processing_started, retried, processing_started, published |
| R3 | — | Retry again after success | `200 already_published`. Still 1 report | Count → 1. Event `batch.retried outcome=already_published` |
| R4 | — | `docker compose restart` of everything, then `GET …/report` | Same report still returned (data survived on the volume) | Same `report_id` and counts as before restart |
| R5 | `02-malformed.json` (team-1 / shift-02) | Submit as `op-team-1` | Status `failed` with diagnostic: `duplicate reading_id r1`, `r3: vibration_mm_s is negative`, `r4: vibration_mm_s is not a number`. `GET …/report` → `404` | Status JSON shows all three problems. 0 report rows. Event `batch.rejected` |

### 5.3 Access and audit

**Every role–action pair, with team scope.** Target batch: `team-2 / multi-5` (already published). "Own team" tests use `op-team-2`, "other team" tests use `op-team-1`. The worker is tested by trying to call the API with a worker token. It is expected to be denied because the worker has no API rights (it only uses the database).

| Action | op-team-2 (own team) | op-team-1 (other team) | Worker | Reviewer | Auditor |
| --- | --- | --- | --- | --- | --- |
| A1 Submit `PUT /teams/team-2/batches/x` | 202 | **403** | 403 | 403 | 403 |
| A2 Status `GET …/multi-5` | 200 | **403** | 200 (via DB) | 200 | 200 |
| A3 Retry `POST …/retry` | 200 already_published | **403** | 403 | 403 | 403 |
| A4 Publish (DB write) | not possible (no DB access) | not possible | ✅ by design (R2) | not possible | not possible |
| A5 Report `GET …/report` | 200 | **403** | 403 | 200 | 200 |
| A6 Ack `POST …/report/ack` | **403** | 403 | 403 | 201 | 403 |
| A7 Events `GET …/events` | 403 | 403 | 403 | 403 | 200 |

Each `403` must also create one `access.denied` event with the actor, action and team.

**Other access cases.**

| # | Input | Action | Expected | Evidence |
| --- | --- | --- | --- | --- |
| S1 Trusted TLS | `ca.crt` | `curl --cacert ca.crt $URL/health` | `200`, handshake OK | `curl -v` shows `SSL certificate verify ok` and `subjectAltName: host "nightshift.localhost" matched` |
| S2 Untrusted TLS | no CA, or a different CA | `curl $URL/health` | Fails before HTTP: `unable to get local issuer certificate`. Also `https://127.0.0.1:8443` fails the hostname check | curl error text and exit code 60. No line in API logs |
| S3 Missing token | — | `curl --cacert ca.crt -X POST $URL/teams/team-2/batches/multi-5/report/ack` with no `Authorization` | `401` | Response code + `access.denied outcome=401` event (actor `anonymous`) |
| S4 Denied, then authorised sign-off | `op-team-2` token, then `reviewer-1` token | POST ack as operator, then as reviewer | `403`, then `201` | One `access.denied` event, then one `report.acknowledged outcome=created` |
| S5 Repeated sign-off | `reviewer-1` token | POST ack a second time | `200` with the **same** ack (same time and reviewer). Still one row | `SELECT count(*) FROM acknowledgements WHERE report_id=…` → 1. Event `outcome=already_acknowledged` |

**What the auditor can see** (`GET /teams/team-2/batches/multi-5/events` as `auditor-1`): the submission (who, when, input SHA-256), the duplicate replay from B3, the rejected 409 attempt from B4, processing and publication by the worker (with `artifact_version`), the denied ack by the operator (S4), the successful ack by `reviewer-1`, and the repeat click (S5). The auditor can also fetch the report and the stored original batch by its hash to check it is unchanged. The auditor **cannot** see tokens, passwords or cookies (never stored), and cannot change anything.

---

## Checkpoint

| Date | Status |
| --- | --- |
| 2026-12-04 | All five sections, diagrams and acceptance plan drafted and committed. Expected results checked with `acceptance/expected.py` on the supplied fixtures (threshold example 1 normal / 2 alerts `[r2,r3]`; `multi-5` alerts only for team-2 and team-3; 100,000-reading fixture: 100 batches, 8,026 alerts). Next: Phase 2 lab run. |

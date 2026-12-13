**File Organiser — product and engineering investment plan**

**Implementation update, 12 December 2026.** See the [working demonstration, benchmark results, recovery tests and remaining release gates](evidence/README.md). The baseline and proposed targets below describe the original planning decision.

Prepared 6 December 2026. Repository baseline 4b7a9e7, on codex/desktop-workspace-upgrade. This is a proposed roadmap. Delivery dates, prices and numerical targets below are planning hypotheses. The existing source remains MIT licensed.

**1. The outcome to build toward**

Make File Organiser the workspace a small creative team uses to understand a project, approve its archive, verify each delivered copy, and retrieve it later. The core customer promise should become “Finish a project with a verified handoff and a clear record of what happened.”

Start with creative studios of roughly 2–20 people that repeatedly deliver large project folders across workstations and external drives. The working buyer hypothesis is a studio owner, post-production lead or operations manager. Their recurring job is project closeout. Validate how often it happens, who performs it and whether that person controls a budget.

A senior technology executive should be able to inspect four kinds of evidence together: a customer outcome, a technically credible failure demonstration, measured performance, and an economically plausible distribution model. Build a product that can supply those observations.

The proposed long-term opportunity is a common, permissioned execution layer for file workflows. Desktop users, scripts and eventually AI assistants could all request the same reviewable operations and receive the same verifiable results. Earn that expansion through the studio workflow first.

**2. What exists, and what the repository actually establishes**

| Area | Observed foundation | Next gap to close |
| --- | --- | --- |
| Desktop | Storage maps, cleanup advice, duplicate review, organisation previews and undo | Persistent projects and durable jobs shared across sessions |
| File operations | Fingerprints, preflight checks, per-folder locking, exception rollback and history | Recovery when the process dies during a multi-file operation |
| Comparison | CLI comparison by relative path and hashes | An operator-friendly verification workflow with coverage and error states |
| Storage Review Kit | Saved milestones, selected comparisons, notes, archive capacity plans and portable HTML reports | Connect plans to actual copies and restore observations |
| Privacy | Explicit exports, local file processing, aggregate snapshot format | A documented data inventory covering future indexes, diagnostic bundles and optional synchronization |
| Packaging | Cross-platform packaging workflow and checksum generation | Verified signed releases and clean-machine installation evidence |
| CI | Regular Python 3.11/3.12 jobs on Linux and JavaScript history tests | Routine Windows/macOS coverage, packaging smoke tests and crash fault injection |
| Commercial | Product pages, sample workflow and configurable checkout link | Customer research, tested purchase/delivery and evidence of repeat use |

The baseline has 148 Python tests and eight JavaScript tests, with successful CI on 4b7a9e7. The API returned no published GitHub Releases during this review. PR 7 remains an open draft. The kit checkout configuration is blank. These observations establish development progress. Revenue, conversion, customer retention and million-file performance require new evidence. [Current implementation and checks](https://github.com/Sebby1770/file-organiser/pull/7)

One engineering finding deserves early attention. In transaction.py, the current apply loop accumulates its runtime rollback information in memory and saves the completed history after operations finish. Caught exceptions invoke rollback. A hard process termination can bypass that handler. Build and test durable recovery before making broad crash-recovery claims. Existing history writes already use atomic replacement and fsync, which can inform the new design.

The aggregate storage snapshots deliberately omit paths and file identity. Keep that export contract. Exact file changes and transfer verification need a separate private inventory and manifest representation. Inferring exact changes from category totals would mislead users.

**3. Market reality and the advantage to validate**

| Existing offering | Relevant established capability | Implication for this product |
| --- | --- | --- |
| Hazel | Folder monitoring with rich conditions and actions | Rule builders alone offer limited differentiation |
| rclone | Copy operations and explicit source/destination checking | Reuse or benchmark proven transfer tooling where its semantics fit |
| LucidLink | Shared large-file workflows and integrations | Study the user's workflow alongside existing collaboration tools |
| Komprise | Data analysis, cost modelling, reporting and migration | Large-enterprise storage management already has substantial incumbents |

Those summaries describe published capabilities, not a head-to-head product test. The proposed differentiation is a hypothesis about the complete workflow: a small team can install the product, close out a project, recover from interruption, produce understandable verification evidence and retrieve files with little operator effort. Test that against their existing Finder/Explorer, scripts and storage tools. [Hazel documentation](https://www.noodlesoft.com/manual/hazel/hazel-basics/about-folders-rules/) [rclone copy](https://rclone.org/commands/rclone_copy/) [rclone check](https://rclone.org/commands/rclone_check/) [LucidLink](https://www.lucidlink.com/) [Komprise FAQ](https://www.komprise.com/resources/faqs/)

Choose one initial workflow and operating-system target from pilot demand. The default planning assumption is macOS, local folders and directly attached storage. File-system support must be explicit. Extend to Windows, network shares and cloud destinations as separately validated capabilities.

**4. The flagship customer journey**

A studio opens a finished campaign and sees the last scan, delivery milestones, archive copies, pending exceptions and verification dates. It chooses “Prepare archive”, selects the deliverables and target locations, reviews capacity and exclusions, and approves a concrete plan.

The transfer runs in the background with understandable progress. An unplugged drive creates a recoverable paused job. Reconnecting the correct drive resumes work after checking destination identity and the existing partial state. Completion requires the selected verification policy to finish.

The studio generates a handoff showing what was included, where verification took place, when it happened and what remained unreadable or excluded. Later it finds the project, selects a restore location and verifies the restored contents.

The product should expose distinct observed states: discovered, planned, copied, verified at a recorded time, and restored/tested at a recorded time. A report must also expose partial coverage, failed operations and stale verification. “Verified” needs a defined scope and timestamp.

Measure operator time separately from scan, transfer and hashing time. The studio can gain value while a large job runs unattended.

**5. Product workstreams and acceptance criteria**

| Workstream | Deliverable | Acceptance evidence |
| --- | --- | --- |
| Unified project workspace | Desktop project list, milestone timeline, remembered locations and one route into review reports | A user resumes a project after quitting and sees the correct history and outstanding job |
| File-level inventory | Private searchable index, scan generations and explicit added/removed/changed observations | Incremental results reconcile against a complete traversal on controlled fixtures |
| Verified archive jobs | Selectable source set, destination preflight, copy, independent verification and receipts | Every included file has a verified result or a visible unresolved state |
| Durable recovery | Persisted operation states, restart reconciliation and supported retry paths | Forced termination at each transition produces a recoverable and inspectable result |
| Restore workflow | Search an archive manifest, restore into a chosen empty location and verify | A consented pilot successfully retrieves a real project |
| Policy simulation | Versioned rules, candidate preview, reasons, exclusions and conflict resolution | A changed policy or changed source invalidates prior approval |
| Client deliverables | Shared report model for desktop and kit, consistent terminology and export preview | User-entered content is escaped and the selected export omits private fields by construction |
| Trusted distribution | Signed releases on declared supported targets and tested updates | Clean-machine install, first run and upgrade evidence |
| Commercial onboarding | Guided first project, pricing experiment and purchase-to-download flow | A test purchase delivers the expected version and a pilot reaches first value |
| Team coordination | Named approvers, shared policy versions and consented summary sharing | Pilot teams can attribute approvals and revoke access |

Treat verified archive jobs and restart recovery as one release capability. Shipping the transfer button before recovery works would increase the burden on the operator.

**6. Technical design that can grow with the product**

Keep the Python domain core while measuring its actual bottlenecks. Introduce a local persistent index and durable job layer behind the existing desktop and CLI entry points. Split app_server.py along workflow boundaries as those components gain tests. Preserve shared validation and filesystem rules.

Use SQLite for local metadata and initial search. Evaluate WAL for reader/writer concurrency, explicit checkpointing and crash behaviour on the supported package runtime. Keep the database on the local application-data volume. SQLite documents that WAL relies on processes being on the same host and does not operate over a network filesystem. File content may live on external or remote storage while the index remains local. FTS5 is a candidate for names, labels and user-approved extracted text. [SQLite WAL](https://www.sqlite.org/wal.html) [SQLite FTS5](https://www.sqlite.org/fts5.html)

~~~mermaid
flowchart TD
    UI[Desktop workspace] --> APP[Application services]
    CLI[CLI and future integrations] --> APP
    APP --> INDEX[Local index and scan generations]
    APP --> PLAN[Versioned plan and policy evaluation]
    PLAN --> REVIEW[User approval]
    REVIEW --> JOB[Durable job engine]
    JOB --> ADAPTER[Filesystem and transfer adapters]
    ADAPTER --> VERIFY[Independent verification]
    VERIFY --> RECORD[Operation records and manifests]
    RECORD --> REPORT[Private detail and client report]
    RECORD --> RESTORE[Restore and verification]
~~~

Persist these concepts deliberately.

| Concept | Minimum useful data | Important invariant |
| --- | --- | --- |
| Project | Opaque ID, user label, configured roots, policy references | Labels and paths are editable without inventing a new project |
| Location | Opaque ID, volume/backend identity, capabilities, availability | A reused mount path alone cannot identify an archive destination |
| File observation | Relative path, location, type, size, timestamps, available file ID, scan generation | An observation has a scope and a point in time |
| Content digest | Algorithm, digest, observed identity, verification time | A stale hash cannot authorize a new destructive action |
| Snapshot | Generation, scope, errors, exclusions, completion state | Partial and complete observations remain distinguishable |
| Plan | Version, exact scope, expected source state, policy digest, expiry | Approval applies to the reviewed plan |
| Job and operation | Durable state, attempt number, destination identity, error and progress | Retrying reconciles already completed work |
| Manifest | Included paths, hashes, metadata policy, coverage and timestamps | Details remain available locally for later verification |
| Receipt | Human-readable outcome, selected disclosure and manifest reference | A clean-looking report cannot conceal missing verification |

Keep content identity, filesystem identity and user-facing project identity separate. Renames, hard links, copied files, volume changes and inode/file-ID reuse require different handling. Choose ordinary indexed tables and relationships first; a graph database would need a demonstrated query requirement.

Scan metadata first, then hash only the candidates required for a requested comparison or approved action. Treat filesystem events as hints and periodically reconcile them. Record inaccessible locations and event gaps. Disconnected storage must appear as unavailable until observed again.

Stream index writes, paginate queries and virtualize large tables. Load the graph or treemap from aggregated queries instead of sending a complete inventory to the UI. Publish memory use and scan speed before deciding whether a Rust component is justified.

**7. The execution and recovery contract**

The first verified archive release should support copying into a dedicated destination directory and retaining source data. Specify collision handling and supported metadata explicitly. Source retirement is a later separately approved operation, gated by a current verification result and the user's retention choice.

A proposed per-file sequence is planned, preflighted, copying, copied, verifying, verified and committed. Jobs can additionally be paused, cancelled, failed or require attention. “Committed” must have a defined meaning for the relevant adapter.

Before mutation, persist enough information to reconcile the intent. Copy to a unique staging path, check source stability, flush according to the platform's supported semantics, independently verify destination content and publish the final entry under the declared conflict policy. Record the result durably. On restart, inspect the actual source, staging and destination states before deciding what to repeat or retain.

Cross-volume jobs need recoverable, per-file progress. They cannot depend on a single filesystem transaction covering every selected file. A database commit also cannot atomically commit an unrelated filesystem operation. Test every interval between those two kinds of state change.

Use checksum algorithms and verification modes explicitly. A size-only check, cached hash, provider checksum and freshly read destination digest have different evidence strength. A verification receipt records the method actually used. Source mutations during transfer must produce a visible exception or a new versioned plan. Live application files need a declared policy for consistency.

Recovery acceptance includes process kill, user cancellation, full disk, disconnected storage, changed source, conflicting destination, permissions failure, stale lock, database write failure and corrupted journal input. Keep the original data and any prior destination recoverable under each documented scenario. If an operation cannot be safely reconciled automatically, surface the concrete state and available next steps.

**8. The interface should make operational certainty visible**

The project home should answer five questions immediately: what changed, what requires a decision, which copies exist, when they were verified, and what happens next.

Use a project list with search and status, a focused project workspace, and a persistent job panel. Within a project, make Overview, Changes, Archive and Activity accessible through consistent navigation. Keep disclosure levels visible when exporting a report.

The primary actions should be human tasks such as “Review changes”, “Prepare archive”, “Verify copy” and “Restore files”. A plan review should show counts, capacity, destinations, exclusions, conflicts, verification effort and recovery implications before approval.

Define and design the states that often get left until the end: zero files, inaccessible root, huge result set, old snapshot, partially scanned tree, unavailable drive, failed verification, paused transfer and interrupted update.

Offer keyboard navigation, readable focus states, semantic controls, reduced motion and sufficient contrast. Validate the desktop window at a practical small size as well as large displays. Mobile report readability remains useful, while the operation workspace prioritizes desktop use.

The existing offline kit remains useful as a portable report viewer and customer evaluation artifact. Move its report schema and validation toward a shared contract with the desktop. Golden fixtures should verify matching counts, units, budgets, notes and archive arithmetic across implementations.

**9. Intelligence and AI, after the workflow is dependable**

Start with explainable suggestions from explicit evidence: duplicate content, age of the last observed edit, known generated output, archive verification state and user-defined project policy.

Offer “Why is this here?” on every recommendation. Show facts separately from inferred labels. Similar filenames, visual similarity and inferred project membership need a human review path. Exact duplicate actions continue to depend on content verification and filesystem conditions.

A later assistant can translate “Prepare the final delivery and preserve the source footage” into a structured proposal. The schema validator resolves scope, the policy engine evaluates it, and the user approves the rendered plan. The model gets a constrained tool surface that submits plans and retrieves outcomes.

Treat filenames and extracted document contents as untrusted input. A file can contain instructions designed to influence an assistant. Approval, permitted roots and operation limits must be enforced outside the model.

Content extraction, OCR and embeddings should be optional by project and file type. Explain their CPU, storage and privacy costs. Keep local processing available. Any hosted model processing needs a separate visible choice that states the selected data leaving the device.

A useful evaluation set would include ambiguous project names, stale observations, conflicting retention rules and adversarial text inside documents. Report proposed-plan accuracy, rejected unsafe proposals, clarification frequency and user correction rate. Evaluate on held-out projects.

Future MCP/API support should expose the same authenticated application services. Start with inventory queries and plan proposals. Validate scopes, approval binding, expiry, replay resistance and audit attribution before offering apply operations to external agents.

**10. Reliability, security and evidence**

| Area | Planned work | Release evidence |
| --- | --- | --- |
| Filesystem semantics | Case sensitivity, Unicode, symlinks, hard links, sparse files, packages and path limits | Platform/file-system compatibility matrix |
| Metadata | Define treatment of permissions, timestamps, extended attributes and ACLs | Explicit preservation tests and user-visible exceptions |
| Cloud placeholders | Detect and disclose operations that may trigger downloads | Tests on the actual supported provider |
| Private inventory | Local access controls, protected credentials, bounded diagnostics | Data-flow inventory and inspected exported bundles |
| Shared services | Tenant isolation, least privilege, revocation and retention | Automated cross-tenant tests and reviewed access model |
| Distribution | Signed binaries, provenance, dependency scanning and update recovery | Downloaded artifact verification and clean-device trials |
| Testing | Fault injection, migration fixtures, end-to-end flows and model-based operation tests | Versioned reports tied to an immutable commit |
| Incident handling | Support channel, severity definitions, recovery playbook and honest response commitments | A rehearsed incident exercise |

The existing local API token and Host/Origin enforcement should remain within the desktop threat model as the UI grows. Review new endpoints and new import formats together with their entry points.

Make audit records attributable and tamper-evident where justified. Explain the limits of a record stored on the same machine as the operator. Stronger organizational audit claims require an independent storage or witnessing design and a key-management policy.

Define the initial file-system target narrowly enough to test properly. Run the ordinary suite on Windows and macOS as those platforms become supported, including install, launch, scan, export, retry and undo. Review the declared Python support range against the runtimes actually tested and packaged.

Public claims must follow the recorded evidence. Independent security review and any formal compliance work should be scoped to customer needs and the actual product boundary.

**11. Performance and product scorecard**

The targets here are proposed engineering and pilot objectives, not current results. Benchmark a documented reference laptop, storage model, filesystem, software build, cache state and dataset. Run repeated trials and retain raw output.

| Measure | Initial target or decision rule | Measurement definition |
| --- | --- | --- |
| First useful scan feedback | Under 2 seconds on the reference local fixture | Time from scan start to a truthful progress/result update |
| Indexed search | p95 under 300 ms at one million indexed entries | Query-to-first-page time on a warm, documented index |
| Metadata scan memory | Under 500 MiB peak RSS at one million fixture entries | Peak process memory, excluding optional previews and extraction |
| Small-change refresh | At least 5× faster than a full reconciliation for a 1% change fixture | Compare equivalent correct outcomes on the same machine |
| Verified transfer throughput | Within 20% of a documented copy-plus-verification baseline | Include independent destination reads and equal metadata requirements |
| Restart recovery | All defined fault-injection cases accounted for | Every selected file has an explainable verified, pending or failed state |
| False verified outcomes | Zero in corruption and failure fixtures | Any false success blocks that release |
| First independent project | At least 8 of 10 observed pilot operators finish without developer intervention | Includes install through report generation |
| Repeat use | At least 6 of 10 pilot teams repeat on another eligible project within 30 days | Report project opportunity frequency as well as observed usage |
| Operator time | Median reduction of at least 30% across 10 paired jobs | Active attention time, separated from elapsed I/O |
| Commercial demand | At least 3 of 10 pilot teams pay for a defined offer | Record price, support included, usage and refund status |

A million-file benchmark should cover directory shape and file-size distribution. Run metadata-only, cold content hashing and warm repeated jobs separately. Include a real-data pilot corpus alongside generated fixtures.

A useful product outcome metric is verified project closeouts per active team per month, accompanied by repeat use, restored-project success and operator time. Capacity planned, bytes copied and primary-storage capacity made available are different quantities. Account for hard links, snapshots, compression, Trash and user retention choices when measuring actual space change.

**12. Customer discovery and commercialization**

Recruit 10–15 interviews from the initial studio segment and observe at least five real closeouts with consent. Ask the operator to show the last completed job, their naming rules, how they confirm copies, what fails, how they retrieve work and who decides to buy tools. Record the existing workflow and the consequences of failure before demonstrating the new product.

Seek five design partners prepared to try two actual projects. Track whether the pain repeats. Their files remain under their control. Measure workload through local timing and opt-in summaries, and let each partner inspect what will be shared.

A workable product ladder to test is shown below. The proposed prices are in USD for consistency with the existing public offer, and require willingness-to-pay testing.

| Offer | Working price hypothesis | Value that must be available |
| --- | --- | --- |
| Portable Review Kit | $19–49 one time | Finished offline review and report workflow with clear delivery and support terms |
| Professional desktop | $99–149 per year | Trusted installation, persistent projects, verified archive jobs, updates and a support scope |
| Small studio | $49–149 per team per month | Multiple operators, shared policy/approval workflows and recurring operational value |
| Larger organization | Discovery-led annual contract | Deployment, identity integration, support, audit requirements and proven administrative value |

Test a coherent offer with sequential cohorts. A small pilot is too small for confident conversion claims from many simultaneous price variants. Record why a customer purchased or declined.

The existing MIT code remains available under its licence. Review any future proprietary-module boundary before implementation, including contributor rights and third-party dependencies. Managed delivery, administration and support need a clear economic reason for customers to choose the paid service.

For payment readiness, validate checkout, entitlement, delivered version, refund handling, invoice/tax setup and support contact. Provider selection and live financial configuration require the owner's account and commercial decisions. A test purchase must cover the complete delivery path.

Illustrative recurring revenue scenarios can guide support capacity. One hundred studios at $79 per month would produce $7,900 monthly revenue before payment fees, taxes, infrastructure, refunds, acquisition and support. This arithmetic is a scenario, not a sales forecast. Track contribution margin after support time valued at a real hourly rate.

A bottom-up opportunity model should multiply a defensible count of reachable teams by realistic annual spend. Validate reachable distribution channels and sales effort before citing a broad storage-market number.

**13. A delivery sequence with resources and gates**

Plan around two full-time engineers, a founder who owns customer research and sales, part-time product design, and contracted QA/security assistance at defined milestones. For this staffing assumption, 24–28 weeks is a planning range for a supported studio beta. A solo implementation should budget roughly 9–12 months or reduce scope materially. Re-estimate after the first recovery prototype and first customer pilot.

| Phase | Indicative window | Main work | Exit decision |
| --- | --- | --- | --- |
| Discovery and baseline | Weeks 1–2 | Observe closeouts, choose first OS/filesystem, document performance and failure behaviour | Confirm recurring pain and five prospective design partners |
| Durable foundation | Weeks 3–6 | Local schema, jobs, recovery prototype, capability model and index | Pass fault cases on the first supported target |
| Verified handoff | Weeks 7–12 | Copy/verify UI, manifests, report integration and restore path | Three partners complete two real jobs with an inspectable result |
| Paid beta | Weeks 13–18 | Signing, packaging, guided onboarding, support and commercial test | Clean-install evidence and at least three paying pilot teams |
| Studio operation | Weeks 19–24 | Shared policies/approvals, second target chosen by demand, performance work | Repeat use and measured time reduction justify investment |
| Contingency and stabilization | Weeks 25–28 | Address pilot findings, compatibility and recovery edge cases | Publish support boundaries and reproducible release evidence |
| Expansion discovery | Months 7–12 | Evaluate network/cloud adapters, organization identity and agent proposals | Build each expansion against a committed buyer requirement |

The first 90-day ambition is a working verified-handoff slice and live pilot evidence. It includes a basic restore test. Enterprise administration, broad provider support and full semantic search follow separate gates.

A planning effort envelope for the first five phases is approximately 38–50 engineering person-weeks. Allocate 6–8 to inventory, 10–12 to durable execution and verification, 7–9 to UX/report integration, 7–9 to packaging and reliability, 4–6 to pilot support and 4–6 to initial coordination. These ranges overlap in calendar time and carry substantial uncertainty. Reconcile the detailed backlog to available capacity every two weeks.

Compute a cash budget from that effort at the actual loaded rates. Include hardware for failure testing, external drives, signing accounts, design, specialist review and pilot support. Keep a 20–30% contingency against the estimated spend. Fixed budget amounts should come from quotes and known staffing arrangements.

**14. The first executable backlog**

| ID | Work item | Owner role | Depends on | Definition of done |
| --- | --- | --- | --- | --- |
| P1 | Five observed closeouts and structured problem notes | Founder | Access to willing operators | Repeated job, buyer and baseline workflow documented |
| P2 | Supported-target and semantics decision | Tech lead | P1 | OS, filesystem, metadata and consistency boundaries recorded |
| P3 | Reproducible baseline harness | Engineer | P2 | Scan/copy/verify timings and memory artifacts tied to commit |
| P4 | Project, location, scan and job schema | Tech lead | P2 | Migration and recovery fixtures accepted |
| P5 | Persistent inventory and paginated queries | Engineer | P3, P4 | Restart, incremental reconciliation and coverage tests pass |
| P6 | Durable operation journal | Tech lead | P4 | Process-kill recovery passes at every defined transition |
| P7 | Local/external-drive capability adapter | Engineer | P2, P4 | Destination identity, space and collision cases tested |
| P8 | Copy and independent verification executor | Tech lead | P6, P7 | Corruption and changed-source cases cannot report success |
| P9 | Project workspace and operation review | Product engineer | P1, P5 | Operator can approve a specific plan and locate exceptions |
| P10 | Manifests, restore and receipt generation | Engineer | P8, P9 | Restored files verify and report disclosure tests pass |
| P11 | Installer, update and regression matrix | Engineer/QA | P8–P10 | Supported clean machines pass the complete workflow |
| P12 | Guided pilot and paid-offer experiment | Founder | P10, P11 | Repeat-job and payment observations recorded |
| P13 | Studio approval and policy prototype | Product engineer | P12 demand | Two users complete an attributable approval workflow |

Start with P1–P4. The first end-to-end engineering milestone is P6–P10 working on a small controlled project, including interruption and restore. Use that implementation to refine the estimate for larger data and additional platforms.

For the first ten working days, schedule interviews and baseline runs during days 1–3, choose scope and record technical decisions during days 4–5, build the persisted job/recovery spike during days 6–8, and demonstrate the slice with an operator during days 9–10. End with an updated estimate and explicit go/revise decision.

**15. The demonstration for a senior executive**

Use an 8–10 minute demonstration with a disclosed synthetic dataset and a separate real pilot case study when permission exists.

| Time | What the executive sees | What it establishes |
| --- | --- | --- |
| Minute 0–1 | The studio problem, operator baseline and one measured outcome | Clear customer and economic purpose |
| Minute 1–2 | A project with changes, coverage and a previous delivery | Persistent understanding of the user's work |
| Minute 2–3 | An archive proposal with scope, conflicts, exclusions and capacity | Decision quality and explicit tradeoffs |
| Minute 3–5 | A transfer interrupted at a known point and recovered after restart | Fault handling in the implemented workflow |
| Minute 5–6 | A corrupted destination rejected by verification | The success state depends on evidence |
| Minute 6–7 | A restored file verified and a client handoff produced | The complete customer outcome |
| Minute 7–8 | Benchmark method, repeat usage and paid-pilot results | Measurable engineering and product progress |
| Minute 8–10 | Architecture, distribution economics and the next constrained expansion | Strategic judgment |

Use a small transfer live so the audience can see its completion. Show separately recorded large-dataset results with hardware, commit and verification mode. Clearly label simulation, prepared state and pre-recorded footage.

Prepare an evidence pack containing a concise product brief, architectural decisions, benchmark method and raw results, supported-platform matrix, failure-injection report, two consented customer case studies and a pricing/support model. Add a short demonstration video that can be rerun from the documented fixtures.

Tailor emphasis to the audience. A product VP will examine repeated customer value and distribution. An engineering VP will inspect failure semantics and maintainability. A platform or infrastructure VP will ask about capabilities, data boundaries, performance and integration contracts.

**16. Decision rules that keep the investment honest**

| Signal | Decision |
| --- | --- |
| Fewer than three of ten qualified interviews describe the recurring closeout problem | Revisit the customer segment before expanding engineering |
| Operators like reports but do not want transfer ownership in this tool | Focus the product on independent verification and handoff evidence |
| Pilots use the tool once and stop despite another eligible project | Investigate integration friction and recurring value |
| Operators cannot explain the approval screen | Redesign the review before increasing automation |
| Recovery produces an unexplained or false-success state | Stop that release and fix the execution contract |
| Support time removes the contribution margin | Narrow compatibility or adjust the offer using actual support data |
| A second platform consumes most capacity with little demand | Consolidate the validated target and reassess sequencing |
| Enterprise prospects consistently require one specific integration | Validate a paid design partnership before implementing it |
| AI proposals do not outperform structured controls on operator effort and correctness | Continue with explicit filters and templates |

The recommended next investment is the persistent project and durable verified-handoff foundation. It connects the strongest existing components and creates a concrete demonstration of customer value, technical reliability and a plausible paid workflow.

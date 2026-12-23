# RHS Academic Planner — Usage Analytics, Feedback & Community Impact
## Implementation requirements for Claude Code (VS Code)

### 1. Assignment

Act as a senior full-stack engineer and QA lead. Enhance the existing RHS Academic Planner application with first-party, privacy-conscious usage analytics, an improved feedback mechanism, and a protected administrator dashboard. The app is intended for WAMS and Ridge High School students and families. The objective is to measure genuine adoption, identify usability problems, and evaluate community outreach campaigns.

Work against the current checked-out repository, not an assumed older version. First inspect the existing implementation, git status, deployment configuration, dependencies, privacy notice, and tests. Read existing project instructions. Identify discrepancies between this document and the current code before making changes.

Do not redesign or modify the academic rules engine, curriculum classifications, eligibility calculations, transcript parser behavior, existing roadmap functionality, or recommendation outcomes. Preserve existing user and feedback data, existing planner UX, and mobile responsiveness. Do not introduce AI calls or third-party analytics scripts for analytics. Do not deploy, purchase infrastructure, change production secrets, delete data, or push changes without explicit approval.

### 2. Baseline and existing implementation

The December 21 archive reviewed included:
- FastAPI backend: `recommender_api.py`
- Frontend: `frontend/index.html`; admin UI: `frontend/stats.html`
- Deployment: `render.yaml`; Python dependencies: `requirements.txt`
- SQLAlchemy with PostgreSQL when DATABASE_URL exists and SQLite fallback otherwise.
- Existing `users` and `feedback` tables; `POST /track/login`, `POST /feedback`, `GET /stats`, and `GET /admin`.
- Browser UUID stored in localStorage; first_seen and last_seen; ratings and optional feedback comments.
- /stats currently returns cumulative browser count, feedback count, mean rating, and 20 latest feedback records.
- Admin UI currently sends APP_API_KEY as a query parameter. Backend also accepts X-API-Key.
- Initial plan generation calls /recommend three times in parallel for different pathway options. **Do not count these three calls as three completed plans.**
- Switching pathways can reset the existing feedback form; issues before a plan is generated are not readily captured.
- Render blueprint uses a free web service with no persistent DB provisioned in the reviewed configuration.

These are findings from the saved source archive, not a verified statement about the live database or any later code edits. Confirm what still applies.

### 3. Delivery plan and priorities

| Priority | Work |
|---|---|
| P0 | Verify persistent storage, safe migration, admin credential protection, privacy controls |
| P1 | Session and event tracking, reliable deduplication, campaign attribution |
| P1 | Improve feedback and issue reporting, create protected analytics dashboard |
| P2 | CSV exports, monthly impact reporting, retention and operational monitoring |
| Release gate | Existing regression tests + new analytics tests + privacy and security checks |

Implement in logical, reviewable steps. First produce a concise architecture/file-change plan, then implement locally and test. If a production choice is needed, ask the owner rather than guessing.

### 4. P0 — Persistent storage and migration

**DB-01** Support production PostgreSQL using DATABASE_URL; retain SQLite for local development and tests. Use SQLAlchemy with appropriate connection management and parameterized queries. Normalize supported database URL schemes as necessary.

**DB-02** In production, do not silently store analytics in an ephemeral SQLite database. If the production DB configuration is missing or unreachable, expose a clear admin-only analytics status, log a sanitized diagnostic, and keep the core planning workflow working. Do not present missing/unavailable analytics as genuine zero counts. No fabricated data.

**DB-03** Inspect Render configuration and document steps to verify DATABASE_URL and database durability. Recommend persistent managed PostgreSQL; do not create or pay for it automatically. A free database with an expiry is not a sufficient long-term solution.

**DB-04** Introduce a versioned, idempotent migration mechanism (use the repository's existing migration approach if one exists). Preserve existing users, feedback ratings, comments, timestamps, and IDs. Back up/export legacy data before a production migration; validate row counts and sample records on a staging copy. Do not drop tables, recreate the database, or overwrite old records. Provide rollback/recovery instructions. Previously untracked events cannot be reconstructed; mark historical gaps clearly.

**DB-05** Separate analytics database health from recommendation health. A database write failure must not cause a plan request to fail or block page interaction. Avoid unbounded queues and retries. Admin data fetch failures must show a clear error and allow retry.

### 5. P1 — Privacy-first analytics architecture

**AN-01** Use first-party event collection on the existing domain (e.g. POST /track/event); no Google Analytics, session replays, pixels, fingerprinting, or external AI services. Keep collection minimal and aggregate wherever practical.

**AN-02** Implement a clear, accessible analytics preference before creating or persisting an analytics identifier. Default optional analytics to off until a user opts in; allow withdrawal at any time. Explain that the planner works without analytics consent. On withdrawal, stop tracking, clear analytics local/session state and queued events, and implement a practical deletion mechanism for the pseudonymous analytics records associated with that browser, authenticated by an unguessable browser-held deletion credential. Do not create a persistent identifier for someone who declines. Feedback remains separately voluntary and may be submitted without analytics opt-in.

**AN-03** After opt-in, reuse a suitably validated existing random browser UUID if available; otherwise issue a cryptographically random one. Treat it as pseudonymous, not anonymous. No accounts, names, email addresses, phone numbers, addresses, IP address logging in analytics, device fingerprints, or academic data. A browser is not a person. If storage or crypto is unavailable, do not break the application; degrade safely. Ensure privacy settings are synchronized across tabs.

**AN-04** Maintain visit/session identifiers with a documented 30-minute inactivity timeout; refresh within a session must not create a new visit. Create a new session after timeout; do not track every mouse movement or keystroke. Use consented event IDs generated via secure randomness, and server-side receipt times in UTC. Handle retries with a unique constraint or equivalent idempotency mechanism. Respect max payload sizes and bounded retry behavior. Rate-limit and validate public endpoints; do not rely on CORS as authentication. Use same-origin requests, deny unexpected origins for browser writes where applicable, and reject arbitrary event names or properties.

**AN-05** Implement a strictly allowlisted event catalog:

| Event | Trigger | Allowed properties |
|---|---|---|
| page_view | Planner homepage loaded after consent | enumerated page/screen |
| session_started | First tracked action in a new session | source, campaign (allowlisted) |
| planner_opened | User enters actual planning area | none |
| planning_started | User begins manual or upload workflow | entry_method: manual/upload |
| transcript_parse_started | User initiates upload parsing; no file metadata | attempt_id |
| transcript_parse_succeeded | Parser completes successfully | attempt_id, latency bucket |
| transcript_parse_failed | Parser fails | attempt_id, allowlisted error category |
| plan_generation_started | One user-initiated generation workflow | generation_id |
| plan_generated | Initial results rendered successfully once per generation | generation_id, latency bucket |
| plan_generation_failed | Attempt fails without usable result | generation_id, allowlisted error category |
| pathway_viewed | User views or switches pathway | general feature identifier ONLY; do not store pathway choice linked to a browser |
| roadmap_viewed | User opens roadmap | none |
| graduation_viewed | User opens graduation progress feature | none |
| plan_exported | User successfully exports/prints if already available | format: print/pdf/other (enum) |
| feedback_prompt_shown | Eligible feedback prompt is displayed once | prompt_id |
| feedback_submitted | Feedback actually accepted by backend | category enum; no comments in event payload |

Do not invent export functionality merely to enable its event; if unsupported, omit the event and document it. Do not store transcript filenames, PDF contents, raw grades, course codes, specific plan contents, GPA, selected academic tier, error body, URLs with arbitrary query strings, or unbounded free-form properties. No transcript or recommendation payloads in analytics or error logging. Use safe generic error categories (validation, network, timeout, provider_unavailable, internal, other). Never include submitted content in error messages stored for analytics.

**AN-06** Distinguish a logical generation from underlying requests: generate a new generation_id once per intentional generation attempt, emit success exactly once only when usable results render, and deduplicate on the server. Three recommendation API calls for one generation must produce one completed generation. Switching pathways, rendering tabs, refresh, retry of an event, or editing the same view cannot inflate completion counts. Count a new deliberate generation attempt separately; count distinct successful browsers separately from total plans.

**AN-07** Use a visible admin-only test/QA mode controlled by protected configuration or authenticated test environment, not an arbitrary public URL parameter. Exclude test events and test feedback from default production impact metrics and exports. Tests use isolated databases; do not pollute production. Note that browser UUIDs and public events cannot guarantee fraud-proof human counts; guard against obvious duplicates and floods.

**AN-08** First-party metrics are consented estimates and may undercount. Label them accurately. Do not infer age, student identity, school affiliation, grade or family count from browser identifiers. If optional audience data is requested later, use separate voluntary aggregate feedback with sufficiently broad categories and suppress small groups; not part of this default implementation.

### 6. P1 — Outreach attribution

**AT-01** Capture only allowlisted, normalized campaign values from utm_source and utm_campaign for the first tracked session. Store session-start attribution once per session; keep first-touch attribution separately if desired and label it accurately. Do not store full referrer URLs, search terms, unrestricted query strings or UTM content. Treat unknown values as other; absent as direct/unknown. If analytics opt-in occurs after launch, attribution can be captured from in-memory campaign context without storing it before consent.

**AT-02** Define campaign registry with these initial entries:
| Source | Campaign |
|---|---|
| facebook | basking_ridge_moms |
| facebook | basking_ridge_helping_basking_ridge |
| instagram | student_outreach |
| whatsapp | parent_outreach |
| patch | community_article |
| tapinto | community_article |
| library | community_workshop |
| student_news | ridge_article |
| nextdoor | neighborhood_outreach |
| moms_network | morris_bernards_moms |

**AT-03** Admin dashboard must display visits, unique browsers, successful plan-generation sessions, and session conversion rate by source and campaign. Provide copyable campaign links and support a simple whitelist configuration for adding channels without exposing secrets or personal identifiers.

Example:
`https://rhs-academic-planner.onrender.com/?utm_source=facebook&utm_campaign=basking_ridge_moms`

Avoid adding names, grades, personal IDs or school IDs to campaign links. Direct/unknown classification is not proof of source.

### 7. P1 — Feedback and issue management

**FB-01** Replace or enhance existing after-plan feedback form with a compact, accessible, non-blocking prompt. Offer 1–5 star rating, a usefulness question ("Did this planner make course selection easier?" — significantly/somewhat/no), optional issue or suggestion category, and an optional comment. Clearly explain submission is voluntary. Allow dismiss/skip. Never require feedback to use the planner.

**FB-02** Make Feedback / Report an Issue accessible through navigation before and after a plan is generated. Issue categories: course/prerequisite concern, transcript upload, plan generation, confusing UI, feature suggestion, other. Allow issue-only submissions without a star rating. Keep feedback separate from analytics opt-in; an opted-out person can submit without a persistent tracking ID.

**FB-03** Server validation: strict types, rating 1–5 when applicable, predefined usefulness/categories, bounded comment length (e.g. 1000 characters), normalized plain text, unique submission ID, idempotent retry, rate limiting, safe display via textContent or equivalent escaping. Reject or remove obvious personal contact details where practical; tell users not to enter names, grades, student IDs, transcript text or contact information. Redaction is imperfect; limit admin access, allow deletion, and do not publish raw comments.

**FB-04** Preserve a submitted feedback state as users switch pathways and rerender. Show at most one post-plan prompt per chosen session, allow intentional independent issue reports, and prevent duplicate submissions on repeated click or network retry. Do not count automatic feedback prompt views as submissions.

**FB-05** Admin feedback manager:
- Count total submissions, rated responses, rating distribution, average rating and helpfulness responses with denominators.
- Separate issue reports from ratings (unrated feedback is not zero stars).
- Filter by date, type, rating, category, and status.
- Status: New, In Progress, Resolved. Admin-only edits; record status update time. No public comments.
- Paginate; do not limit historical analysis to only the recent 20.
- Support deletion of sensitive comments; export aggregate summaries by default. If raw comment export is supported, make it separately authorized and clearly sensitive; protect against spreadsheet formula injection.
- No fabricated reviews or testimonials.

### 8. P1/P2 — Administrator dashboard

**UI-01** Enhance existing /admin page. Match the existing RHS academic planner visual design (clean, responsive, accessible, green accents and legible typography). Desktop and mobile layouts. Display last refresh time, database availability, and a prominent distinction between live vs local/test data. Production must never populate demo figures.

**UI-02** Date range selection: last 7, 30, 90 days; custom range if simple. Use America/New_York boundaries in the UI, server UTC storage, explicit inclusive start/exclusive end. Apply range consistently across dashboard, charts, tables, and CSV. Compare counts to preceding equivalent period only when coverage is sufficient.

**UI-03** Required KPIs with exact definitions:
| Metric | Definition |
|---|---|
| Unique tracked browsers | Count DISTINCT browser_id with qualifying events in period |
| Visits / sessions | Count distinct session_id starting in period, excluding test traffic |
| New browsers | First observed opted-in browser event occurs in period |
| Returning browsers | Active browser with observed first activity before period or repeat session (label exact definition; prefer first activity before range so new/returning sum to active browsers) |
| Browsers completing a plan | Distinct browsers with at least one plan_generated event in range; primary adoption metric |
| Completed plans | Distinct generation_id with successful results in range |
| Plan success rate | Successful attempts / terminal attempts (success + failure); separately report incomplete attempts |
| Session conversion rate | Sessions started in period containing at least one successful plan / sessions started in period (include completed events within same session, define late-arriving data rule) |
| Ratings | Average of valid rated submissions, display response count |
| Helpfulness | Percent of usefulness respondents reporting significantly or somewhat easier; show denominator and separate options |
| Feedback responses | Unique accepted voluntary submissions |
| PDF parse success rate | Successful parse attempts / terminal parse attempts; separately report incomplete attempts |
| Issues | Reports grouped by category and current status; issues resolved based on resolution timestamp |

Never divide counts of different units (e.g. total plans divided by browsers) and call the result conversion. Zero denominators display N/A, not 0%. Legacy unique-browser counts may be shown as separate lifetime figures, not retrofitted into time-series or conversion data. Use a clear coverage start date and disclose opt-in limitations.

**UI-04** Visuals:
- Daily/weekly visitor and completed-plan trend chart.
- Funnel for sessions that visited -> opened planner -> started planning -> generated plan; use same eligible session cohort and ordered actions, deduping each stage. Optional feedback as a separate stage only for tracked submissions; otherwise report independently.
- New vs returning browsers.
- Source/campaign breakdown with session conversions.
- Feature usage based on distinct sessions.
- Rating distribution, helpfulness breakdown, issue category/status distribution.
- Reliability: success/failure counts, latency buckets or defensible percentiles, sanitized error categories.
- Feedback inbox with status filters and pagination.
- No unsupported inference that measured browsers equal individual students.

**UI-05** Use simple SVG/CSS or a lightweight existing chart library bundled locally; avoid adding heavyweight dependencies or remote analytics. Empty states, loading, unavailable-data states, keyboard navigation, screen reader labels, contrast, and mobile layout are required.

**UI-06** CSV export for selected period: daily aggregate usage, campaign performance, completion metrics, aggregated feedback and issue status. Add metadata: date range, timezone, coverage start, exclusions, counting definitions. No browser/session IDs, personal attributes or raw academic content. CSV output must not allow formula injection.

**UI-07** Generate a monthly aggregate community impact report (dashboard export or printable page): adoption, plans completed, usefulness/rating with denominator, outreach conversion, reported/resolved issues, coverage and limitations. Include no raw comments by default. Do not assert academic outcomes or unique student counts without evidence.

### 9. P0 — Security, privacy notice, retention

**SEC-01** Remove query-string admin authentication and update frontend to send X-API-Key in a request header (or use an existing secure admin authentication mechanism if present). Require a strong secret configured by environment variable. Fail closed when absent. Use constant-time comparison for shared secrets, rate-limit attempts, and ensure all stats, exports, moderation and deletion admin endpoints are protected. Do not expose secrets in HTML, JS, source control, query strings, errors or logs. Never ask the user to paste real keys in chat. Document rotating the old key after the change because it may have appeared in logs.

**SEC-02** Prevent caching of admin or sensitive responses (Cache-Control: no-store); verify the service worker never caches /admin, /stats, sensitive API results, or admin keys. Clear authentication state on logout; prefer ephemeral in-memory credential storage or an existing secure server-side session. Avoid persistent browser admin credentials. Apply HTTPS in production and relevant same-origin/CSRF protections for the authentication mode. No public analytics data or feedback comments by default.

**SEC-03** Publish/update accessible privacy notice: explicitly explain optional first-party tracking, metrics, identifiers, voluntary comments, purpose, retention, deletion/opt-out, contact route, and limitations. Accurately distinguish non-persistence of academic records from manual planning payloads sent to the backend and optional transcript upload sent to an external AI provider. Do not claim manual input is entirely local or guarantee provider deletion unless verified. Analytics must not receive any student academic data. Because minors may use the app, flag privacy/legal review with the owner before public rollout; do not assert legal compliance without review.

**SEC-04** Propose default retention of 90 days for detailed pseudonymous analytics events/sessions and 180 days for feedback, with longer retention of aggregate statistics only where justified. Make retention configurable and document owner confirmation before enabling deletion jobs in production. Delete expired records safely, including identifiers no longer needed, without destroying necessary aggregate metrics. No raw IPs in analytics tables; verify platform access log and error log settings separately. Acknowledge that platform/service logs may have different retention policies.

### 10. Suggested data model and API design

Treat these as implementation guidance; adapt to current schema and migration tooling.

- Existing users: pseudonymous browser ID, first/last activity, deletion credential hash if needed, test flag where appropriate.
- sessions: session_id, browser_id, server start/last activity UTC, normalized source/campaign, test flag.
- events: unique event_id, session_id, allowlisted event type, generation/attempt ID where applicable, server timestamp, minimal enumerated metadata. Unique constraints for semantic terminal events; index time, session, event type and campaign queries.
- feedback: keep legacy columns, add submission ID, usefulness, category/type/status, timestamps, optional nullable session association only when consented and necessary. Separate feedback comments from analytics events; no tracking ID required.
- Optional aggregate daily/session-cohort summaries with definitions; do not pre-aggregate in a way that breaks distinct browser counts or cross-day session conversions.

Suggested routes (respect existing route conventions):
- POST /track/event — validated event ingest, safe no-op if tracking disabled, reject invalid fields.
- POST /feedback — voluntary rating/issue submission with idempotency.
- GET /stats?start=YYYY-MM-DD&end=YYYY-MM-DD — authenticated aggregate analytics (no secrets in URL).
- GET /admin/feedback — authenticated paginated list.
- PATCH /admin/feedback/{id} — authenticated status management.
- GET /admin/export — authenticated aggregate CSV.
- Optional browser-specific deletion endpoint with verified deletion credential; no arbitrary browser ID deletion.

All analytics queries must use bounded date windows, indexes and pagination as needed. Do not put admin authorization keys in URL parameters. Keep dependencies minimal. Ensure production logging does not leak PII or secrets.

### 11. Mandatory QA and acceptance criteria

Run existing tests before and after changes in an isolated environment. The prior release reported extensive academic regression and catalog checks; obtain actual current baseline counts from this checkout; do not claim pass counts without executing. Use synthetic data only and stub external AI/API calls.

| ID | Acceptance test | Expected result |
|---|---|---|
| QA-01 | Existing academic regression/catalog tests | Same behavior and no new failures |
| QA-02 | Opt-out/default and opt-in | Planner works without tracking; no analytics identifier/event before consent |
| QA-03 | Withdrawal and deletion | Collection stops, queued events cleared, deletion ownership verified, aggregates handled as documented |
| QA-04 | Refresh and reopen same browser | Same browser identity after opt-in; no duplicate session within timeout |
| QA-05 | Two browsers; returning session after 30 min | Two browser IDs; new visit after timeout |
| QA-06 | One initial plan with three recommendation calls | Exactly one successful generation |
| QA-07 | Pathway switch, repeated event, network retry | No duplicate completion or feedback |
| QA-08 | New deliberate plan generation | New generation counted, same distinct browser counted once |
| QA-09 | Invalid or failed plan; failed PDF parse | Correct sanitized failure category; no false completion |
| QA-10 | UTM links, direct, unknown, malicious value | Correct allowlisted attribution; no unsafe arbitrary string persisted |
| QA-11 | Date ranges, timezone/DST, no data | Correct boundaries/denominators; zero denominator N/A, clear empty states |
| QA-12 | Feedback rating, optional comment, issue-only | Valid submissions saved; ratings exclude unrated; duplicates prevented |
| QA-13 | Feedback after failure and pathway change | Accessible before success; no accidental prompt reset or repeated submission |
| QA-14 | Admin authentication | Missing/invalid credentials rejected; valid header works; query-string key rejected; all exports/moderation protected |
| QA-15 | Stored XSS, oversized payloads, unexpected fields, rate-limit, CSV formula | Safe rejection/escaping; no script execution or formula injection |
| QA-16 | Analytics DB unavailable | Core planner continues; admin shows unavailable, not fake zero data |
| QA-17 | Migration on copy of populated legacy DB | Users/feedback and row counts preserved; migration idempotent; rollback documented |
| QA-18 | Persistence across simulated restart | Analytics data remains when using durable DB; verify actual Render config separately after approval |
| QA-19 | Test data exclusion | Default production view/export excludes QA data |
| QA-20 | Data minimization | Inspect events, logs, exports: no transcripts, filenames, grades, full referrer/query strings or secrets |
| QA-21 | Mobile and desktop; keyboard/screen reader | Dashboard and feedback usable; no overlaps or clipped text |
| QA-22 | Admin cache/service worker/logout | Admin responses never cached; logout clears credential state |
| QA-23 | Session funnel and source conversion | Numerators/denominators consistent, no double count, no counts greater than eligible cohort |
| QA-24 | Legacy data + analytics availability | Historical limitations clearly labeled; no retroactive invented data |

Where staging/PostgreSQL or browser tests are not possible locally, document the missing test explicitly and provide a repeatable manual verification checklist. Do not bypass failing tests.

### 12. Deliverables

1. Initial audit and implementation plan, identifying actual repository files and any differences from the December 21 baseline.
2. Working code changes, migration(s), frontend tracking and feedback, protected dashboard and CSV/monthly report.
3. Updated example environment configuration (no real keys), privacy notice, README and deployment instructions.
4. New regression tests plus a test report listing executed commands, counts, failures, skipped tests and limitations.
5. Short change log, security/privacy considerations, rollback and data migration instructions.
6. Render deployment checklist: verify actual database, backup legacy data, configure durable DATABASE_URL and new admin key, stage smoke tests, verify persistence across redeploy, check metrics using authorized QA mode, confirm no production data lost.
7. Campaign link list for the initial outreach channels.
8. Explicit list of any owner approvals or production validation tasks still pending.

Stop before deploying, purchasing infrastructure, modifying production data, or executing destructive operations. Request owner confirmation for such actions. Report choices made, what was actually tested, and outstanding risks. Keep implementation focused: do not add social login, student profiles, ad tracking, AI analytics, or unrelated planner features.

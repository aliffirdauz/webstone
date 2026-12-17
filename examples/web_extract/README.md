# Web Extract: structured field extraction

## Published datasets

Dataset selection, sample size and extraction methods are independent. The shared
HF lock selects an immutable edition; each edition declares its own population.
The following research distributions are public. An authorized `HF_TOKEN` is
needed when using a private source repository.

| Dataset selection | Hugging Face repository | Current pages | Provider input |
| --- | --- | ---: | --- |
| `expanded-swde` | [Expanded SWDE](https://huggingface.co/datasets/Lexmount/LexBench-Expanded-SWDE) | 210 | Public frozen-page URLs |
| `newsxlm` | [NewsXLM](https://huggingface.co/datasets/Lexmount/LexBench-NewsXLM) | 189 | Public frozen-page URLs |
| `liveweb-ie` | [LiveWeb-IE](https://huggingface.co/datasets/Lexmount/LexBench-LiveWeb-IE) | 200 | Original live URLs |

```sh
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli datasets
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli \
  --home /absolute/data/expanded-swde prepare --dataset expanded-swde
```

Preparation downloads the locked archive, verifies its complete file inventory,
checks the task and reference qualifications, and builds inputs for the existing
`records` adapter. It makes no provider calls. The prepared profile records the
repository, full HF commit, archive hash and task-definition hash. The same verified
cache works offline with `HF_HUB_OFFLINE=1`. Existing measured cohorts remain bound
to their original inputs and execution versions.

Use `make pin-dataset DATASET=newsxlm REV=FULL_HF_COMMIT` to select a new published
edition. Previously recorded editions remain selectable with
`prepare --dataset newsxlm --revision FULL_HF_COMMIT`. Dataset names carry no size;
the selected commit determines the pages and references. Each distribution keeps
the upstream name, attribution and license. LiveWeb-IE remains restricted to
non-commercial research; NewsXLM's original website rights are not replaced by a
project license.

Select participants separately with `plan --methods METHOD_ID ...`. Any registered
complete extraction API with arbitrary-schema support can enter these datasets;
the pipeline rejects product-only interfaces for non-product tasks. The registry
does not limit these datasets to the three methods used in the first comparison.
For frozen-page datasets, use `host` below before creating the plan. LiveWeb-IE
retains independent before/after source checks and never uses a frozen-page host.

To add a source, register its repository under `cards/metadata.json` with
`evaluation_track: web-extract` and `adapter: records`, publish a shared
`DatasetRelease` with a portable `source-qualified-extraction-cohort/1` definition,
its referenced files and a default population, then run `pin-dataset`. Discovery
and preparation use that registration; no dataset-specific runner is needed.
New participant integrations extend the existing provider registry and its
protocol tests. A new dataset or a larger edition does not require provider code.

## Zyte product extraction

Evaluate complete extraction APIs on the 140 archived product pages in
[Zyte's product extraction benchmark](https://github.com/scrapinghub/product-extraction-benchmark).
Frozen inputs are distributed through
[Product extraction benchmark (Zyte)](https://huggingface.co/datasets/Lexmount/LexBench-Zyte-Product-Extraction).
The shared [data lock](../../src/harness/benchmarks/data-lock.json) selects its full
commit and archive/file hashes. The upstream commit and original scorer are pinned in
[`zyte-product-extraction.json`](../../src/harness/benchmarks/cards/zyte-product-extraction.json).
The dataset contains all original compressed HTML and labels, separate source-qualified
annotations and their correction ledger, and the unchanged upstream evaluator.
Scores and provider outputs are kept outside the dataset. Preparation uses the
shared cache, works offline after download, and preserves existing hash-bound inputs.

## Scope and naming

Web Extract measures structured field extraction from archived pages or live URLs: the caller
requests fields such as price, stock or author, and the service returns field values.
Web scraping is the broader term for collecting website data; extraction is the
part measured here. [Zyte calls it automatic extraction](https://docs.zyte.com/zyte-api/usage/extract/index.html).
[Firecrawl calls it structured extraction](https://github.com/firecrawl/firecrawl/blob/main/apps/js-sdk/firecrawl/README.md).
[Browserbase exposes schema-based JSON through Fetch](https://www.browserbase.com/blog/introducing-authenticated-fetch).

Vendor products keep their official names, such as
[Bright Data Web Scraper API](https://github.com/brightdata/skills/blob/main/skills/bright-data-best-practices/references/web-scraper-api.md).
Web Extract names this benchmark track. Source URLs, SDK names and quoted text
remain unchanged.

The maintained module is `harness.web_extract`, the certified track is
`--track web-extract`, and the optional dependency group is `web-extract-eval`.
Existing evidence remains at its original location; pass `--home` to use it.
The data-lock key, generated formats, report labels and examples all use
`web-extract`. Original source identifiers remain in the
[migration provenance](../../src/harness/benchmarks/code-migration.json), locked
historical editions and third-party citations. Archived inputs stay readable;
new files use the canonical format names. No legacy command alias is registered.

## Prepare and reproduce

### Page-specific query catalogs

The `queries` benchmark adapter accepts independently authored
`web-extract-query-catalog/1` inputs. It reuses the track's preparation, native
method collection and `score` stages. It does not use SWDE page-hit matching or
product-only fields to decide whether a query was answered correctly.

Prepare original-URL requests from the default catalog in the pinned LexBench
Web Extract edition:

```sh
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli \
  --home /absolute/data/query-live prepare --benchmark queries --unit query --live-recheck
```

The [data lock](../../src/harness/benchmarks/data-lock.json) selects the catalog
and preserves earlier editions. To reproduce an earlier live-query run, add
`--revision FULL_HUGGING_FACE_COMMIT` and use a separate data home. For an
explicit local catalog, use `--source /absolute/path/to/catalog.json`.

Use `--unit page` for one combined request per page. Preparation uses the
catalog alone. Preflight and collection send the catalog's original URL, query
and schema without fetching the page themselves. They score responses against
the frozen dataset references and save live runs as diagnostic measurements,
not source-qualified certificates. When authoring or revising references, call
`harness.web_extract.queries.qualify_live` from Python; it is not an execution
prerequisite.
For a smaller run, pass `--page-id ID` for each selected page. The prepared
dataset records that selection and the hash of the full input catalog.

For live cases that need browser rendering, add `--extra headless-eval` to
preflight and run. Install Chromium once with
`uv run --frozen --extra headless-eval playwright install chromium`.

Use `frozen.json` for snapshot execution. Snapshot preparation and the
archived-evidence workflow require the files listed in `source-inputs.json`.

A catalog records each page's explicit `url`, source task IDs, observed content
kind, primary regions and required characteristics. Each query has its own
instruction, closed JSON Schema, typed `answer`, source evidence and
`selection.region_id`/`selection.rationale`. Provider inputs always contain the
URL, query and schema; answers and qualification evidence stay separate.

Choose the question from the page's primary content and source characteristics.
Article tasks extract facts or records from the article body. Product tasks ask
for relevant attributes such as price, currency, variants or stock, when actually
present. Table/feed tasks preserve record relationships. A dynamic task targets
substantive primary content that requires JavaScript, including client-rendered
documentation, API examples and records. Headings and loading indicators alone
do not qualify. An inline script containing all answers is an **embedded-state**
source, not sufficient evidence of JavaScript-required acquisition.

Keep the original source track and category as provenance. Derive each Web Extract
page's acquisition characteristics from its own primary-content evidence. When
they differ, bind a correction receipt and propose the upstream correction through
a dataset PR. Count only independently demonstrated JavaScript-dependent tasks
in the JavaScript-required cohort.

Inventory an existing locked population without dropping difficult pages:

```sh
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli \
  source-inventory --dataset webfetch --population content-scopes-530 \
  --output /absolute/data/source-inventory.json
```

Author a page's independent questions once, then select the actual request unit:

```sh
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli \
  --home /absolute/data/query-draft prepare --benchmark queries \
  --source /absolute/data/catalog.json --unit query --draft
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli \
  --home /absolute/data/page-draft prepare --benchmark queries \
  --source /absolute/data/catalog.json --unit page --draft
```

`query` emits one request per question. `page` composes one instruction and a
schema whose properties are the exact query IDs, with each original query schema
nested below its ID. The result is `{"query_id": {...}, ...}`. It is an actual
request composition change and needs its own measurements. Do not maintain a
second answer set or relabel standalone measurements as combined calls.

An authored query may declare a nonempty `execution_hold` reason while its
independent source or execution input is incomplete. Normal preparation, including
`--live-recheck`, rejects a selected held query before source access or output
creation. Draft preparation preserves the query, answer and hold, and lists the
holds in its preparation receipt. This does not alter scoring of saved evidence.
Clear a hold only through a reviewed dataset revision that supplies its missing
authority; do not replace historical answers with later live-page values.

When the task itself is redesigned, give its replacement a distinct query ID in
a new catalog. Its correction receipt names `previous_query_id` and binds the
retained `before_catalog_path` and hash. The publisher verifies that reversing
the declared changes restores that exact original catalog. Historical answers
and scores belong to the old task; a replacement is not a scoring correction.

Draft preparation writes `catalog.json`, input-only `requests.json` and a
`preparation.json` receipt. It makes no provider calls and cannot enter the
collection/certification boundary. Use `source-inventory --catalog` to bind the
authored questions to the original source IDs, retaining all remaining source
tasks as pending. Repeat `--catalog` for disjoint execution scopes, such as live
URLs and executable snapshots. Assign each source task once in that inventory;
the snapshot mirror of an existing live task is an alternative execution scope.
Dataset definitions and generated drafts stay outside Git.

Runnable preparation omits `--draft` and requires a source-qualified catalog with
`input_mode: "snapshot"` or `input_mode: "live"`. With archived evidence,
each `source` names the original `input`/`sha256`, its annotation status and,
where applicable, separate `rendered_input`/`rendered_sha256`. Every selected
region must be primary and cover the declared characteristics. Each answer leaf
needs a source lexeme and scoped locator; null/no-match answers need an empty
selection inside the complete target region. Every question also needs a
schema-valid, rejected page-shell or missing-characteristic answer control.
Arrays of objects bind each answer record to one source record using
`evidence.record_regions`: a JSON Pointer maps to its primary `target_index` and
relative `selector`. Field evidence is checked inside that record, so a value in
another row cannot qualify a wrongly associated reference answer.

When HTML comes from a JSON response, `source.representation` binds that response's
`input` and `sha256`, plus `identity_path` and `body_path`. Each path is a nonempty
list of object keys or array indices, such as `["documents", 0, "url"]`.
Qualification requires the selected identity to equal the original page URL and
the selected body's UTF-8 bytes to equal the frozen HTML. Preparation copies the
response into private reference files, so relocated inputs retain this check.
The fixture server exposes the HTML without exposing the reference response.
Record the authority URL and capture method separately. An excerpt supports only
questions whose requested facts are fully present; original live-URL access and
full-document coverage remain separate qualification decisions.

For a complete list or table, bind its source collection with
`evidence.scope_checks`. Each check contains a relative XPath `selector` and
`text_sha256`, an exact node `count`, or both. An optional `target_index` selects
one primary target; omitting it checks all primary targets in source order,
including newly added ones.
Hash the selected nodes'
DOM text joined with spaces, collapse whitespace runs to single spaces, trim the
result, and encode it as UTF-8. The SHA-256 must match during qualification.
This detects extra, missing or reordered records even when every old answer
still appears. Changes outside the selected collection leave that check intact.
A successful source observation with a changed collection stops collection
before historical-reference fallback. JavaScript-dependence checks use the
answer evidence independently of these scope hashes.
A named record can use the same checks to preserve its full context and reject
duplicate matches or changed meaning when old value tokens remain present.
For attribute-only collections, check the element count and hash the relevant
attribute nodes. An extra empty `<source>` element otherwise changes no DOM text.
Within each source element, attribute nodes are ordered by their expanded names
before hashing; their spelling order in HTML does not matter. Source elements
retain document order. Use the same normalization as
`harness.web_extract.queries.source_scope_text` when generating attribute-scope hashes.
When one source node represents each answer item, use `array_pointer` instead of
a literal count to bind the selected population to that answer array's length.
For example, `{"selector": ".//li", "array_pointer": "/variants"}` rejects a
reference that omits a list item even when every included value has evidence.
The pointer uses JSON Pointer escaping. Keep the text or attribute hash as well
when source order and record content must remain unchanged.

Source qualification parses raw HTML and retained body fragments as complete
documents. A retained `<body>` therefore keeps browser paths such as
`/html/body/main`; parser-generated fragment wrappers are not source regions.

Native PDF, DOCX and plain-text documents use original live URLs. Declare
`source.media_type` as `application/pdf`,
`application/vnd.openxmlformats-officedocument.wordprocessingml.document` or
`text/plain`. The original bytes and their `source.sha256` remain the input.
`harness.document_text.document_view(raw, media_type, encoding="utf-8")` returns
the reference view bytes and extractor identity. Save their SHA-256 and identity
as `source.view.sha256` and `source.view.extractor`.
Prepared live references retain both values. Live qualification rejects a changed
decoded view even when all old answer facts remain. A metadata-only change that
produces the identical view is accepted. Older prepared native cohorts missing
the view digest must be prepared again before new live calls; saved answers and
measurements keep their original bindings.

Evidence selectors address this deterministic view's `//main[@id='document']`.
PDF sections identify pages with `data-page` and extracted lines with `data-line`;
DOCX sections identify package
parts with `data-part` and preserve table rows, cells and horizontal/vertical
merges as `colspan`/`rowspan`. Headers, footers and notes follow actual document
relationships; unreferenced package parts do not provide evidence.
Unsupported Strict WordprocessingML, embedded `altChunk` content, legacy merges,
leading-gap layouts,
mutually exclusive `mc:AlternateContent` representations and unresolved tracked
revisions fail qualification. Plain-text paragraphs
have `data-block` identifiers and retain their line breaks. The extractor identity
binds its implementation hash and, for PDF, the installed pypdf version. Text
documents can declare `source.encoding`. Qualification verifies the view and
checks every requested fact against it; live checks regenerate it from newly
fetched original bytes. Prepared documents keep their real extensions under
`inputs/`. Collection sends the original URL, query and schema through the
method's native URL route. HTML snapshot hosting remains a separate input mode.

PNG, WebM and MP4 sources support file and stream metadata through `ffprobe`,
which must be available on `PATH` during source qualification. Their reference
view records dimensions, codec names, video frame-rate fractions and available
audio channel/sample-rate fields. Container duration is recorded in seconds when
the file provides it. Stream sections carry `data-stream` identities; their
`data-field` elements keep video and audio attributes associated with the right
stream. Missing metadata stays absent. These tasks measure file specifications;
visual descriptions, speech and events within a video need separate annotations.
The view identity binds the metadata projection contract and its implementation.
Equivalent decoder builds qualify when they reproduce the pinned view bytes.
Decoding uses a local copy of the original bytes, disables network protocols and
has a 15-second deadline. Prepared inputs retain their native file extensions.

Numbers keep their precision through catalog loading, schema delivery, saved
references and offline scoring. Numeric strings remain strings.
JavaScript-required answer data must be absent before rendering and supported by
the independent rendered capture. An empty placeholder may exist in the original
HTML; answers already available in static content or embedded state do not prove
JavaScript dependence. This includes JSON objects or arrays serialized inside
other JSON values. Embedded-state checks preserve record associations, order and
duplicate counts. Rendered qualification references are hash-bound under
`references/`, separately from publishable input HTML and assets.

For new JavaScript-required annotations, retain the initial response and DOM from
one browser navigation. Set
`source_verification.browser_observation.retain_initial_document: true` in the
case passed to `webfetch headless-observations`. The observation includes
`initial_document`: the response URL, status, content type, base64 body, byte
count, body hash and rendered HTML hash. Response bodies are limited to eight MiB.
The browser records the active main frame and document loader identities before
and after the DOM snapshot, and retains that loader's network response. History
URL updates remain valid. After a client redirect or reload, the capture uses the
new active document's response; a response from the previous document cannot
qualify it. `same_document_url` separately records whether the response URL still
matches the document's current URL. CDP text responses are retained as UTF-8;
`encoding` distinguishes them from binary response bodies.

Save that observation JSON and bind its path and hash through
`source.navigation_capture: {"input": "captures/page.json", "sha256": "..."}`.
Use its decoded initial body as `source.input` and its `outer_html` as the rendered
reference. Preparation verifies both against the observation and copies the
receipt into private references. Live qualification requests the same capture
and reuses its initial response through the shared source-check stage, avoiding
a second HTTP request whose session, content or price might differ. Participant
inputs remain URL, query and schema. Historical paired captures remain readable;
they do not establish this stronger acquisition proof.

Snapshot hosting blocks scripts by default. Static snapshots must contain every
answer in their served HTML; a private rendered capture cannot supply missing
content. A flattened rendered snapshot measures extraction from that saved content.

A frozen JavaScript snapshot declares `"snapshot_execution": "javascript"`
on its page in a snapshot-mode catalog. Inline its script and style dependencies
or bind them through the page's `assets`, and fix random seeds and data clocks
in the input. Bundled resources require an `asset_scope`, a stable identifier
shared by that page's query and page requests. Resource URLs use
`assets/<asset_scope>/<name>` relative to the input. Each asset declares its
`name`, source `input` and `sha256`; preparation rejects missing or changed bytes
and conflicting resources in a shared scope. Keep the original website URL
in `page.url`; `source.input_url` identifies the replica used for the retained
same-navigation raw/rendered capture. Both captures and the original URL remain
in the prepared evidence. Preparation still checks that the answers require
JavaScript and rejects pre-rendered answers and embedded answer payloads.
The embedded-state check also inspects bundled scripts.

Snapshot identity includes the execution policy as well as the input bytes.
Declared executable inputs can run inline scripts and their frozen local
resources. Applications that compile examples dynamically can declare
`"snapshot_execution": "javascript-eval"`. That policy also permits `eval`;
ordinary `javascript` snapshots keep it blocked. Both policies block external
origins. The local `serve` command exposes only frozen HTML and declared assets,
and snapshot packages apply the same execution policy. Remote input qualification
checks the response policy before admitting calls to an executable snapshot.
Executable snapshots measure
JavaScript acquisition from that frozen version; live runs measure the original
website. Frame tasks currently require the existing live-document route.

Keep live URLs and snapshots as separate execution scopes. A live run must call
the original URL and independently check the declared answer region before and
after collection, within its frozen freshness policy. Changed answers need a new
reference revision and execution scope. A snapshot binds the served bytes and
assets, alongside its original URL and observation evidence. Both units compile
from the same frozen questions, schemas and answers; each unit needs its own plan
and physical calls. Formats without a native qualification contract stay in the
source inventory. Native document and media tasks retain their original file
URLs and bytes throughout preparation and collection.

Live preparation retains the same scoped evidence and typed reference checks as
snapshot preparation. Collection uses the existing live-source checker with the
query adapter's evidence contract. If a source requires rendering, its page also
declares a completion condition, for example
`"live_observation": {"selector": ".quote", "minimum": 10}`. This condition uses
CSS syntax and must describe the initial content needed by the question. The
optional `headless: false` selects a visible Chromium window for independent
source checks; it requires a desktop display. The default is headless. This
source-check setting is recorded in the observation and does not change any
participant's request or browser configuration. An optional `locale`, such as
`"en-US"`, fixes the reference browser's language and locale-dependent text
formatting. The saved capture and live source checks must use that same locale.
Request calendar components as integers when display formatting is irrelevant
to the task. The
shared Web Fetch observer captures the current rendered HTML once per page per
source check; the query adapter verifies it against the current raw HTML and
records both hashes. Install the `headless-eval` extra for these source checks;
`CHROME_PATH` may select an existing browser in the execution environment.
A changed answer stops collection. An incomplete capture requires the explicit
historical-reference policy below to proceed.

For content inside a visible, direct same-origin iframe, add `frame_selector` to
`live_observation`, for example
`{"frame_selector": "#catalog", "selector": ".product", "minimum": 10}`.
The completion selector and evidence locators then address the child document.
The shared observer retains both documents, binds the child's frame and loader
to its parent, and verifies that its initial request matches the selected iframe
destination. The catalog and participant request keep the original parent URL.
Nested, cross-origin, hidden or ambiguous frames fail qualification. A child
document alone cannot serve as a snapshot of this frame task. Frame embedding
does not by itself prove JavaScript dependence; that claim still requires the
separate initial-response check.

An optional `live_reference_policy` with `maximum_observation_age_seconds`
(at most 86,400) permits a previously verified, hash-bound observation to support
a temporarily inaccessible source within that declared window. Its receipt
retains the failed current checks and reference age. Rendered sources revalidate
both saved captures and their hashes; the current DOM is kept as a separate
observation. A successful current check showing changed content overrides the
fallback, including when the raw-HTML request is blocked. Without this policy, unavailable
source checks stop the run. Freeze this choice before participant calls.

Qualified inputs use the existing `plan`, `preflight`, `run` and `score` commands.
Each compiled question reaches the schema field descriptions and the API's
documented native prompt or instruction field when that channel is available.
Saved request receipts identify both instruction carriers. Fixed field-list
cohorts retain their existing instruction protocol. Changing the unit creates a different prepared cohort and
frozen execution plan. Report-template views for this answer format are not yet
supplied by this adapter; query results must not be rendered as field-list scores.

Acceptance is deterministic: strict native JSON, schema validity and exact
typed-answer equality under declared normalization. Whitespace normalization is
the default for text; identifiers can select literal matching. Arrays retain
order unless their JSON Pointer explicitly selects unordered comparison; either
mode retains record relationships and duplicate multiplicity. All requested
object keys are required and extra keys rejected. Scalar absence is `null`, no
matching records is `[]`, and unknown reference coverage remains unavailable.
Schemas use Draft 2020-12. Local references and anchors must target declared
schema locations; external references are rejected in every branch. Each nested
query keeps its own reference scope when combined in a page request.
The current contract rejects model-judge configuration rather than silently
calling a model. Use objective questions with explicit answers; a future semantic
judge needs its own frozen rubric, evidence and unresolved-judgment policy.

Scoring always returns atomic query verdicts, query accuracy, page-average query
accuracy, fully correct page rate and actual request acceptance. A wrong child
answer does not erase correct siblings in a parseable combined response; an
invalid request envelope prevents a fully correct page. Unparseable output loses
every child in that request. Costs and timings belong to physical requests and
are not duplicated across child queries. Keep query and page execution results
separate, with the same frozen question population.

The offline public-boundary tests in `tests/web_extract/test_queries.py` exercise
both request units, primary-content admission, raw/rendered feature controls,
native JSON framing, typed answers, source inventory and the existing collector.

```sh
uv sync --frozen --extra web-extract-eval --extra test
uv run --frozen python -m harness.benchmarks.data web-extract
uv run --frozen python -m harness.web_extract.cli prepare
uv run --frozen python -m harness.web_extract.cli reproduce
```

The default data directory is `~/.webstone/web-extract/`, configurable through
`WEBSTONE_DATA_HOME`. Evidence, report content and report-instance profiles stay
outside Git. Runtime API credentials come from the repository `.env`; variable names
are documented in `.env.example`. Never include credentials in a profile or report.

Reproduction downloads the three hash-pinned upstream saved predictions separately
when absent. They are historical comparison evidence, not public dataset inputs.
New provider runs use the same
price, SKU and stock labels and original evaluator. Price and SKU require the
original scorer's exact normalized values. Missing output contributes to recall;
HTTP success alone does not establish extraction success. Bootstrap dispersion is
reported as the upstream standard deviation, not a 95% confidence interval.
Historical predictions are separate from new measurements.

## Participants and inputs

| Method ID | Complete interface | Input |
| --- | --- | --- |
| `cloudflare-json` | Browser Rendering JSON | Uploaded HTML and JSON Schema |
| `firecrawl-json` | Scrape JSON | Frozen HTTPS URL and JSON Schema |
| `scrapegraph-extract` | Hosted Extract | Uploaded HTML, instruction and JSON Schema |
| `scrapfly-product` | Product Extraction | Raw uploaded HTML |
| `oxylabs-json` | Web API JSON | Frozen HTTPS URL and JSON Schema |
| `zyte-product` | Product extraction, `userHtml` | Uploaded HTML with original URL as context |
| `diffbot-product` | Product API POST | Raw uploaded HTML with original URL as context |
| `browserbase-json` | Native JSON extraction | Frozen HTTPS URL and JSON Schema; built-in extraction |
| `mrscraper-json` | Scrape JSON, `general` agent | Frozen HTTPS URL and JSON Schema in the prompt |

The hosted API cohort uses each provider's built-in extraction. Browserbase JSON
uses only the Browserbase API key. The separately registered hosted Stagehand route
uses its Model Gateway and needs a project ID; it does not read an OpenAI key.
Self-hosted configurations use a separate model and are described below. Bright
Data's site-specific extractor remains a candidate, but is outside arbitrary-schema
cohorts because it requires a supported site-specific extractor. Browser infrastructure
alone does not supply the requested field values.

New cohorts give every native API the same public URL for each frozen page.
Each dataset has its own hosting service. Webstone can find and reuse a
Cloudflare deployment (the default) or verify a service hosted elsewhere:

```sh
# Check HF latest and find a matching deployment in your Cloudflare account.
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli \
  --home /absolute/data/DATASET host \
  --output /absolute/data/snapshots.json

# Alternatively, use your own public service.
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli \
  --home /absolute/data/DATASET host --provider external \
  --base https://your-service.example/frozen \
  --output /absolute/data/snapshots.json
```

Cloudflare reads `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` from the
repository `.env`. Colleagues with access to the same account and Pages projects
find the same deployment. Read permission is enough to reuse one; creating or
updating a deployment also needs Pages write permission. Registered project names
are resolved through the dataset registry; `--project` overrides that selection.
At entry, the host command resolves HF latest to a full commit and compares its
original HTML inventory with the prepared dataset. Use `--revision HF_COMMIT_OR_TAG`
to select another HF edition; its full resolved commit is frozen in the result.
Discovery searches historical Cloudflare deployments as well as the current one.
Each managed snapshot has one public `snapshots.json` declaring the HF dataset
repository, full source commit and complete HTML/file inventory hashes. Discovery
uses this manifest to identify the dataset version. On first use, it also hashes
every served page and resource. The verified deployment ID and whole-input hash
are cached under the configured data home; later runs reuse that proof only after
Cloudflare confirms the same immutable deployment. Concurrent first users share
one audit, and static downloads reuse network connections. The result
records both the selected HF commit and the snapshot's source commit; an identical
HTML inventory allows reuse across metadata-only HF revisions. Snapshots without
this declaration require an approved new deployment. Matching inputs are
reused without uploads or provider calls. If hosting is missing or differs, the
command writes a deployment proposal and makes no remote changes. After approval,
run the same command with `--approve-plan /absolute/data/approved-proposal.json`
and a fresh output path. A changed HF commit or Cloudflare deployment invalidates
the proposal before any write. The deployment is checked before it can be used.
A new HTML version gets a new immutable deployment URL. Earlier cohorts retain
their original URLs and input protocols. External services require no Cloudflare
credentials. Their first binding checks every page against the frozen HTML, even
when they expose a matching manifest; the manifest alone is a claim by that host.

Use the generated binding in `plan --snapshots`. URL-capable interfaces receive
the same case URL; upload-only interfaces receive the identical frozen HTML and
can share the plan. A plan containing only upload-only methods can omit the binding. Before and after calls, managed Cloudflare snapshots use
the frozen whole-dataset manifest and its hash; a changed manifest blocks certification.
External hosts additionally have every selected page hash-checked before and after calls.
An unconfirmed Cloudflare binding follows the same byte checks. The management API
must confirm the immutable deployment identity, and a complete byte-verification
proof must bind that deployment to the selected input inventory, before a
whole-manifest check can replace HTML and resource downloads. A new deployment
or changed inventory requires another byte check.
Page-by-page verification remains an explicit byte-audit command and is not used
to identify a managed snapshot version.
Keep raw HTML, original benchmark names, sources and licenses; exclude reference
answers, API responses and credentials from public hosting. New Cloudflare
packages block scripts and external resources through response headers; earlier
deployments retain their recorded serving behavior.

Hugging Face keeps the authoritative input files. An optional `snapshots.json`
records the public URLs and matching hashes without replacing those files.
`snapshots-publish` compares the pinned HF originals with a complete online
verification receipt, then opens a PR containing the binding and dataset-card section.
A proposed binding returns `state: review_pending` and `pr_revision`, which is not a dataset pin. An unchanged binding already on main returns `state: active` and its `revision`. A proposal becomes active only after a maintainer merges the reviewed PR. This command cannot update main or create a tag.
A mismatch prevents publication. Use a full HF commit when downloading a binding;
a later HTML change requires a new deployment and a new HF commit. Running
cohorts do not follow moving aliases or auto-update their inputs.

The [snapshot index](https://lexbench-snapshots.pages.dev) is an optional navigation
page. Dataset discovery and evaluation do not depend on it. `snapshots-build`,
`snapshots-verify` and `snapshots-index` expose the package, verification and
navigation stages for other hosting workflows.

## Compare model backends

For an existing GPU host, use a separate Ollama installation and model store when
the installed service cannot load the selected model. Take `OLLAMA_RELEASE`,
`OLLAMA_ARCHIVE_SHA256` and exact model tags from the frozen experiment inputs.
The following Linux setup leaves the existing service and its models in place:

```sh
MODEL_ROOT="${MODEL_ROOT:?Set a directory on the model data volume}"
mkdir -p "$MODEL_ROOT/runtime" "$MODEL_ROOT/models"
curl --fail --location \
  "https://github.com/ollama/ollama/releases/download/${OLLAMA_RELEASE:?}/ollama-linux-amd64.tar.zst" \
  --output "$MODEL_ROOT/runtime.tar.zst"
printf '%s  %s\n' "${OLLAMA_ARCHIVE_SHA256:?}" "$MODEL_ROOT/runtime.tar.zst" | sha256sum --check
tar --zstd --extract --file "$MODEL_ROOT/runtime.tar.zst" --directory "$MODEL_ROOT/runtime"
OLLAMA_HOST=127.0.0.1:11435 OLLAMA_MODELS="$MODEL_ROOT/models" \
  OLLAMA_NUM_PARALLEL=1 OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_CONTEXT_LENGTH=20000 \
  OLLAMA_LOAD_TIMEOUT="${MODEL_LOAD_TIMEOUT:-5m}" \
  OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 OLLAMA_NO_CLOUD=1 \
  "$MODEL_ROOT/runtime/bin/ollama" serve
```

In another terminal, pull each declared tag with
`OLLAMA_HOST=127.0.0.1:11435 "$MODEL_ROOT/runtime/bin/ollama" pull "$MODEL_TAG"`.
Keep the listener private. For a long collection, give the SSH forward an owned
control socket so it outlives the invoking terminal or tool session:

```sh
MODEL_SSH_SOCKET="${MODEL_SSH_SOCKET:?Set an absolute path for this run's control socket}"
ssh -fN -M -S "$MODEL_SSH_SOCKET" -o ControlPersist=8h \
  -o BatchMode=yes -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
  -L 19435:127.0.0.1:11435 "$MODEL_SSH_TARGET"
ssh -S "$MODEL_SSH_SOCKET" -O check "$MODEL_SSH_TARGET"
```

After collection, close that forward with
`ssh -S "$MODEL_SSH_SOCKET" -O exit "$MODEL_SSH_TARGET"`.
Freeze `/api/version` and
`/api/tags` identities before calls, and check actual GPU layer placement in the
server log. Existing workloads remain part of the declared host conditions.

Use `model-compare` for a model-only streaming diagnostic. It supplies the same
frozen page text, instruction and JSON Schema to each configuration. Reference
answers stay outside the request. These results describe model extraction from
the supplied text; they do not replace native extractor scores.

The external plan declares cases, text hashes, model parameters, ordered physical
calls, deadlines, execution resources and a wall-time budget. Controlled Ollama
configurations also bind the server version and installed model digest. Read
credentials from the repository `.env` through each model's `key_env`.
Auxiliary HTTP requests have total wall deadlines: 10 seconds per runtime/weight
verification request, 180 seconds per model load, and 5 seconds per telemetry
request. A model's `auxiliary_timeouts` mapping may override `verification`, `load`
and `telemetry` with finite positive seconds; these settings remain bound during
recovery. Measure cold loading on the selected model volume before freezing those
limits. A slow disk may require both a longer `auxiliary_timeouts.load` and a
matching `MODEL_LOAD_TIMEOUT`; these preparation limits do not extend the model's
generation deadline. Telemetry expiry retains the completed inference and records its own
elapsed time. Error responses retain a redacted body of at most 16 KiB so quota
and account-permission denials stop admission.

Freeze sampling parameters from each model's official guidance before collection;
a shared temperature of zero can cause repetitive generation on some models.
Declare the common time and output-token budgets separately from these native
settings. Diagnose repetition or exhausted output budgets before interpreting
latency as a hardware limitation. Preserve any corrected configuration's earlier
calls and replace its complete declared scope rather than retrying selected cases.

```sh
uv run --frozen python -m harness.web_extract.cli model-compare \
  --plan /absolute/data/model-plan.json --output /absolute/data/model-run --phase preflight
uv run --frozen python -m harness.web_extract.cli model-compare \
  --plan /absolute/data/model-plan.json --output /absolute/data/model-run --phase comparison
uv run --frozen python -m harness.web_extract.cli --home /absolute/data/zyte model-score \
  --plan /absolute/data/model-plan.json --run /absolute/data/model-run \
  --contract /absolute/data/case-contract.json --stage validation \
  --output /absolute/data/model-scores.json
```

Preflight records initialization separately and binds the shared execution-budget
assessment. A malformed answer remains a quality failure; it is not a readiness
exclusion. Every call retains elapsed time and raw stream events. First output,
first answer and successful JSON completion each have their own observed counts;
failed requests retain elapsed time without a JSON-completion milestone.
A completed success or failure is reused on resume.
To extend a completed model study, freeze only the additional configurations in a
new plan and run directory. Reuse the original case contract and bind the existing
baseline plan, call index and scores by hash; do not include baseline calls in the
new plan. Predeclare thinking modes and sampling parameters before collection.
Show historical and supplemental collection windows beside their latency metrics.
Matched frozen inputs preserve the quality comparison. A contemporaneous speed
comparison needs a fresh, authorized baseline cohort. Preserve the existing full
SDK/API cohort when adding model-only evidence.
An unresolved in-flight call stops collection for reconciliation. Changed inputs,
weights, server versions or collector code require a new frozen contract.
Offline scoring verifies the complete selected case matrix, original request
bindings and retained response hashes. It uses the track's existing field rules,
keeps unavailable reference fields outside quality denominators, and reports
format validity separately from field accuracy. A validation partition remains
separate from the screening set used to choose configurations.
The synthetic scenarios in
[`test_model_comparison.py`](../../tests/web_extract/test_model_comparison.py)
exercise the request format, real streams, deadlines and independent resource lanes.

The model diagnostic reports value-level micro F1 over annotated fields, using
the same upstream field matchers as the native track. It is separate from the
SDK/API report's per-field product scores and official SWDE page-hit F1. Its
hash-bound contract preserves the held-out page text, reference exclusions and
reference revision; rebuilding a report never substitutes today's dataset or
fetches live pages. Model streams use the shared scheduler with protocol-specific
prepare/commit callbacks, not the native SDK row or certification format.

A connection outage stops admission after retaining the failed call. Resume does
not silently repeat it. For a proven connection refusal or interrupted chunked
stream, freeze recovery before making new calls. Run the repair's comparison
phase only when its call list contains comparison entries; a preflight-only repair
ends after its preflight command. Then continue the original phases before scoring:

```sh
uv run --frozen python -m harness.web_extract.cli model-repair-plan \
  --plan /absolute/data/model-plan.json --run /absolute/data/model-run \
  --output /absolute/data/delivery-repair-plan.json
uv run --frozen python -m harness.web_extract.cli model-compare \
  --plan /absolute/data/delivery-repair-plan.json --output /absolute/data/delivery-repair \
  --phase preflight
# Skip this command for a preflight-only repair.
uv run --frozen python -m harness.web_extract.cli model-compare \
  --plan /absolute/data/delivery-repair-plan.json --output /absolute/data/delivery-repair \
  --phase comparison
uv run --frozen python -m harness.web_extract.cli model-compare \
  --plan /absolute/data/model-plan.json --output /absolute/data/model-run --phase preflight \
  --repair-plan /absolute/data/delivery-repair-plan.json --repair-run /absolute/data/delivery-repair
uv run --frozen python -m harness.web_extract.cli model-compare \
  --plan /absolute/data/model-plan.json --output /absolute/data/model-run --phase comparison \
  --repair-plan /absolute/data/delivery-repair-plan.json --repair-run /absolute/data/delivery-repair
uv run --frozen python -m harness.web_extract.cli --home /absolute/data/zyte model-score \
  --plan /absolute/data/model-plan.json --run /absolute/data/model-run \
  --contract /absolute/data/case-contract.json --stage validation \
  --repair-plan /absolute/data/delivery-repair-plan.json \
  --repair-run /absolute/data/delivery-repair --output /absolute/data/recovered-scores.json
```

Recovery retains the original run and binds every predecessor hash, request,
configuration, timeout, execution policy and replacement. Scoring requires the
complete declared recovery, uses its final response even if it fails, and records
predecessor-plus-final execution time separately from final-call latency.
Unavailable timing remains unavailable. Completed answers, malformed JSON and
exhausted generation budgets are ineligible. A connection timeout stops collection
but needs delivery reconciliation before any new contract.

For later failures on other calls, repeat both repair flags in frozen order on
planning, collection and scoring. Earlier final responses remain fixed; each
logical result has at most one transport recovery.

## Freeze and run the full population

```sh
uv run --frozen python -m harness.web_extract.cli plan \
  --methods firecrawl-json \
  --concurrency 4 --execution-purpose quality \
  --snapshots /absolute/data/snapshots.json \
  --output /absolute/data/candidate.json
uv run --frozen python -m harness.web_extract.cli preflight \
  --profile /absolute/data/candidate.json --method firecrawl-json \
  --run-dir /absolute/data/preflight/firecrawl \
  --assessment-output /absolute/data/firecrawl-execution.json
uv run --frozen python -m harness.web_extract.cli plan \
  --methods firecrawl-json --concurrency 4 --execution-purpose quality \
  --snapshots /absolute/data/snapshots.json \
  --execution-assessment /absolute/data/firecrawl-execution.json \
  --output /absolute/data/full-cohort.json
uv run --frozen python scripts/run_certified_benchmark.py --track web-extract \
  --profile /absolute/data/full-cohort.json --method firecrawl-json \
  --run-dir /absolute/data/runs/firecrawl
uv run --frozen python -m harness.web_extract.cli score /absolute/data/runs/firecrawl
```

The comparison includes complete native extraction APIs.

Select `--methods lexmount-jev-json` to measure the Lexmount gateway's Jev JSON
mode. Set `LEXMOUNT_API_KEY` and `LEXMOUNT_PROJECT_ID` in the checkout's `.env`.
The adapter posts to `https://api.lexmount.com/v1/extract` with
`extract.format: json` and `extract.options.engine_preference: auto`. It sends
the case schema and task query through `extract.options.schema` and
`extract.options.instruction`, and scores the returned `result`. For live
cohorts, leave out `--snapshots` and use the prepared live input directory.

The method retains the historical JSON/auto request settings: the server request
timeout is capped at 60 seconds (or the shorter outer budget), while the shared
outer deadline defaults to 120 seconds. These are configuration limits, not a
claim about the hosted service's internal model or browser settings. A changed
configuration requires a separately declared measurement; retain prior evidence.


The candidate plan fixes the sample's configuration. `preflight` selects frozen
cases across domains, uses the same caller and scheduler as the full run, and
keeps its calls outside the measured cohort. New CLI plans require the bound
assessment before certified collection. A multi-method plan accepts repeated
`--execution-assessment` paths; each participant needs its own matching sample.
Reuse an assessment only when its input, route, runtime and execution policy match.

Run each participant once across the complete 140-case population. The plan binds
cases, input hashes, pacing, concurrency and retry policy before calls. New CLI
plans default to four in-flight calls per provider. A provider-mandated post-call
cooldown selects one in-flight call and records the reason. Choose capacities
from a measured preflight using the shared [execution contract](../../docs/benchmark-execution.md).
Self-hosted methods share their endpoint's frozen `service_worker_capacity`,
which caps the requested concurrency. A service-capacity 429 stops collection
as an infrastructure rejection rather than becoming a scored engine failure.
For isolated timing, select `--execution-purpose latency --concurrency 1` and give
`--serial-reason`. Quality-run timings describe the declared concurrent load.
A quota or permission
denial pauses collection. After access is repaired, repeat the same certified
command and directory: completed cases are retained, the blocked case may be retried
once, and both physical responses remain inspectable. The final response is scored;
there is no best-response selection or quality retry. The certificate is emitted
only after the complete scope and reference checks pass.

A native-field mapping correction can be scored from retained responses with
`score RUN --reproject --output /absolute/data/scores-revision.json`. This keeps
collected fields and original scores intact, runs paired stock-label controls,
and binds the reason, regression IDs, projection source hash and changed case IDs
in the separate assessment. No provider calls are made. Report selections must
bind that assessment's path and hash explicitly.

Native input preflights use the internal collector exercised by the fixture tests.
Only the certified entry point starts a publishable provider cohort. A changed
implementation cannot resume an unfinished run; finish it on its original commit.
Completed certificates remain readable without invoking the old runner.

## SWDE multi-domain extraction

The same preparation, certified runner and scorer support SWDE. The pinned
[SWDE card](../../src/harness/benchmarks/cards/swde.json) selects ten pages per
website across 80 websites and eight domains before any provider calls. This is
an 800-page subset of the original 124,291-page collection. Its
[public input distribution, LexBench-SWDE-800](https://huggingface.co/datasets/Lexmount/LexBench-SWDE-800/tree/1a53107d865085d00458301abb8077dd01a2e651)
contains unchanged HTML, original paths, checksums and source/license notices;
reference answers and provider outputs are excluded. The original project
license is Ms-RL; captured website content retains its publishers’ rights.

Preparation takes the original archive identified by the card and uses `bsdtar`
with 7-Zip support. On first use it downloads the evaluator from the pinned
Microsoft source URL and verifies its SHA-256 before unpacking any pages. Later
preparation can use the cached evaluator offline. An interrupted compilation
leaves the final dataset directory absent, so the same command can be retried.
Original annotations and evaluator stay in the local evidence directory.
Use a separate data directory for this benchmark:

```sh
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli --home /absolute/data/swde \
  prepare --benchmark swde --source /absolute/downloads/swde-source.tar.gz
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli --home /absolute/data/swde \
  plan --methods scrapegraph-extract \
  --concurrency 4 --execution-purpose quality \
  --snapshots /absolute/data/snapshots.json \
  --output /absolute/data/swde/candidate.json
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli --home /absolute/data/swde \
  preflight --profile /absolute/data/swde/candidate.json --method scrapegraph-extract \
  --run-dir /absolute/data/swde/preflight/scrapegraph \
  --assessment-output /absolute/data/swde/scrapegraph-execution.json
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli --home /absolute/data/swde \
  plan --methods scrapegraph-extract --concurrency 4 --execution-purpose quality \
  --snapshots /absolute/data/snapshots.json \
  --execution-assessment /absolute/data/swde/scrapegraph-execution.json \
  --output /absolute/data/swde/precall.json
uv run --frozen --extra web-extract-eval python scripts/run_certified_benchmark.py --track web-extract \
  --home /absolute/data/swde --profile /absolute/data/swde/precall.json \
  --method scrapegraph-extract --run-dir /absolute/data/swde/runs/scrapegraph
```

Every method receives the domain’s array-valued field schema. URL participants
receive the same public snapshot URL. Zyte Custom extracts from its fetched HTTP response;
Firecrawl Scrape JSON, ScrapeGraph Extract, Cloudflare JSON, Browserbase JSON and
Oxylabs JSON use their bundled extraction APIs. The plan binds the versioned URL
and rejects an override at collection. Product-specific extractors are rejected
for SWDE. Firecrawl Parse uses HTML upload; it can share a plan with URL-based
methods, retaining its own input route and the same frozen HTML bytes.

The [original SWDE paper, Section 7.1.2](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/StructedDataExtraction_SIGIR2011.pdf)
defines page-hit precision, recall and F-score. The primary score reproduces MarkupLM’s page-hit precision, recall and F1
arithmetic: a matching value makes a page-field hit even when other values are
missing or extra. The subset fixes all 320 site-field groups in the macro
population, including groups with no present values in the sample. This subset
adaptation is not a reproduction of a full SWDE leaderboard. Value-level micro
precision/recall/F1 and exact field-set rate expose partial lists and extra values.
Schema validity is separate from field quality. Every completed API call retains
latency and any native usage receipt; quota denials pause collection.

Both product and array-field reports also compute whole-page exact accuracy and
empty-field accuracy from the retained final responses. Whole-page accuracy
requires a successful response, usable field types and every requested field
correct; pages with incomplete reference coverage are excluded from its denominator.
Empty-field accuracy uses covered page-fields whose reference is empty. Failed
calls remain incorrect, and array tasks must explicitly return an empty array.
These diagnostics do not change the upstream scores or require provider calls.
The report includes numerator/denominator counts, per-page outcomes and the input
binding in `data/completion-metrics.json`; its release check recomputes the metrics
and validates the overview and interpretation tables against the same evidence.
The core table keeps these columns beside the existing field metrics. Its metric
guide identifies their project-defined origin and gives formulas, population rules
and worked examples; upstream metrics retain their own source explanations.

Source-qualified reference corrections use the same scoring entry point:

```sh
uv run --frozen python -m harness.web_extract.cli --home /absolute/data/swde \
  score /absolute/data/swde/runs/METHOD \
  --reference-revision /absolute/data/swde/reference-revision.json \
  --output /absolute/data/swde/source-qualified-scores.json
```

The revision binds the original reference, every frozen HTML file, executable
regression controls and each changed answer's source element. Encoded labels are
decoded only when the source text proves the change; literal entity text stays
literal. Truncated labels need an explicit field-context decision. Excluding an
unannotated site-field group requires a bound coverage receipt and a check of its
complete original annotation file, including pages outside the selected sample.
Additional source alternatives, placeholder removal and confirmations of disputed
labels use `field_decisions`: each binds the original values, accepted values,
source hash, benchmark rule and complete text-node evidence with field context.
Every accepted value and every removed original value needs evidence. Attribute
values and concatenations of separate text nodes cannot stand in for text nodes.
Unrelated answer edits, changed sources and populated groups are rejected.
Scoring retains native answers and original scores, adds no provider calls, and
records the correction authority, causes and regression IDs separately. It does
not declare independent review complete.

This adapter currently supports certified collection and scoring. The product
report and product reference-review interfaces require price/SKU/stock fields
and are not used for SWDE’s domain-specific fields.

## Research and compatibility reports

```sh
uv run --frozen python -m harness.web_extract.example --output /tmp/extract-example
uv run --frozen python -m harness.web_extract.cli --home /tmp/extract-example-synthetic-inputs \
  check /tmp/extract-example --profile /tmp/extract-example-synthetic-inputs/profile.json
uv run --frozen python -m pytest tests/web_extract -q
```

The runnable example uses three synthetic cases, including successful extraction
and blocked access. It downloads nothing and needs no credentials. Chinese is the
default; English navigation shows a not-generated notice with a return link.
`--language en` explicitly generates both editions with matching inventories.

Authored HTML intros use `pages.<route>.intro` with `en` and `zh` values. Cohort
home pages place the intro after the core comparison and its reference note;
other pages start with it. Formal checks reproduce the complete intro inventory
from the profile-bound content through the renderer, then verify its HTML, URL
transformations and position alongside the core-table order.

For a research report, pass `report --profile /absolute/report-profile.json
--content /absolute/content.json --output /absolute/new-report`. The external profile
binds dataset provenance and optional authored content hashes. The `full-cohort-progress` model binds a predeclared cohort plan and one source
per participant. It validates certificates for complete cohorts and immutable
journal entries for paused cohorts. Quality is shown only for complete certified
methods; the result inventory includes every planned method and case, with
unexecuted cases labeled separately. Credential-redacted evidence views are grouped
by method and loaded on demand, with original/public hashes and unchanged extracted
fields. Combining independently frozen source plans requires an explicit
`source_cohorts` method-to-plan-hash binding; each run retains its own timing policy.
This progress report does not certify an incomplete comparison.

Use `pages.<route>.intro` on non-home routes for language-keyed HTML that must precede generated
tables, such as a pipeline diagram at the start of an interpretation page. Keep
the remaining authored material in `body`. The manifest binds the intro's
rendered content and position; checks reject a removed, changed or moved intro.
English builds require an English intro whenever a Chinese intro is supplied.
Home pages keep their core comparison first and place authored `body` content afterward.

Model diagnostics use `model_comparison.dataset` and `model_comparison.tables` in
the bound content. Each stage (`screening` or `validation`) selects cohorts with
an `archive` path/hash and a `scores` member path/hash. Optional per-model labels
and cohort labels are language keyed. Put one matching `data-model-screening`
or `data-model-validation` placeholder on the interpretation page. The maintained
renderer generates these tables from the retained scoring output, using the same
aggregation owner as `model-score`; build and release checks recompute case counts,
field F1, schema validity, whole-page correctness and timing distributions. Tables
with missing bindings or edited values fail release. Model-study timings collected
in separate windows remain neutral descriptive measurements.

The plan CLI defaults to one in-flight call per method. Use explicit
`--concurrency` for quality or throughput collection. Historical calls retain their
original concurrency; reports suppress latency winners when effective limits
differ or are undeclared. Resource caps apply before comparing those limits.

Each product or record case has one comparison page. Participant links open the
matching detail panel through its URL fragment. Each panel keeps its own field
diagnostics, failure evidence and response dialog. Adding participants expands
these pages without creating a separate HTML file for every method and case.

Exercise this mode with the same renderer:

```sh
uv run --frozen python -m harness.web_extract.example \
  --output /tmp/extract-cohort-example --mode full-cohort-progress
```

The release check requires a receipt from one desktop reader pass over
each top-level navigation page in each generated language, plus the English notice
when applicable. Responsive layout, themes and detail interactions belong to
renderer/component checks when those owners change, rather than every release.
Use the standalone check for local validation without publishing:

```sh
uv run --frozen python -m harness.web_extract.cli --home /absolute/benchmark-home \
  check /absolute/report --release --profile /absolute/private/profile.json \
  --visual-receipt /absolute/private/visual-receipt.json
```

Checks, packaging and publication require the external frozen profile and
an explicit `--home`. They verify the pinned dataset, frozen content, selected
plans, certificates and assessments. They reproduce the public audit view and
bind each cached field judgment and native response to its original audit. Public manifest edits cannot
remove the required audit or change the completion denominator. Pass the same
`--profile` to `package`; publication selects it from the bound target. Use the
same global `--home` as the report build so original calls and repair chains resolve
against the correct benchmark inputs.

Building a local report does not upload it or change access permissions.
The `publish` command runs the release check and packages the report itself;
it does not require a preceding standalone release check or package command.
It reports elapsed time for package preparation, remote-version preparation and
deployed-file verification. Resuming the same work directory reuses verified
staged files. Keep the final export comparison: it proves that the deployed file
tree matches the validated package.

Keep the deployed site, expected remote version, profile hash and report-manifest
hash in an external `publication-target.json` beside the report evidence. Select
that binding explicitly for publication; never borrow a target from another report.
Publication rejects a different profile before uploading. An approved profile
revision records `approved_profile_successor` in that target with the exact
`from_sha256`, `to_sha256` and the verified `profile_path`; a successful update
consumes this approval and records the new profile path and hash together.

Archived report builds validate their saved snapshot receipts offline. Publication
rechecks the hosted snapshot. Set `content.path` in the external publication target
to the report's content file; its bytes must match the built report's content hash.
For a suite, that file selects each child's content and snapshot receipt. Live-only
reports need no snapshot audit or additional content binding.

## Failure repairs and field audit

Select one parent run per method. Each parent must contain one method; duplicate
method entries are rejected before a repair plan is written.

`repair-plan --content CONTENT --options OPTIONS --output PLAN` freezes the exact failed method/case scope. Optional `--cases CASES` selects a
subset of current failures. The snapshot origin is inherited from the selected
failed execution; `--fixture-base URL` is optional for older inputs without a bound
origin. Upload-only repairs require no URL. `run --fixture-base` remains available
for frozen historical plans that did not bind an origin; it cannot override a
versioned snapshot. Run the plan through the certified entry above with
the affected method and a fresh directory. Each completed call is retained on
resume. Successful parent calls are never selected. New calls retain their access-stop
reason before checkpointing. Explicit account denials pause immediately; ambiguous
HTTP 403s pause after consecutive denials across three source sites. A successful
call or another status resets that streak. Historical retry verification uses the
recorded decision when present and a fixed legacy eligibility rule otherwise;
it never applies the evolving live classifier to old calls. Native request options are
validated before dispatch; source HTML and URL fixtures retain their hashes.

A report selection's `repair` list binds each repair directory and certificate
SHA-256 in order. Aggregation preserves all physical calls, the final response,
retry execution time and missing historical timers. It rejects modified source
snapshots, receipts, calls or parent certificates. This is a failure-only repair,
not a fresh uniform-settings cohort; comparisons retain that limitation.

`review --content CONTENT --work WORK --model MODEL` creates resumable source and
native-response audit packets, with literal source citations and complete field
coverage. `--prior COMPLETED_AUDIT` reviews changed repair results only while
reusing unchanged judgments. Model evidence audits are labeled separately from
human annotations. Reference changes require source-grounded adjudication and
paired scorer controls, not model agreement alone.

Record audits can join disjoint complete review scopes, such as separately run
providers, through the same assembly command:

```sh
uv run --frozen python -m harness.web_extract.cli --home /absolute/data/swde \
  audit-assemble --profile /absolute/data/report-profile.json \
  --content /absolute/data/report-content.json \
  --initial /absolute/data/review-first-providers \
  --additional-review /absolute/data/review-last-provider \
  --adjudication /absolute/data/reference-adjudication \
  --reference-revision /absolute/data/reference-revision.json \
  --output /absolute/data/complete-audit.json
```

Repeat `--additional-review` and `--additional-adjudication` for non-overlapping
scopes. Assembly checks every native execution, source, field schema and reference;
it rejects missing or duplicate results and projections changed after review.
When a retained repair's execution identity changes, use `review --prior` and
`audit-assemble --supplemental` for exactly that changed scope. The original review
remains bound, and assembly verifies the supplement against the current native
response, runtime error and execution identity. Unchanged results cannot enter the
supplement and are not reviewed again.
Disputed references remain unresolved until source adjudication and any required
reference correction agree. Complete result coverage alone does not clear those
disputes. Assembly adds no provider calls and preserves reviewer findings beside
the scores produced by the frozen text-node contract.
An explicit source decision can settle an adjudicator disagreement after source
adjudication; the original finding remains in the audit alongside that decision.
Profiles requiring full review reject missing or unresolved audits at report build
and release. Reports retain original annotations and scores next to the qualified
comparison, with native outputs and timings unchanged.

The report home exposes all-call mean/P50/P95 and sourced pricing for every method.

When total charges are unavailable, a price entry can declare `cost_unavailable`
with `population_cases`, `missing_cases`, localized `reason`, and an `evidence`
path/SHA-256 binding. Materialize that JSON under `assets/` using the existing
asset registry. The disclosure uses schema `web-extract-cost-disclosure/1`, the
method ID, `case_count`, `total_charge_receipts` and `source_plan_sha256`.
Build and release checks require matching populations and source-plan hashes;
an unavailable total cannot also declare a numeric price or billing formula.
For multiple certified source segments, use schema `web-extract-cost-disclosure/2`
with `source_plan_sha256s` listing every segment's plan hash in source order;
single-plan receipts retain the version 1 contract.

Quality cells link to method/field filters; result rows open lazy evidence dialogs
and link to full field diagnostics, same-case comparisons and safe source previews.
Optional `source_screenshots` binds author-provided images by source path/hash;
their capture timing is disclosed separately from frozen HTML evidence.

## Publish an existing report

Keep the report target and version outside Git. The adapter uses the shared staged
publication owner and retains the target's access policy.

```sh
uv run --frozen python -m harness.web_extract.cli publish \
  --source /absolute/report --target /absolute/publication-target.json \
  --work /absolute/new-publication --visual-receipt /absolute/visual-receipt.json
```


## Snapshot hosting cost and capacity

Cloudflare Pages static-file requests are free and unlimited; these snapshot
packages do not use Functions. The documented Free-plan limits are 100 Pages
projects per account, 20,000 files per deployment and 25 MiB per file. The Pages
build service has 500 builds per month on Free; this is a build quota, not a limit
on reads or a count of retained snapshot versions. Webstone uploads prepared
files with Wrangler. One dataset uses one project and can have multiple immutable
deployments. The current 140-page and 800-page editions fit these limits.

The official limits page does not state a numeric total for retained deployment
versions. Do not describe retention as unlimited or treat CDN cache expiry as
snapshot deletion. Keep the HF originals and validate the selected deployment
before use. Larger datasets can use another hosting service through `--provider
external --base URL`; provider-specific billing and lifecycle remain with that
service.

Verified 2026-11-04 against [Pages pricing](https://developers.cloudflare.com/pages/functions/pricing/),
[Pages limits](https://developers.cloudflare.com/pages/platform/limits/),
[Direct Upload limits](https://developers.cloudflare.com/pages/get-started/direct-upload/#limits)
and [versioned preview URLs](https://developers.cloudflare.com/pages/configuration/preview-deployments/#preview-aliases).

## Multi-value field reports

### Source-qualified external cohorts

Use the `records` adapter for another benchmark with explicit field schemas and
source-validated references. Its definition stays outside Git and binds the source
versions, sampling rules, page hashes, schemas and reference hashes. References are
used for local scoring and never sent to an extraction API.

A definition may set `extraction_instructions` to declare its task scope. This
text is frozen in the dataset profile, plan and request contract. List-query
benchmarks should request all matching records; the default single-record
instructions remain available for detail-page benchmarks. Field descriptions
carry the original question when an API accepts a schema without a separate query.

```sh
uv run --frozen --extra web-extract-eval python -m harness.web_extract.cli \
  --home /absolute/data/cohort prepare --benchmark records \
  --source /absolute/data/cohort-definition.json
```

The definition declares `input_mode: snapshot` or `input_mode: live`:

| Mode | URL sent to the native API | Source validation |
| --- | --- | --- |
| `snapshot` | The immutable hosted page URL selected by `host` | HF revision and the complete HTML/resource inventory before and after collection |
| `live` | The original website URL in the task | Frozen dataset references; no source fetch during method execution |

Live cohorts reject snapshot bindings. Providers visit the original site, while
Webstone itself does not open the page before or after each method call. A live
run produces a hash-bound diagnostic measurement and can be scored, resumed and
reported, but is not a source-qualified certificate.

Reference authors can call `harness.web_extract.queries.qualify_live` for query
datasets or `harness.web_extract.records.qualify_live` for record datasets from
Python. This separate, on-demand audit checks whether current pages still support
their frozen answers and records access failures without making provider calls.

Saved HTML used by an authoring audit is private source evidence.
An optional `live_reference_policy.maximum_observation_age_seconds` (at most
86,400 seconds) permits a previously captured independent source when a fresh
access attempt fails. Each case then freezes `qualification.source_url` and a
timezone-aware `qualification.observed_at`. Preserve a header-only charset in
`qualification.encoding`, such as `utf-8`; it is bound with the captured bytes
and used when checking them. Preparation freezes the effective charset. Declared
charsets take precedence; undeclared valid UTF-8 stays UTF-8, with the HTML parser's
legacy detection as a fallback. Reference checks and HTML uploads use this same rule.
A successfully observed page with unsupported
reference values still stops certification. Access failure alone does not
establish that the question or answer is invalid.
Live cohorts resume through their original diagnostic measurement. The archived repair
entry point rejects live inputs so a retry cannot substitute a hosted page or
HTML upload for the original URL. Explicit HTTP-200 challenge pages count as
access failures and follow the same bounded capture policy; a changed source
page with missing answers still fails reference qualification.

Explicit source audits run at most four origins concurrently, with serial requests and a
one-second pause within each origin. They do not contribute to provider latency.
Transient network errors and HTTP 408/429/5xx responses allow up to three source
checks, with bounded backoff recorded in the receipt. Missing reference values do
not trigger retries. This policy never retries provider extraction for a better score.

Snapshots can include captured styles, images and other resources. Their hashes
are part of the whole-snapshot version; changing an asset changes that version
even when the main HTML is unchanged. Scripts and external resources remain
blocked by response headers.

The shared scorer reports page-hit macro F1, value-level micro F1 and exact-field
set rate. Text matching preserves content and units while normalizing whitespace.
Explicitly typed URL fields resolve relative links against the source URL, using
the same matching rule in aggregate scores and result details. A cohort using
these rules must disclose them as an adaptation unless they reproduce the
upstream evaluator.

Source-qualified record datasets pin a portable `evaluate.py`. Dataset validation
requires its bytes to match the runtime evaluator. A scorer change needs a declared
scoring correction, or reproduction at the original code revision; it cannot
silently change a frozen dataset's scoring behavior.

The same report owner supports registered record schemas through
`mode: field-extraction-cohort`. The instance content binds every planned
participant to its certified source or journal checkpoint, with source-plan
hashes, pricing and a frozen preview origin. Complete certified methods expose
page-hit macro F1, value-level micro F1 and exact-field-set rate. Incomplete
methods retain progress and latency without a quality score.

```sh
uv run --frozen python -m harness.web_extract.example \
  --output /tmp/extract-record-example --mode field-extraction-cohort
uv run --frozen python -m harness.web_extract.cli --home /tmp/extract-record-example-synthetic-inputs \
  check /tmp/extract-record-example --profile /tmp/extract-record-example-synthetic-inputs/profile.json
```

The synthetic example has no provider certification and cannot be released.
The report inventories the entire planned matrix, including unexecuted pages,
and links category/site/field summaries to per-result filters, exact values,
frozen inputs and lazy native evidence. Public projections bind original and
public hashes separately and must reproduce every aggregate metric. The formal
release gate requires all participants complete and a hash-bound visual receipt.

An explicit report-scope omission sets `include_in_comparison: false` and supplies
`exclusion_reason` on that participant. Its calls, progress, detail panels and
timings remain available, while quality uses only the declared comparison
participants. Timing and price tables retain every planned participant; timing
extrema use the stated all-call population, including account rejections.
Release checks require every compared participant to be
complete and reject an omitted participant without a reason. Source execution
plans and certificates are never rewritten to change this presentation scope.

## Verified source previews in record reports

A record report binds its preview to the same whole-dataset snapshot as collection.
Set `snapshot_base` to the immutable dataset URL and `preview_snapshot` to the
path and SHA-256 of the saved `host` output:

```json
{
  "snapshot_base": "https://DEPLOYMENT.pages.dev/DATASET/HTML_INVENTORY_SHA256",
  "preview_snapshot": {
    "path": "/absolute/snapshot-binding.json",
    "sha256": "SHA256_OF_SNAPSHOT_BINDING_FILE"
  }
}
```

The build rechecks the remote dataset manifest against the retained receipt and
local HTML inventory. A different dataset version or origin stops the build.
The report retains the verified public receipt, without Cloudflare account details.
The release check also verifies the preview and download URLs on every source page.

For repaired product calls, `adjudicate --additional-prior /absolute/supplemental-review`
includes new reference disputes alongside the original review. Assembly requires
adjudication of either review's disputes and rejects unrelated predecessor reviews.

Product and record cohorts can combine disjoint participant reviews through
`audit-assemble --additional-review`. To reuse completed reference adjudications,
pass `adjudicate --resolved-adjudication /absolute/completed-adjudication`.
Only identical status-and-value proposals are skipped; new claims still require
adjudication. The retained packet and review hashes protect both forms of reuse.
`adjudicate --case-ids /absolute/ready-cases.json` freezes a subset whose review is
complete, so source adjudication can overlap the remaining result review. Use
disjoint subsets of the new review; final assembly still requires full coverage.


Shared record instructions are frozen in the run contract and appended to each
field's schema description, including APIs that accept only property definitions.
The request receipt retains the effective schema, instruction text and any standalone prompt. Earlier
cohorts retain their actual requests; a new adapter cannot change their results.
A repair inherits its parent's instructions and native options unless the plan explicitly
overrides the native options. The instruction-delivery format is frozen too: historical
record runs with a different format require a new cohort instead of a mixed repair. Bare run IDs resolve under `<home>/runs/`; explicit relative paths
resolve from `<home>`, and absolute paths retain their meaning.

## Independent benchmarks in one report

Use the same renderer's `field-extraction-suite` mode to publish several cohorts
under one entry. Each cohort keeps its own dataset, scorer, result inventory,
timing population and denominator. The overview does not average quality scores
across benchmarks. Run the network-free example with:

```sh
uv run --frozen python -m harness.web_extract.example --output /tmp/extract-suite --mode field-extraction-suite
uv run --frozen python -m harness.web_extract.cli check /tmp/extract-suite
```

The suite content lists `cohorts`, each with `id`, `label`, `home`, `content`,
`profile`, `content_sha256` and `profile_sha256`. Each child's content declares a
matching `site_prefix`. The instance profile binds the suite content hash and a
publication-safe `research_report.cohorts` registry containing the ordered IDs,
labels, summaries and child input hashes. The package retains the exact profile
bytes, so release checks verify that registry against the original profile hash
without trusting a separately edited public projection or needing local files.
Nested pages, evidence dialogs,
the English notice and the return link use the same hosted-root navigation.
The release receipt binds a visual receipt for every child under `cohorts`.

A participant can reuse several disjoint certified scopes through an evidence
selection's `segments` array. Each segment identifies its original `home`,
`run`, `plan` and `plan_sha256`. Assembly verifies each original certificate and
requires identical task definitions, schemas, instructions and HTML for the
selected IDs. The scopes must cover the declared dataset exactly once. This
allows an expanded cohort to retain earlier calls without selecting the best
answer, changing evidence or repeating completed calls.

The report lists each segment's native options, frozen participant settings and
pipeline/scorer hashes in Methodology, linked beside the quality comparison.
Only segments with identical native options, participant settings and pipeline/scorer
identities can share a participant row. The total physical-call budget is scoped to
the segment's case count and is not a method setting. Different configurations need
separate participants or cohorts. Each certified segment's scores are checked on
its own case population before aggregation.

## Self-hosted open-source extraction

The complete [deployment and reproduction guide](../../deploy/web-extract/README.md)
includes the six-service Compose stack, Rainbond mapping, four-route smoke check,
both dataset commands, credential names and Firecrawl's commercial-use conditions.

### Candidate qualification

Qualification asks whether the project's native interface accepts a page plus
field meanings/schema and returns field values without site-specific selectors.
A built-in HTTP server is optional: this project wraps native libraries in the
same authenticated API. Qualification is distinct from the complete quality run.

| Candidate | Native extraction path | Qualification and comparison scope |
| --- | --- | --- |
| Crawl4AI 0.9.5 | `LLMExtractionStrategy`, native XML-block protocol | Complete Zyte 140 and SWDE 800 cohorts. |
| ScrapeGraphAI 2.3.1 | `SmartScraperGraph` with frozen HTML and schema | Complete cohorts. HTML input avoids the verified URL preprocessing defect. |
| Stagehand 4.4.0 (Python) | `Stagehand.extract` over the browser's accessible content | Complete cohorts. |
| Firecrawl, digest-pinned server | `/v2/scrape` with JSON format and schema | Complete cohorts; backend and its dependencies are separately deployed. |
| Scrapy 2.19.0 | CSS/XPath selectors in a spider | Frozen-page fetch/title selection succeeded. Semantic fields need a supplied selector set or additional extractor. Suitable for a rule/agent-generation comparison; not an independent schema-driven extractor in this cohort. |
| Scrapling 0.5.1 | Selectors, adaptive matching, fetchers and MCP tools | Frozen-page parsing/title selection succeeded. Its MCP integration supplies tools to an external agent; the selected library does not itself define this cohort's semantic extraction policy. A fixed agent/extractor would form a new configuration. |
| Crawlee 3.18.2 | Cheerio/Playwright handlers; optional `StagehandCrawler` | Basic fetch/title extraction succeeded. The Stagehand integration also returned schema fields after selecting its Responses protocol. It is eligible as a Crawlee + Stagehand combination, but was not run as a fifth independent extraction method: its extractor is Stagehand. Its JavaScript 3.7.3 configuration is distinct from the Python participant; their scores are not interchangeable. |

The report method pages link the actual single-page qualification records,
the failed Chat protocol attempt, the successful Responses attempt, and the
checked upstream source commits. Scrapy/Scrapling selector results establish
parsing capability, not cross-site semantic accuracy. Crawlee's single-page result
establishes compatibility, not complete Zyte/SWDE coverage. Only the four complete
certified configurations receive benchmark scores.

`crawl4ai-json`, `scrapegraph-oss-json`, `stagehand-local-json`, `firecrawl-oss-json` and
`webextract-jev-json` use the authenticated self-hosted extraction contract (`/extract/<engine>`
with frozen `runtime_identity` and `EXTRACTION_API_KEY`). The first four wrap native
Crawl4AI, ScrapeGraphAI, Stagehand and Firecrawl extractors; `webextract-jev-json` targets an
external self-hosted WebExtract-Jev service implementing the same `/health` and
`/extract/webextract_jev` contract. They accept the same frozen
Cloudflare page URLs and field schemas as hosted participants. They require a
separately configured model; identify both the extractor and model in comparisons.
Do not label these configurations as model-free extraction.

The WebExtract-Jev worker rejects backend responses larger than 1 MiB after
decompression and retains at most 6,000 bytes of a non-JSON body for diagnostics.

Crawl4AI uses the SDK's default XML-block output protocol. Its schema prompt asks
for XML-wrapped records; forcing JSON mode can retain a `blocks`/`score` envelope
instead of the requested fields. The runtime identity binds this protocol. Run
`make test-extraction-sdk` to exercise the pinned SDK parser with deterministic
model responses, without browser navigation or model API calls.

The ScrapeGraphAI adapter fetches the immutable snapshot bytes and passes them to
the native graph's HTML input. Its receipt retains the fetched HTML hash. This
avoids the 2.3.1 URL path's incorrect HTML-as-base-URL conversion; no custom field
extractor replaces the graph. The health identity declares `native_input: html`.
All frozen HTML must be UTF-8. Dataset qualification checks every page before any
provider call; the native HTML route also rejects invalid bytes before graph execution.

The [deployment guide](../../deploy/web-extract/README.md) owns service startup,
credentials, runtime identity capture, API examples, timeouts and the Firecrawl
backend topology. Its six-service Compose recipe is the deployment authority;
this guide owns dataset qualification and certified benchmark execution.

### Native URL extraction settings

For live-page cohorts, set `SCRAPEGRAPH_INPUT_MODE=url` on the existing self-hosted
service to let `SmartScraperGraph` receive the original URL and use its own loader.
The default `html` preserves historical frozen-upload cohorts. Runtime identity
records the selected native input mode; freeze a new configuration before calls.
The URL mode does not fetch or rewrite page content outside the SDK.

Oxylabs JSON accepts the native Boolean option `run_js` through the per-method
native-options file. Set it to `true` to enable the provider's JavaScript rendering;
the default remains `false` for historical compatibility. A changed configuration
requires its own complete declared cohort; retain prior calls and scores.


Native-default diagnostic cohorts use Crawl4AI's default Playwright browser and
leave model generation limits, sampling, model-request timeouts and retries to the
SDK/provider defaults. `CRAWL4AI_APPLY_CHUNKING` can select `true` or `false` for a
predeclared complete diagnostic cohort; omit it to retain the SDK default. Never
merge answers from the two configurations or retry for a better score.

The common outer call deadline remains 120 seconds. The worker cleanup owner uses
the same budget, including process startup, instead of an earlier 110-second cap.
ScrapeGraph and Stagehand no longer receive a harness-imposed 100-second model
request timeout or 8,192-token generation limit. Firecrawl's native scrape timeout
is omitted so its own API default applies. Provider-native limits remain active.
Freeze a new configuration for these changes and retain historical calls.

Native schema adapters preserve JSON arrays, ordering and unexpected fields.
SDKs requiring a Pydantic-shaped schema receive a carrier whose JSON Schema is
identical to the task's original schema. The carrier does not coerce values or
turn unique arrays into Python sets; the independent scorer validates the
original schema after collection. Crawl4AI removes only its documented injected
`error=False` flag when the task does not request that field, rather than keeping
only keys named by the schema. Regression controls are registered under
`native-answer-extra-fields` and `schema-carrier-literal-json` in the shared
scoring regression registry. Historical measured cohorts retain their original
adapters and verdicts; any offline projection correction must declare its scope.

The frozen Crawl4AI runtime records the chunking override as unset, `true` or
`false`, along with the SHA-256 of its installed Playwright headless browser.
ScrapeGraph URL mode also records its selected browser SHA-256. Changing these
settings or browser bytes requires a new frozen configuration; the service rejects
requests carrying the previous runtime identity.

### Private native evidence and source boundaries

Collection retains native response text, parsed JSON and exact request schemas in
private call files (mode 0600) before any redaction. Scoring uses that retained
response. Public diagnostic copies are separate views; use the report's existing
publication privacy boundary rather than copying a run directory to a public host.
Collection binds public text replacements to lossless content fingerprints
and retains only the already-redacted replacements alongside private evidence.
The shared publication owner can apply those private receipts after credential rotation.
The receipts themselves are omitted from public views.
Provider response dictionaries cannot supply publication policy. Scored-field
projection checks still reject any public copy that changes an extracted answer.
A public field named cookie_persistence or masked_token_range is still page data.
Do not replace its value while collecting or scoring.

Origin HTTP status, API transport status and structured extraction are separate
observations. A returned JSON object remains available to the task predicate even
when origin metadata reports an error status. This does not make the answer pass;
the same schema and content checks still apply.

Existing external Codex cohorts retain their declared dispatcher/subagent
protocol, prompts, tool availability, model settings and timing scope. Result
preservation fixes do not migrate those cohorts to a direct-CLI extraction route.
Keep their original execution records and scores separate from source-scope audit
annotations. A future execution change must be declared independently; do not
silently apply a different tool policy or launch mode to a saved cohort.

For firecrawl-json, native_options.retain_source=true requests html and rawHtml
alongside the existing JSON format. The default request stays unchanged. See the
[official Scrape API](https://docs.firecrawl.dev/api-reference/endpoint/scrape).
These documents improve source observability; they do not expose a hosted
provider's internal model prompt or fix its hidden model/build version.

Query data can select equality.text=literal for fields requiring byte-exact code
or commands. Whitespace remains the default for other text. Declare extraction
boundaries and source language in the task data; bind moving content to named
records rather than current positions. Dataset revision receipts declare the
changed catalog, shared cause, independent source authority and paired regression
controls. The shared publisher validates these bindings before writing a proposal.
Earlier task catalogs, calls and scores remain frozen.


### Access-page diagnostics and scoring

An access gate such as an Anubis rejection page is a source-observation diagnostic,
not an answer verdict. A blocked source check does not establish that the page
has changed or that its reference answer is stale. Keep the declared task
population; do not remove blocked cases or replace their URLs to improve results.
The existing bounded, independently captured reference policy may qualify an
unavailable live source. Without valid reference evidence, source preparation
fails explicitly rather than silently shrinking the cohort.

For measured calls, send any returned native JSON to the existing scorer even
when origin metadata reports a denial. Missing or wrong answers fail, correct
answers pass the same task contract, and every declared case stays in the score
denominator. Access-page recognition does not grant a pass or change acceptance.


### Frozen query report composition

The `query-diagnostic` report can combine complete frozen methods without new
provider calls or rescoring historical answers. `saved_query_runs` selects
`native-subagent`, `saved-calls` or `saved-report` inputs through the existing
query renderer. Every selection binds immutable inventories or report manifests;
request and reference hashes must match the report population. A saved-report
selection retains its original method values and does not claim acquisition or
common-scorer certification. A saved selection may set `participant` to a distinct
report identity when retaining multiple configurations of the same method. Keep
`method` bound to the original source, declare a separate participant label and
price disclosure, and never edit historical calls or verdicts to rename them.
Saved call segments must be disjoint and reproduce their saved scores with the
hash-verified historical evaluator.

A composition containing only saved inputs verifies all dataset bytes without
requiring its historical evaluator to equal current runtime code. Collection and
current-score report paths retain the strict runtime evaluator check. Publication
freezes selected evidence alongside the content and profile.

The dataset page exposes every frozen query, Schema and reference through the
shared searchable inventory. Public task definitions may contain documentation
examples that resemble credentials; only these exact, authority-verified fields
are excluded from runtime secret heuristics. Every other field remains scanned.
The release gate rejects changed task details even if file hashes are refreshed.
Per-method `result_reviews` records reviewed/total counts, the actual review scope
and unresolved work; it must cover every participant. Known-verdict audits do not
become blind review by composition.

For a mixed-edition leaderboard, set `dataset_edition` in each report's external
content. The archived report supplies its own edition. Use `replace_current: true`
on an archived method selection only when it supersedes the same method on the
board. Give the new run a distinct participant ID. The summary, latency and home
review tables then select the complete replacement run together. The historical
case inventory and review page keep their original inputs and judgments.

For live request files the dispatcher verifies the public URL, query and schema
before calling the native interface. Media overrides use frozen source metadata.
New preflights sample from the end of the ordered population to reduce immediate
repetition. Resumes retain the frozen selection. The completion receipt lists
matches between preflight and formal calls with identical requests and complete
response text including an identifier. A match flags possible reuse without
changing the score or latency. It cannot identify the caching layer.

Both HTTP transports limit provider responses to 64 MiB per call, measured
after decoding on the compressed transport. Exceeding this collection budget
retains an execution error and blocks completion instead of scoring a partial answer.

Preflight samples must cover all declared media types. A native configuration
rejection blocks readiness. Keep native errors and field-level diagnostics
separate from the saved acceptance decision. The reader compares an instructed
schema to its reconstructed request while preserving historical evidence bytes.

#### Per-query result details

A query diagnostic may bind `query_details: {path, sha256}` to an external
`web-extract-query-details/1` index. The index must name every participant and bind
its saved scoring file, original request hashes and frozen standalone diagnostic
evaluator. Saved scoring and diagnostic replay remain separately identified.
Sources select existing call files, native-subagent completion/answer receipts,
or an explicit unavailable state. Saved reviews are optional bound inputs; adding
views never starts a new review or changes a saved verdict.

Each case gets one comparison page in the current report shell, linked from the
result matrix to the selected method and from the dataset inventory. It shows the
original task, schema, reference, exact score-bearing answer, contract-aware field
comparisons, request settings, native response, errors and retained review scope.
A missing original response is distinct from a retained empty or malformed answer.
Intermediate projections and deterministic replay discrepancies remain separate
from the preserved score. Long records use native keyboard-operable disclosures.

Public detail capsules use the shared post-score evidence-view owner. Original
files remain private and immutable; the manifest binds public hashes, redactions
and raw source identities. The external instance retains pre-projection capsules
alongside its inputs. Packaging freezes the full selected input set. Checks
reconstruct the evidence-bearing page body, reject altered answers/verdicts and
broken method targets, and require a unique summary plus exact error evidence or
an explicit unavailable state for every failed method. Component browser tests
also check method navigation and usable narrow-screen widths, not just overflow.


### Correcting a retained admission false positive

A frozen run must keep its original pipeline, contract, precall receipt and call
bytes. The narrowly scoped `harness.web_extract.admission_correction` owner can
correct the historical bare-`quota` classifier matching `quotation` in an
HTTP-200 native extraction failure. It retains that failed result without retry
and applies the quota-word boundary fix to future admission decisions. It does
not change native requests, the 120-second outer deadline, output, scoring,
resource admission or retry budgets.

Load the trusted correction owner from its explicitly selected source revision
in the **original collection environment**, then use its Python interface:

```python
from harness.web_extract import pipeline, certification

correction.prepare(run, pipeline, reason="Quota classifier matched quotation in a native error")
correction.run_with_correction(
    run, pipeline, certification,
    lambda: certification.run(home, profile, method, run_dir=run),
)
```

`prepare` is an offline, one-time operation. Resume with `run_with_correction`
again if a genuine account or capacity denial subsequently interrupts the run.
The supplement records its own immutable source snapshot and the original
classifier's exact one-line change. It binds the retained call, original
contract/precall and an immutable copy of the original stop receipt. New
manifests and completion receipts bind the correction receipt. The current
`load_run` verifies those bindings and rejects a later attempt for the corrected
failed case. A historical source-compatible renderer must explicitly call the
trusted correction owner's `verify(run)` before reading a corrected run; it
must not execute source files supplied by an untrusted evidence directory.
Retain the returned binding in downstream report provenance. Neither preparing
nor loading a correction authorizes provider calls, publication or re-evaluation
of completed cohorts.

### Waiting for a remote native worker slot

The native service holds its capacity-one lease until subprocess cleanup ends.
A client deadline can therefore finish before the service releases its slot.
Use `harness.web_extract.resource_admission` as an explicitly bound supplement
in the original collector environment when a read-only container probe is
available. It wraps the existing shared scheduler's `ready_at` boundary, before
request preparation. It does not add an extraction caller or change the native
method, outer deadline, original failure, scorer, capacity or physical-call budget.

```python
gate.prepare(
    run, pipeline, probe_script=probe_path, identity=verified_identity,
    visibility_validation=known_busy_receipt,
)
gate.run_with_gate(
    run, pipeline, certification,
    lambda: certification.run(home, profile, method, run),
    probe=read_only_observer,
)
```

Preparation is offline and one-time. The mandatory visibility receipt must prove
that the exact script and container identity observed a held lock during a known
in-flight call, without extraction API calls or container changes. The observer
receives the frozen script path and returns only `state` (`busy` or `idle`),
`identity`, `probe_script_sha256` and `lock_records`. Identity includes the platform
target, container boot/PID namespace and slot device/inode, plus the observer
adapter's source hash. Missing, unknown or foreign observations stop admission.
The supplement contains no platform client or credentials.

Each resume checks the slot. Deadline/transport failures and native capacity
rejections rearm the gate; normal successful calls do not probe. Busy observations
wait through the existing scheduler without reserving or dispatching a new case.
Append-only observations retain source bindings, preceding call identity, polling
and resource waiting time. The wait is outside each original request's 120-second
timer. Immutable supplement/probe/visibility snapshots and the observation log
are bound by the final manifest and completion receipt. `verify(run)` validates
these bindings offline, including for a historical source-compatible renderer.
The current report owner carries the resource-admission binding in its provenance.

### Frozen deadlines and pacing

`plan --timeout-seconds 180 --minimum-call-interval-seconds 2` freezes an explicit
per-call wall-clock budget and minimum start spacing for every participant in
that plan. Defaults remain 120 seconds and each method's existing minimum
interval. Preflight, collection and resume must use the same values. Archived
repairs inherit the parent's deadline; select separate plans for different
budgets. These options do not retry calls or change answer acceptance.

The native request receipt is prepared before transport and retained when a
transport timeout is caught. It binds the endpoint, input/schema/options, deadline
and serialized body hash without authentication headers. Private native answers
remain unchanged; public redaction happens after scoring. A challenge title or
origin status is diagnostic metadata and does not override a correct answer.

Choose budgets and pacing before collection using the supported interface and
readiness evidence. Unsupported native input/schema features remain capability
failures; do not strip constraints, repair returned answers or route individual
cases through alternative methods to improve a score.

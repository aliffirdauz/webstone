# Web Extract query annotations

Each page annotation contains its original URL and independent extraction
questions with JSON Schemas. Reference answers and source evidence are separate
from the request input. The same annotation supports one request per query or
one combined request for all questions on a page.

## Populations

{{dataset_summary}}

Counts in this table are page annotation records. Each record's `queries` list
defines its question population. Live and frozen-input selections have different
acquisition contracts; a frozen mirror of a live page is an alternate input,
not an additional independent page. The source inventory retains original tasks
without qualified questions and their failure dispositions.

`manifest.json` identifies this distribution's version when assigned.
[VERSIONING.md](VERSIONING.md) records version history and comparison rules. A
versioned pull request remains a proposal until reviewed and merged; assigning
its version does not create a release tag. Pin its full commit when inspecting
annotations. Merging a proposal and activating a benchmark edition are separate
decisions.

## Inputs and source access

Article questions concern body facts. Product questions concern the displayed
offer and specifications. JavaScript tasks require substantive content missing
from the initial response. Arrays declare their scope, filters and order, and
preserve repeated records where the source repeats them.

The annotation license covers Webstone's questions and acceptance contracts.
Original website content remains subject to its source terms. Full page captures,
application resources and private acquisition evidence are external reference
inputs. Their relative filenames and exact hashes are retained for authorized
local reproduction; this repository does not grant redistribution rights to them.
See the proposal's input inventory and usage instructions for the available
request modes and required external files. A failed or unavailable live URL
does not become a successful retrieval because a frozen capture exists.

For the public live workflow, Webstone sends the original URL, query and JSON
Schema to the selected extraction method without opening the page before or
after the provider call. It scores the response against the frozen dataset
reference and saves an uncertified diagnostic measurement. Reference authors
may separately call `harness.web_extract.queries.qualify_live` for query datasets
or `harness.web_extract.records.qualify_live` for record datasets from Python as
an optional, on-demand source audit; this audit is not part of normal execution.

## Acceptance

Answers must be valid JSON and satisfy the supplied schema before content
comparison. Types, record associations, order, duplicates and explicit string
copying rules are checked programmatically. References and negative controls are
authored from source evidence before participant execution. Participant failures
do not change the accepted answers. No model judge is required for these contracts.

Keep the selected annotation hashes, acquisition mode and source version with
every run. Report query accuracy and page-level all-correct separately, with the
complete selected denominator. Provider calls, measured results and internal
authoring records are outside this definition repository.

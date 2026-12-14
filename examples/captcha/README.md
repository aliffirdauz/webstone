# CAPTCHA

CAPTCHA evaluates native browser services on independently verified demo pages.
Each page retains its own success signal and denominator. Backend acceptance,
risk-score thresholds, page access and local answer checks are different outcomes.
The initial adapter uses a clean, pinned BrowserArena v5 checkout. It does not
claim visual-puzzle accuracy or challenge avoidance from a demo pass.

Prepare a BrowserArena checkout at the full revision selected in an external
profile, using a revision registered in `src/harness/captcha/browserarena-v5.json`.
Run `npm ci` there, and put the selected providers' credentials in
Webstone's `.env`. See [BrowserArena’s CAPTCHA guide](https://github.com/lexmount/browserarena/blob/main/docs/captcha.md) for provider variable names
and account requirements. `run` builds the pinned adapter before collection.
Never commit credentials or measured outputs.

```sh
uv run --frozen webstone captcha run --profile /absolute/profile.json \
  --checkout /absolute/browserarena --output /absolute/new-preflight --preflight
uv run --frozen webstone captcha run --profile /absolute/profile.json \
  --checkout /absolute/browserarena --output /absolute/new-run
uv run --frozen webstone captcha score /absolute/new-run
uv run --frozen webstone captcha report /absolute/new-run --output /absolute/report
uv run --frozen webstone captcha check /absolute/report
```

Profiles have schema `webstone-captcha/1`, adapter `browserarena-v5`, a full
`revision`, distinct `providers`, `rounds` (1 through 20), `concurrency` (1 through
3), `excluded_types` (type to independently evidenced reason), and `methods`.
Every selected method declares `name`, `configuration` and `cost_note`.
The synthetic example below shows the format without requiring an account.

```sh
uv run --frozen python -m harness.captcha.example --output /tmp/captcha-example
uv run --frozen webstone captcha report /tmp/captcha-example --output /tmp/captcha-report
uv run --frozen webstone captcha check /tmp/captcha-report
```

Run directories are immutable. The upstream adapter rotates provider/type order,
uses fresh sessions, permits at most three global sessions and one per provider,
enforces a five-second cleanup cooldown and a 180-second solving window, and
stops admission on fixture drift or uncertain cleanup. Its append-only journals
remain private. A bounded readiness sample must verify transport quality before
a larger run; large CDP messages can expose a poor runner-to-browser route.
Do not compensate for such infrastructure failures by retrying selected outcomes.

Scoring writes `scored.json` and its hash receipt once. Reports and exports read
that saved score and verify its input bindings; they never rescore acquisition.

The scoring boundary verifies the pinned source hashes, preflight, frozen
configuration, exact attempt matrix and session cleanup. An independently
excluded fixture remains in the scope disclosure. An interrupted campaign or a
missing attempt cannot produce a release. Provider setup errors remain in the
attempt denominator. All-call timing includes setup and cleanup; completion
timing remains separately available for successes. Costs without billing
receipts remain unavailable with a method-specific reason.

Challenge observation is positive-only in the initial upstream adapter. An
unobserved challenge is `unknown`; it cannot establish avoidance or enter a
conditional CAPTCHA solving denominator. Controlled puzzle benchmarks require
their own benchmark adapter, fixed scorer and a leakage-resistant observation
contract. Native cloud solvers are not assumed to support synthetic puzzle pages.

The report's external `--content` directory can include `study.json` alongside
`en.md` and `zh.md`. The version-1 study object contains `panels`: each declares
bilingual `title`, `unit`, `note`, a positive `maximum`, numeric `rows` with
bilingual `label` and `value`, and HTTPS `sources` (`label`, `url`). Count panels
can declare `total`; rows can carry an `interval: [lower, upper]` on the same
axis. An optional bilingual `summary` introduces the study. Keep unlike units
and evaluation protocols in separate panels. Counts, study prose and sources
remain outside Git with the report instance. The report copies the study and
checks both languages' rendered plots against it, including interval geometry.

Study sources use public DNS names and contain no authentication or signed
credential parameters. Invalid study inputs fail before report files are written.

# Agent Instructions

## Engineering and Documentation

- Support Linux and macOS; keep paths, terminal input, and shell documentation
  portable. CI runs only on Linux, because hosted macOS runners often fail to
  start: unit tests patch `sys.platform` to cover each macOS branch, and
  [Manual Testing](MANUAL_TESTING.md) covers macOS by hand.
- CI tests only the oldest and newest supported Python versions, 3.11 and 3.15,
  to save time. Never add an intermediate version to a matrix; single-version
  jobs use one of the two. E2E runs once, on 3.15: unit tests already cover
  3.11, and the newest Python is where compiled dependencies break first.
- Keep cyclomatic complexity at or below 10. Ruff `C901` runs through
  `scripts.analyze`; prefer focused helpers over suppressions.
- Before finishing, review the complete diff for clarity, duplication, and
  maintainability, then rerun relevant analysis and tests.
- Keep each document authoritative for one audience: `README.md` and `site/`
  share the product slogan and capability summary, `USAGE.md` owns user-facing
  commands and behavior, `DEVELOPMENT.md` owns contributor workflows and the
  sandbox, `MANUAL_TESTING.md` owns the release smoke tests, and `MIGRATION.md`
  owns upgrade steps between major versions; no other document repeats them. This file records implementation invariants; link to the canonical
  document instead of repeating its examples or reference material.
  `CLAUDE.md` only imports this file so Claude Code loads it.
- `USAGE.md` and `DEVELOPMENT.md` open with a `## Contents` list of their `##`
  and `###` headings, linked by GitHub anchor. Update it whenever a heading is
  added, renamed, or removed. Shorter documents and this file have none.
- Keep affected documentation concise and current. Remove obsolete or
  contradicted guidance rather than recording implementation history.
- Wherever documentation, the site, screenshots, examples, or templates list or
  explain the modes, cover admin, consumer, and producer, in that order, with
  the same names and section shape. In `USAGE.md`, each mode has commands,
  behavior, configuration, and a shortcuts table with binding IDs.
- Importing `kaskade` must not create directories, open files, or modify the root
  logger. Configure the named logger lazily and tolerate an unavailable log
  destination.

## CLI and Configuration

- Share admin, consumer, and producer client configuration and Kafka connection
  declarations. Help groups are `Configuration options`, `Kafka connection
  options`, `AWS options`, `Timeout options`, and `Application options`;
  consumer also separates `Consumption options` and `Deserialization options`,
  and producer adds `Production options` and `Serialization options`.
- `main.py` declares commands. Every command resolves Kafka, Registry, and AWS
  settings through `kaskade.cli.connection.resolve_connection`; validators in
  `kaskade.cli.validation` return normalized copies and never mutate their
  arguments. The CLI parses `ApicurioConfig` once and passes it to the client.
- Keep `--earliest` and `--partition` declaratively mutually exclusive. Render
  the theme argument as `name` without weakening choice validation; its choices
  include valid custom themes and read `settings.yaml` only when parsed.
- `--config-file` says how to connect and `settings.yaml` says how Kaskade
  behaves; follow [Configuration conventions](DEVELOPMENT.md#configuration-conventions)
  for placement and naming. The CLI loads `settings.yaml` once and resolves
  `--theme`, `--refresh-interval`, and `--timeout` into the `AppSettings` it
  passes to the app; apps never re-apply command-line overrides. Operation
  timeouts live in `admin.timeouts` and `consumer.timeouts`, and each command's
  `--timeout` accepts and lists only its own properties.
- Don't keep deprecated options, settings, or sections, compatibility aliases,
  or deprecation warnings; remove replaced behavior outright and record the
  upgrade step in `MIGRATION.md`.
- `--config-file client.ini` loads optional `[kafka]`, `[registry]`, and `[aws]`
  sections. Merge file values before matching repeatable CLI properties, then
  apply `-b/--bootstrap-server`; require a non-empty resolved
  `bootstrap.servers`. `-b` is repeatable and accepts comma-separated lists;
  flatten them in order and reject empty or duplicate brokers. Forward client
  properties for downstream validation and keep `examples/client.ini`
  synchronized.
- Keep `-k` and `-v` as the short forms of `--key` and `--value` in consumer
  and producer; `--kafka` has no short form.
- Keep settings loading in `settings.py`, key binding parsing in `keymaps.py`,
  supported-theme resolution in `themes.py`, and the shared `KaskadeApp` in
  `app.py`. Settings failures retain valid
  values and produce an in-app warning; keep `examples/settings.yaml`
  synchronized. Theme precedence is CLI, settings, then `eva01-berserk`, with
  the original `eva01` and all Textual built-in themes available. Custom
  `themes` never replace those names; invalid definitions and properties are
  skipped with a warning.
- `--aws region=<region>` enables Amazon MSK IAM in admin, consumer, and sandbox
  population. Validate repeatable `--aws property=value` settings before client
  construction. Do not raise the `aws-msk-iam-sasl-signer-python>=1.0` baseline
  without using newer functionality.
- Local JSON, Avro, and Protobuf use raw framing by default. Select Confluent
  framing explicitly through global or field-scoped properties; never infer it
  from payload bytes.
- Registry provider selection is explicit and defaults to Confluent. Native
  Apicurio uses supported official deserializer properties and its v3 API; keep
  provider-specific validation, framing, and metadata behavior isolated.
- Keep native Apicurio Registry and OAuth token-endpoint TLS contexts separate.
  Preserve Apicurio's official shared-CA behavior by applying
  `apicurio.registry.tls.certificates` to both contexts. Registry client identity
  material must never reach the IdP. Use the official
  `apicurio.registry.auth.client.scope` property. Preserve native token
  expiry/401 refresh and deterministic HTTP client cleanup.

## Producer

- Producer serializers live in `kaskade/serializers/`. Encoding stays
  independent of the consumer deserializers; both share local schema loading
  and Registry schema lookups, with references, in `kaskade/schemas/`.
  Serializer and JSON Schema validation errors name paths and rules and never
  repeat record content.
- `-k` and `-v` alone choose each field's serializer; the composer has no
  serializer selector. Local `--json`, `--avro`, and `--protobuf` schemas never
  write Registry framing. `registry` chooses schemas the way the official
  serializers do (Confluent `TopicNameStrategy`, Apicurio `TopicIdStrategy`) and
  runs lookups and registration through `run_blocking`. It registers only with
  auto-registration enabled and one local schema file per field, references
  first under their reference names; it encodes with the schema fetched back by
  the returned ID. Composed Avro and Protobuf JSON is the shape the consumer
  shows, so copied records round-trip.
- `--protobuf` takes `descriptor=` or `source=`, never both, in both commands.
  Sources compile once per process with the bundled `protoc`; imports resolve
  from the source's folder, then `include=` folders in order, then bundled types.
  Only `include=` merges repeated values; other properties keep the last. Confluent
  registers serialized descriptors; Apicurio registers `.proto` text, so it
  needs `source=`.
- Producer dedicated options (`--acks`, `--compression`, `--idempotence`) apply
  only when passed, above `--kafka` and below `-b`. Let `confluent-kafka` reject
  incompatible settings; never adjust them silently.
- Report delivery only after the broker callback succeeds; the
  `producer.delivery` deadline bounds the wait. Allow one delivery at a time,
  keep the draft after success and failure, and flush within `producer.flush`
  on shutdown. Never log Key, Value, or Header content.
- Editors highlight JSON input with a tree-sitter query whose captures are Rich's
  `json.*` style names, colored from `KaskadeApp.semantic_styles()`, so the
  producer matches the consumer in every theme.
- The `--source` JSON draft uses the headless producer document shape (#117): ordered
  `headers` of `key`/`value`, and `key`/`value` objects with `content`. Never
  produce a draft without an explicit `Ctrl+S`.

## Data Loading and Consumer Records

- Render topic metadata before record and consumer-group metrics. Batch
  partition-offset requests and bound consumer-group offset concurrency; do not
  create temporary consumers for admin metrics.
- Only `KafkaException` and client-rejected `ValueError` make admin metrics
  unavailable. Other exceptions are programming errors: log them with a
  traceback and keep them fatal.
- `GROUP_AUTHORIZATION_FAILED` on a listed group hides that group; it is not a
  refresh failure. Listing failures and other group errors still are.
- Preserve the last complete metrics during refresh. Never overlap automatic,
  manual, resumed, or post-mutation refreshes; coalesce non-periodic requests in
  the shared refresh coordinator.
- Admin auto-refresh pauses outside the topic list; `USAGE.md` owns its default
  and configuration.
- Pass Kaskade's `logger` to every `confluent-kafka` client so client warnings,
  such as properties meant for another client type, reach the log file and
  never the terminal.
- Never run blocking Kafka calls on Textual's event loop; use
  `concurrency.run_blocking`, which finishes the call before propagating a
  cancellation. The consumer converts each polled batch in one such call.
  Constructing a `ConsumerService` performs no network I/O: the CLI calls
  `start()` before the TUI opens to report connection errors, and `consume()`
  starts it lazily in a worker thread, so filter changes rebuild the consumer
  off the UI thread.
- Consumer options live in the frozen `ConsumerSettings`; adding one changes
  only the CLI and that dataclass. `KaskadeConsumer.new_consumer()` is the
  single place a `ConsumerService` is built, and `ListRecords` receives it as
  a factory.
- `consumer --earliest` subscribes to all partitions with
  `auto.offset.reset=earliest`. Repeatable
  `--partition PARTITION[:OFFSET|earliest]` uses manual assignment and must not
  fetch unlisted partitions. Numeric offsets, including `0`, are absolute.
- Handle recognized key and value deserialization failures independently per
  record. Preserve the configured deserializer for later records, expose BYTES
  fallback diagnostics in details, tooltips, copy, and export, and keep broker
  failures and unexpected exceptions fatal.
- Details, copy, and export share the versionless contract in
  `schemas/consumer-record.schema.json`; treat the schema as authoritative and
  keep its examples and conformance tests synchronized. Preserve ordered
  headers, independent key/value Registry metadata, sibling error and BYTES
  fallback metadata, and null-content semantics without restating the full
  contract here.

## TUI Interaction

- Preserve arrows, `h`/`j`/`k`/`l`, and `g`/`G` navigation. Keep shortcuts safe
  for tmux and Zellij. Quit is `ctrl+c`; never add `ctrl+q` or a copy alias for
  `ctrl+c`.
- Use stable binding IDs represented in `KNOWN_BINDING_IDS`. Visible bindings
  need concise Title Case descriptions and useful tooltips; update examples and
  tests when adding or renaming them.
- Plain-character shortcuts must not intercept input. `?` opens Help normally;
  `f1` remains available from focused text inputs.
- Contextual entity copy uses `y` and Textual's OSC 52 API. Keep it out of the
  Footer but available in Help and Commands. `USAGE.md` owns the compatibility
  matrix. Selected-text copy is `Cmd+C` on macOS or `Ctrl+Shift+C` on Linux.
- Keep the command palette on `:` and `ctrl+p`. Include contextual actions,
  exclude duplicate navigation and maximize/minimize actions, and replace
  Textual's Keys command with contextual Kaskade Help.

### Footer and Help

Binding declaration order controls the Footer:

- Main screens: contextual actions, then `Quit`, `Help`, `Commands`.
- Action modals: primary action, `Back` or `Cancel`, then `Help`.
- Read-only modals: `Back`, then `Help`.
- Help: only `esc Back`.

Use `modal_bindings(...)` so Help is appended last. Do not put Help on the base
modal class, because inherited bindings are merged first. Show implicit primary
keys such as Enter in the Footer.

Help is a centered `ModalScreen` that snapshots and groups the underlying
screen's effective bindings. It must show every alias, focus its command table,
restore prior focus on close, use `Help — <Context>`, and show application and
project information above the commands. Use the standard Footer with only
`esc Back`; `?`, `f1`, and `q` may also close Help without duplicate Footer
entries.

## Layout and Themes

- Keep shared styling in `kaskade/styles.css`; admin, consumer, and producer inherit
  `KaskadeApp.CSS_PATH`. Put main-table borders, titles, subtitles, and loading
  state on `TableFrame`.
- Every root screen uses the shared one-line header: version on the left and
  Kafka `bootstrap.servers` on the right, prefixed by a non-empty
  `KANTRIP_PROFILE` as `profile · server`. The profile is display-only; never
  read or render any other `KANTRIP_*` value. Preserve semantic contrast,
  truncate the server before the profile and Kafka text before the version, use
  one row of panel padding, and leave one column around the root view.
- Deliver record JSON through Textual's file-delivery API from both the table and
  Record Details. Expose Export in Help and Commands, not the Footer.
- Use Title Case for visible titles, headings, tabs, commands, and field labels.
  Toasts authored by Kaskade are concise and omit final periods; binding
  tooltips and CLI diagnostics remain sentences.
- Centered modals have one outer border, semantic theme backgrounds and colors,
  constrained width, and a compact Footer. The command palette and forms use
  width `72` capped at `90%`; smaller selectors may be narrower. Help keeps one
  size in every context: width `100` capped at `90%`, height `80%`.
- Truncated text is ellipsized and revealed in a tooltip: table cells through
  `TruncatedTooltipDataTable`, and metadata box labels and one-line values
  through `MetadataCell`.
- Below 80 columns, use Textual's `-narrow` breakpoint: modals and the palette
  fill available width, and Help fills the screen.
- For tabbed modals, border and title the outer `TabbedContent`; inner tables
  remain borderless. Put counts in tab labels such as `Partitions [50]`.
- Table backgrounds are transparent. Primary tables keep focus-aware borders;
  nested detail tables use `details-table`.
- Use public Textual APIs and never reuse a private Textual member name. The
  only exception is `StretchyDataTable._compute_row_renderables`, which
  ellipsizes cells; keep it documented and guarded by `TestPrivateTextualHook`,
  and keep `textual` capped below the next major version.
- Style CSS with semantic variables and Rich renderables with semantic names,
  never Eva01 hex values.
- `KaskadeApp` synchronizes Rich semantic colors from the active theme and on
  theme changes, using Textual's fallbacks for omitted colors. Strip `ansi_`
  before passing Textual ANSI tokens to Rich. Use Textual's nested theme
  provider rather than registering another one.
- Verify visual work with both Eva01 variants, a light theme, and an ANSI theme. Keep theme,
  responsive layout, modal, border, and Footer behavior covered in
  `tests/unit/tests_themes.py`.

## Verification and Repository Structure

Run the relevant focused tests plus:

```text
uv run --locked python -m scripts.analyze
uv run --locked python -m scripts.tests
```

Add focused keymap or theme assertions when changing those conventions. Unit
fixtures live in `tests/unit`; E2E tests live in `tests/e2e`, use Confluent Kafka
and Schema Registry through Testcontainers, and should rely on conditions and
public Textual APIs rather than sleeps or private widget state. Unit tests never
touch the developer's log or settings files: `tests/unit/__init__.py` points the
XDG config and state directories at a temporary directory, and tests that invoke
the CLI call `close_log_handlers_on_cleanup` so `assertLogs` leaks no handler.

E2E runs in the pre-push hook and CI only when a change touches a path outside
the documentation-only pattern. The pattern appears twice, as the `tests-e2e`
`exclude` in `.pre-commit-config.yaml` and as `E2E_EXEMPT` in the CI
`e2e-selection` job; keep them identical (a unit test checks it), and add a path
only when nothing under `tests/e2e` or `kaskade/` reads it.

Generated SVGs in `images/` come from `uv run python -m scripts.banner` and
`uv run python -m scripts.screenshots`; neither needs Kafka. The screenshot
command emits framed README images for admin, consumer, consumer Record
Details, and producer, the order the README shows them. Use absolute `raw.githubusercontent.com` URLs targeting `main`.
README screenshots form a 2x2 grid of equal 50% table columns at 100% image
width. Never leave
box-drawing glyphs as SVG text: Linux and Android take them from fallback fonts
whose cells differ from the monospace grid, which splits borders and squeezes
border titles.
`scripts.draw_box_glyphs` draws them as paths; extend its `BOX_GLYPHS` when a
new border style appears.

The static site source lives in `site/`. Keep its slogan and capability claims
aligned with `README.md`, assemble its generated SVG dependencies exactly as the
Pages workflow does, and validate pull requests without requiring a deployment.
Only pushes to `main` deploy the uploaded artifact. The hero resolves the latest
stable version from GitHub Releases at runtime; never hard-code a release tag,
and retain a link to the releases index when the request is unavailable. The
social preview is `images/social-preview.svg`, rendered to
`site/social-preview.png` as [Development](DEVELOPMENT.md#website) describes;
draw its frames as shapes, never as box-drawing glyphs. The site's demo
has admin, consumer, and producer tabs. `scripts.demos` records each scene
from the real app with Pilot over the `scripts.screenshots` mock data, as
text frames in `site/demos.json`, colors in `site/demos.css`, and the last
frame in `index.html`; never edit them by hand. Line and block glyphs become
cells drawn with CSS, and an unmapped one fails the recording. The `demos`
pre-commit hook rerecords them when `kaskade/` changes, and a unit test fails
when they are stale. The site follows the system color scheme until a
visitor picks one with the header toggle; `site/theme.js` loads synchronously
and stores only an explicit choice that differs from the system's.

Keep the manual Kafka environment self-contained in `sandbox`; never share its
fixtures or models with tests. Maintain one topology with one Confluent Kafka
broker, Apicurio Registry, and Confluent Schema Registry, without a web UI.
The `errors` topic covers valid and malformed Registry payloads plus invalid
UTF-8 headers. Keep topic registration lambda-free through named
`Populator.populate_*` entrypoints.

Reusable script logic belongs in `scripts/__init__.py`; executable modules stay
focused on workflows.

## Releases, Commits, and Pull Requests

- For release tasks, follow [Release Checklist](RELEASE_CHECKLIST.md), including
  shared checks and the pre-release, major, minor, or patch review. Record
  evidence in the task report and obtain explicit approval before submitting an
  announcement.
- Stable and PEP 440 pre-release tags (`vMAJOR.MINOR.PATCH`, plus `aN`, `bN`, or
  `rcN` suffixes) on `main` are the only release-version source. Hatchling and
  hatch-vcs derive metadata; never add a static version.
- GitHub Releases are the changelog. Do not add a maintained changelog or
  version-bump commit, and do not hard-code the current version in documentation
  or release commands. Use `kaskade --version`, `MAJOR.MINOR.PATCH`, or Git
  metadata.
- The protected release workflow builds once, verifies the tag, and publishes
  those artifacts to PyPI and GitHub after approval.
- PR and issue bodies are a few plain sentences or bullets: what changed, why,
  and how it was tested. Add details only when they help the reader.
- Use Conventional Commits for commit and PR titles, with short imperative
  descriptions. Release notes derive from squash titles; use accurate user-facing
  types such as `feat`, `fix`, `perf`, `docs`, `fix(security)`, and dependency
  `build(deps)` or `chore(deps)`.
- End commit messages and PR descriptions with
  `Assisted-by: <AI model> <version>` after a blank line, using the actual model.
  It is the only attribution and the last line: do not add `Co-Authored-By`
  trailers or "Generated with" footers, even when a tool's defaults ask for them.

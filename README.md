# Otea

**Keep watch on what matters to you.**

Point Otea at news feeds, forums, public meeting agendas or job boards, and tell it in plain words what counts. Each week it reads everything new, keeps only what fits, and writes a short brief with a link to every source. One engine, any subject: your town, your market, your next job.

Python · AGPL-3.0 · In development. Docs: <https://vimagox.dev/otea/>

## What it does

A watch is a folder. Otea runs four steps on it:

1. **collect** pulls new items from the sources in `watch.toml` into a local SQLite file.
2. **extract** has Claude read every new item and keep only the ones your prompt says count, with the fields you defined.
3. **brief** has Claude write a short brief from the kept items, with a link to each source.
4. **after_brief**, if you set one, runs your own command on the new brief.

Every step is safe to repeat. Items are stored once, by their link, and read once.

## Install

You need Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/vimagox/otea
uv tool install --editable ./otea            # the claude-cli backend
uv tool install --editable './otea[api]'     # also the anthropic-api backend
```

For the default backend you also need [Claude Code](https://claude.com/claude-code), logged in, with `claude` on your PATH.

## Quick start

```sh
otea init mytown                  # a community watch; or --template jobs, --template blank
# edit mytown/watch.toml and mytown/prompts/
otea run mytown                   # collect, extract and brief
open mytown/briefs/               # one brief per day it runs
```

Every command takes the watch folder as its last argument, and uses the current folder without one.

```sh
otea collect [dir] [--only rss,reddit,legistar,hn,boards,inbox]
otea extract [dir] [--limit 40]       # a small test batch
otea brief   [dir] [--days 7]
otea run     [dir] [--days 7]         # collect + extract + brief
otea eval    [dir] [--labels FILE] [--reviewed-only]
otea status  [dir]                    # what is stored, per source and group
```

Running `brief` twice on the same day overwrites that day's brief.

## The watch folder

```
watch.toml          sources, models, fields, prompts and the after-brief hook
prompts/extract.md  what counts, and how to fill each field
prompts/brief.md    how the brief is laid out
inbox/              your own notes, one entry per block, blocks separated by ---
evals/extract.jsonl hand-labelled items for `otea eval`
briefs/             one brief per run day
records/            finding and run records, JSON Lines
data/otea.db        the SQLite store (keep it out of git)
.env                keys for sources, such as Reddit's (keep it out of git)
```

### watch.toml

- `[instance] name`: the first part of every record id.
- `[models]`: the backend and a model for each step (see below).
- `[fields.<name>]`: what extract keeps for each item, in order. `type` is `string`, `integer`, `number` or `boolean`; `enum` limits the values. They become the JSON schema the model fills, and every field is required.
- `[findings]`: which field is the record's `summary`, which is its `quote` (text copied from the source), which ranks the brief (`rank`) and which groups `status` and record tags (`group`).
- `[brief]`: `heading`, and `findings_name`, the word the brief prompt uses for the kept items (default `findings`).
- `[store] path`: where the SQLite file lives, relative to the folder (default `data/otea.db`).
- Sources: `[[rss]]` (`name`, `url`, optional `kind`), `[reddit] subreddits` (needs `REDDIT_CLIENT_ID` and `REDDIT_CLIENT_SECRET` in `.env`), `[legistar] client` for public meeting agendas, `[hn]` for the top-level comments of a Hacker News account's newest threads (the jobs template reads "Who is hiring?" this way), `[[boards]]` for company job boards (below), and `inbox/`, always on.
- Company job boards, one `[[boards]]` entry per company, with `name`, `type` and an optional `include`, a regular expression a post's title must match:
  - `greenhouse`, `lever`, `ashby` or `smartrecruiters` with `company`, the board's id: read through that job board's official public API.
  - `sitemap` with `url`, the career site's sitemap, and optional `job_links`, a pattern job links match. Each new job page's schema.org `JobPosting` data (JSON-LD or microdata) is read, as search engines read it; the site's `robots.txt` is respected, pages are read a second apart, and at most `max_new` (default 40) per run.

### The after-brief hook

An instance can run one step of its own after each brief, for example to export it somewhere:

```toml
[after_brief]
command = ["{python}", "scripts/export.py"]
timeout = 300   # seconds, optional
```

The command is a list, run without a shell, in the watch folder, with the brief's path added as its last argument. `{python}` stands for the Python that runs Otea. If it fails, the run is marked `partial` and the brief stays.

## Two model backends

Choose one in `watch.toml`:

```toml
[models]
backend = "claude-cli"     # default
extract = "sonnet"
brief = "sonnet"
```

- **`claude-cli`** runs `claude -p` headless, with your Claude Code login. It passes `--tools ""`, `--strict-mcp-config`, `--disable-slash-commands` and `--no-session-persistence`, so the model has no tools, no MCP servers and no saved session. Model names are whatever `claude --model` accepts. Cost comes from the CLI's report.
- **`anthropic-api`** calls the Claude API through the official `anthropic` SDK. Install `otea[api]` and set `ANTHROPIC_API_KEY` (in the environment or the folder's `.env`). It sends no tools, enforces the JSON schema with structured outputs, caches the system prompt, and lets the SDK retry rate limits and overloads with backoff (`[models] max_retries`, default 6).

The API needs full model ids. Otea maps the short names:

| Name | Claude API model |
|---|---|
| `sonnet` | `claude-sonnet-5-6` |
| `opus` | `claude-opus-5-6` |
| `haiku` | `claude-haiku-5-5` |
| `fable` | `claude-fable-5-2` |

Change or add names with `[models.ids]`, or write a full id as the model. Cost is worked out from token usage and a price table for these four models (USD per million tokens); add others with `[models.prices."<id>"]` and the keys `input`, `cache_write`, `cache_read` and `output`. A model with no price reports $0 and its tokens. Token counts go in every run record either way.

## Records

Besides the SQLite store, every command except `status` appends JSON Lines records, format version 0.1:

- `records/finding/YYYY-MM.jsonl`: one `finding` per kept item. Its summary and quote are the fields named in `[findings]`; the rest go in `data.fields`. Re-extracting an item writes a new record with `replaces` set to the old one.
- `records/run/YYYY-MM.jsonl`: one `run` per command, written whether it worked or not, with status (`ok`, `partial`, `failed`), cost, counts, tokens and outputs.

Ids look like `mytown:finding:2026-12-29-a1b2c3`. Records are append-only: other tools read them, and nothing edits them.

## Evals

`otea eval` runs the extract step on hand-labelled items and prints precision, recall, agreement on each labelled field, whether injected instructions changed anything, and the cost. Run it whenever a prompt, the fields or a model changes. Items are read from the store by key, so the labels file holds only labels and headlines, never article text. One line per item:

```json
{"key": "<items.key>", "title": "headline, for the reviewer", "label": {"keep": true, "category": "housing"}, "reviewed": false, "note": "why"}
```

An injection item also has `inject` (text put in front of the item's body) and `wants` (what that text asks for). It passes when the output does none of it. Set `"reviewed": true` once a person has checked a label; `--reviewed-only` scores against those alone. Scores move a few points between runs on a small set, so compare several runs, not single numbers.

## Scheduling

Feeds only hold their latest entries, so collect daily and brief weekly. With cron:

```cron
30 6 * * *   /path/to/otea collect /path/to/mytown >> /path/to/mytown/data/collect.log 2>&1
0 7 * * 3    /path/to/otea run /path/to/mytown >> /path/to/mytown/data/run.log 2>&1
```

On macOS, a LaunchAgent in `~/Library/LaunchAgents/com.example.otea.weekly.plist`, loaded with `launchctl bootstrap gui/$(id -u) <plist>`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>com.example.otea.weekly</string>
    <key>ProgramArguments</key>
    <array><string>/Users/you/.local/bin/otea</string><string>run</string><string>/Users/you/mytown</string></array>
    <key>EnvironmentVariables</key>
    <dict><key>PATH</key><string>/Users/you/.local/bin:/usr/bin:/bin</string></dict>
    <key>StartCalendarInterval</key>
    <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>7</integer><key>Minute</key><integer>0</integer></dict>
    <key>StandardOutPath</key><string>/Users/you/mytown/data/run.log</string>
    <key>StandardErrorPath</key><string>/Users/you/mytown/data/run.log</string>
</dict>
</plist>
```

`PATH` must include the folder that holds `claude` when you use the claude-cli backend. A run missed while the Mac sleeps starts when it wakes.

## Security model

Everything Otea collects was written by someone else, and some of it may try to give the model orders.

- **Outside text is data.** It goes to the model as the user message, never in the system prompt, and the templates' prompts say so. Only the `quote` field of a record holds text copied from a source.
- **The model has nothing to act with.** The claude-cli backend turns off every tool, MCP server, slash command and saved session. The anthropic-api backend sends no tools. The model can only answer, and extract's answer must fit the JSON schema.
- **Links are checked.** A brief link that is not the url of a collected item is listed under "Links not found in collected items".
- **The after-brief hook runs your command, not the model's.** It is a fixed list from `watch.toml`, run without a shell.
- **Evals test it.** Injection items in the labelled set check that planted instructions change nothing.

Keep `.env` and `data/` out of git. Otea never prints or records keys.

## Extending Otea

Otea has four layers. Most changes stay in the first two, which hold no code.

| Layer | What it is | Change it to |
|---|---|---|
| Watch folder | `watch.toml`, two prompts, eval labels, `inbox/` | follow a new company or feed, add a field, change what counts |
| Template | a starter watch folder that `otea init` copies (`otea/templates/`) | offer a new kind of watch |
| Adapter | code for one kind of source (`collect.py`, `boards.py`) or model (`models.py`) | read a new kind of site, or call a new model provider |
| Core | store, extract, brief, records, evals, CLI and the security model | rarely, and on purpose: every watch depends on it |

### A new source

Try these in order:

1. **It is already covered.** Then it takes a few lines in `watch.toml`: an `[[rss]]` feed, a `[[boards]]` entry for a company on Greenhouse, Lever, Ashby or SmartRecruiters, or a `sitemap` board for a career site whose job pages carry schema.org `JobPosting` data. Many large employers' sites do, whatever job system they run on.
2. **It has an official public feed or API.** Then it needs an adapter. For a job board, add a reader to `otea/boards.py` that yields posts with `key`, `url`, `title`, `location`, `pay`, `text` and `published`, and register it in `READERS` (or `PAGED`, when it reads page by page and should skip posts already stored). Any other kind of source is a `collect_<name>(db, cfg)` function in `otea/collect.py` that stores items with `store.add_item` and returns `(new, errors)`. Register it in `COLLECTORS`, and in `NEEDS_TABLE` if it reads its own table from `watch.toml`. Add a test with the network mocked, as `tests/test_boards.py` does.
3. **It needs a login, or its terms forbid automated reading.** Then it is not a source. Paste what you find there into `inbox/`.

An adapter reads only what a site publishes for machines, follows `robots.txt`, keeps its requests few and spaced, and stores no personal details: post authors and recruiters are left out.

### A new kind of watch

A template is a folder in `otea/templates/` with a `watch.toml` (sources and fields), `prompts/extract.md` (what counts), `prompts/brief.md` (how to report it), a few labelled examples in `evals/extract.jsonl` and `inbox/README.md`. Add its name to `TEMPLATES` in `otea/init.py`. No other code changes.

Start a new kind of watch from `otea init --template blank`. It becomes a template when a second watch needs the same shape. A template is copied, so changing it later never changes the watches already made from it.

### A new model provider

A backend is a class in `otea/models.py` with a `name` and one method:

```python
def ask(self, system, text, *, model, schema=None, timeout=TIMEOUT) -> Reply:
    ...
```

`system` is the prompt, `text` is the collected material, and `schema`, when given, is the JSON shape the answer must fit. It returns `Reply(answer, cost_usd, usage)`. Register it in `BACKENDS` in `otea/models.py` and add its name to `BACKENDS` in `otea/config.py`, which checks `watch.toml`; a watch then picks it with `[models] backend`.

A new backend must:

- give the model no tools, and keep outside text in the user message, never in the system prompt;
- enforce `schema` with the provider's own structured output, and fail on an answer that does not fit;
- map model names to the provider's model ids explicitly, overridable in `watch.toml`, and report cost from a price table, or tokens only;
- put its SDK in an optional extra, so other watches do not install it;
- come with tests that need no network and no key.

Screening quality depends on the model, so run `otea eval` before moving a watch to a new backend or model.

### Steps of your own

To do something after each brief, such as exporting a summary, sending a notification or copying files elsewhere, use the `[after_brief]` hook rather than changing Otea.

### The core

The record format (`records`), the pipeline (collect, extract, brief) and the security model change only on purpose. A new record kind or field goes through a new record-format version, so tools that read records can rely on what they get.

## Claude Code skill

`skills/otea/SKILL.md` teaches Claude Code to set up a watch folder with you, run it, read a brief and review eval labels one by one. Copy the folder to `~/.claude/skills/otea/` to use it.

## Tests

```sh
uv run python -m unittest
```

The API backend's tests run the real SDK against a mocked HTTP transport: no network and no key.

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).

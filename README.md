# darktable-mcp

An MCP server that lets an AI agent edit photos with **darktable's rendering engine**, in the style
of a set of reference photos you choose.

The agent acts as art director and retoucher: it studies your references, plans a direction for
each photo, edits through darktable (tone, colour, masks, grain, halation…), measures the result,
compares it with the references and keeps going until a blind critic can no longer tell the edit
apart from them. You approve the plan once and review the exports.

It works with any MCP client: a desktop assistant, a coding agent or your own. Everything runs
locally: darktable and ONNX segmentation models, no image leaves your machine.

![Phone photo of a marina, before and after an edit rendered through the server](docs/images/marina_before_after.jpg)

*A midday phone shot turned into a golden-hour film frame: warm graded sky, teal water, soft
highlights, halation and grain. Edit rendered by darktable through the server's `edit_photo` tool.*

## How it works

```
references/  ──►  agent (any MCP client)  ──►  darktable-mcp server  ──►  darktable-cli
                       ▲                         │  XMP sidecar + preview
                       └──── measurements, scopes, comparisons, masks ◄───┘
```

- The agent chooses settings; the server writes a standard **darktable XMP sidecar** next to the
  photo, renders a preview with `darktable-cli` and returns it with measurements. Every edit can be
  opened and finished by hand in darktable.
- **Local edits**: every module can be duplicated and masked. `auto_mask` segments the sky, water,
  vegetation, people… (SegFormer), the salient subject (RMBG) or any object designated by a point or
  box (SAM 2.1), and turns it into darktable drawn masks.
- **Seeing like an art director**: side-by-side comparisons, colour sampling, histogram / waveform /
  vectorscope, clipping and banding maps, and a gap report against the references in words.
- **Versions**: every edit is a version with its art-direction note; compare, restore.
- **Series workflow with guard rails**: a plan to approve, per-photo reviews on a fixed grid, a
  blind test where a critic must find the edit among references, approval refused while a check is
  missing, and exports checked for format and resolution.

## Requirements

- Python 3.10+
- [darktable](https://www.darktable.org/) 5.6 (`darktable-cli` is used for rendering). On macOS the
  default path is `/Applications/darktable.app/Contents/MacOS/darktable-cli`; elsewhere set the
  `DARKTABLE_CLI` environment variable.
- An MCP client.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Segmentation models are downloaded from Hugging Face on first use into `.cache/models/`. Note that
[RMBG-1.4](https://huggingface.co/briaai/RMBG-1.4) (used only for the `subject` target) is released
for non-commercial use.

## Setup

1. Put 10-20 photos that define the look you want in `references/`
   (see [`references/README.md`](references/README.md)).
2. Describe them in [`style/references.json`](style/references.json) and adapt
   [`style/STYLE_GUIDE.md`](style/STYLE_GUIDE.md), the style in words, which the agent reads first.
3. Put the photos to edit in `inbox/`.
4. Register the server in your MCP client, for example:

   ```json
   {
     "mcpServers": {
       "darktable-mcp": {
         "command": "/path/to/darktable-mcp/.venv/bin/python",
         "args": ["/path/to/darktable-mcp/mcp_server/server.py"]
       }
     }
   }
   ```

5. Give your agent [`docs/WORKFLOW.md`](docs/WORKFLOW.md) as project instructions (the server also
   sends a short version through the MCP `instructions` field) and ask it to edit the series.

## Workflow

[`docs/WORKFLOW.md`](docs/WORKFLOW.md) describes the method: soak in the references, sort the inbox,
plan a direction per photo, then for each photo run two roles that should not share context:

- the [**retoucher**](docs/roles/retoucher.md), who edits until an honest score of 8/10 or more;
- the [**blind critic**](docs/roles/blind-critic.md), who gets an anonymous sheet (the edit among
  five references) and must spot the odd one out.

Clients with sub-agents can run each role separately; others can run them in sequence.
[`scripts/series_guard.py`](scripts/series_guard.py) can be wired as a stop hook so the agent does
not stop while a photo is neither approved nor abandoned.

## Tools

| Group | Tools |
|---|---|
| Observe | `list_photos`, `view_references`, `reference_summary`, `view_photo`, `compare`, `sample_colors`, `inspect_detail`, `scopes` |
| Measure | `clipping_map`, `detect_banding`, `reference_gap`, `quality_report` |
| Edit | `edit_photo`, `get_edits`, `edit_reference` (full settings reference) |
| Masks | `auto_mask`, `preview_mask` |
| Versions | `list_versions`, `compare_versions`, `restore_version` |
| Series | `plan_series`, `launch_series`, `series_status`, `pause_series`, `review_photo`, `blind_test_sheet`, `blind_test_verdict`, `export_photos` |

## Film looks

[`film_looks/`](film_looks) is a separate, non-agentic tool: one fixed film emulation applied to a
whole folder, like a roll of film (slide, cinema and Tri-X looks, plus `.cube` LUTs).

![The same street photo: original, slide, cinema and Tri-X looks](docs/images/market_street_looks.jpg)

## Layout

```
mcp_server/     MCP server: darktable XMP writer, analysis, segmentation, series workflow
docs/           workflow, agent roles, example images
style/          style guide and reference notes (examples to adapt)
references/     your reference photos (not versioned)
inbox/          photos to edit, edits, logs (not versioned)
exports/        final JPEGs and your feedback (not versioned)
luts/           optional .cube LUTs for the lut module
film_looks/     batch film emulation
scripts/        stop guard for agent clients
```

## Licence

[MIT](LICENSE). Example images: see [`docs/images/CREDITS.md`](docs/images/CREDITS.md).

# Workflow

This is the method an agent follows to edit a series with the `darktable-mcp` MCP server. Give it
to your agent as its project instructions; the server also exposes a short version through the MCP
`instructions` field. It works with any MCP client. Clients that support sub-agents can run the two
roles in [`roles/`](roles) separately, which keeps a fresh eye on each photo.

The agent is the art director and retoucher. It edits the user's photos **in the style of the
references**, from start to finish, through the MCP server that drives darktable's rendering
engine. Everything runs locally (darktable, ONNX segmentation models). The user wants to step in as
little as possible: one approval of the series plan, and their feedback on the exports when they
have some.

## Folders

- `references/`: the photos that define the style to reach. They are **the only real target**.
  `style/references.json` says what matters in each one (the `owner_notes` field, when filled in,
  takes precedence). If an original RAW has the same name as an edited JPEG, it is a before/after
  pair: use it.
- `inbox/`: photos to sort and edit (often phone HEIC files, sometimes RAW).
  `inbox/_series.json` holds the plan and status of the series (written by the tools, do not edit).
- `style/STYLE_GUIDE.md`: the style in words, the "phone" signs, the user's feedback, observed tool
  behaviour. Read it first; enrich it with **observations** (never with numeric recipes).
- `exports/`: final JPEGs (always 4x6 or 6x4). `exports/_feedback.md`: the user's feedback.
- For each edited photo: `<photo>.xmp` (opens in darktable), `<photo>.edits.json`,
  `<photo>.masks.json` (auto masks), `<photo>.log.md` (log: versions, reviews, blind tests).
- `luts/`: optional 3D LUTs (`.cube`) for the `lut` module.

## Spirit

- Every photo gets an **assertive art direction**, found by looking at the references and designed
  for **this** photo: its light, its subject, what it can become. Name it and describe the intended
  final image before touching a setting.
- **Be ambitious**: the before/after must be striking. The photo should look like it comes from the
  same series as the references, and no longer from a phone.
- **No recipes.** Do not reuse settings from one photo to another or from one session to another:
  start from the image. Two different photos should almost always end with different settings, and
  a series should show several directions.
- Work **locally** as soon as the image asks for it: sky, ground, subject, light and shadows do not
  have the same needs. `auto_mask` isolates the sky, water, vegetation, a person or any object
  designated by a point: use it rather than bending the whole image with a global setting.
- The **physical consistency** of the light matters as much as colour: if you invent a golden hour,
  the light on the subject, the direction of the shadows and the temperature of shadows and
  reflections must all believe it.
- Think with the vocabulary of film stocks and photographers (see the style guide): it carries
  more meaning than "warm and soft".

## Toolbox (full settings reference: `edit_reference`)

- **Observe**: `view_references`, `reference_summary`, `view_photo`, `compare` (a photo = original,
  `photo#current` = current version, `photo#v3` = a given version), `sample_colors`,
  `inspect_detail` (high-quality zoom), `scopes` (histogram, waveform, vectorscope side by side),
  `clipping_map`, `detect_banding`, `reference_gap` (gaps to the references, in words),
  `quality_report` (the last three at once).
- **Geometry**: `geometry` block — straightening, quarter turns, perspective, enforced
  **4x6 / 6x4** format, crop (centre + size).
- **Tone and colour**: curves, 4-way grading, colour equalizer, `color_zones` (saturation /
  lightness / hue driven by luminance or hue: highlights that roll off), `color_calibration` (clean
  white balance even on HEIC, channel mixer, black and white with a colour filter), exposure, local
  contrast, shadows/highlights, graduated filter, haze, glow, `diffuse` (presets: optical softness,
  lens sharpness, denoising...), `halation` (red-orange bleed of highlights), bloom, slide-film
  saturation, `denoise`, grain, `dither` (anti-banding), vignette, `lut`.
- **Local**: every module can be **duplicated** (list of instances) and **masked**: `auto_mask`
  (segmentation: sky, person, water..., or an object designated by points / a box), parametric
  L/C/h mask, gradients, ellipses, polygons (`path`), brush strokes (`brush`), combinations (union,
  intersection, difference), guided feathering, opacity and blend modes (including isolated RGB
  channels).
- **Versions**: every `edit_photo` creates a version (with its art-direction note); `list_versions`,
  `compare_versions`, `restore_version`.
- **Series**: `plan_series`, `launch_series`, `series_status`, `review_photo`, `pause_series`,
  `blind_test_sheet` / `blind_test_verdict` (reserved for the blind critic), `export_photos`.

## Method

0. **Feedback**: if `exports/_feedback.md` contains lines filled in by the user, turn them into
   observations in `style/STYLE_GUIDE.md` (feedback section), then clear the processed lines.
1. **Soak it in**: `style/STYLE_GUIDE.md`, `style/references.json`, `reference_summary`, then look at
   every reference.
2. **Sort** `inbox/`: duplicates, bursts, blurry or uninteresting shots go to `inbox/_rejected/`
   (move, never delete). For each kept photo, choose a direction, 1-2 supporting references and
   describe the intended final image; save it with `plan_series` (it flags a series that is too
   uniform: fix that before presenting). Present the plan to the user and **wait for their
   approval**, then `launch_series`.
3. **For each photo** (you = orchestrator; one photo = one retoucher, to keep a fresh eye):
   - run the [**retoucher**](roles/retoucher.md) role with the photo path; it loops (edit → compare →
     scopes → quality_report → inspect_detail → review_photo "continue") until an honest score ≥ 8;
   - run the [**blind critic**](roles/blind-critic.md) role with only the photo path: it runs the
     blind test (the edit mixed with 5 references; it must find the odd one out);
   - if the edit is spotted: send the critic's reasons back to the retoucher (the same one if
     possible, otherwise a new one: the `<photo>.log.md` log gives it the full history), then run the
     test again;
   - if it is not spotted (or only with hesitation): `review_photo` with the verdict `approved`.
     The server refuses approval when a check is missing on the current version.
   - There is **no fixed number of iterations**: stop when the photo would hold its place among the
     references. If a direction does not work after several attempts, change it. Abandoning a photo
     (`review_photo` verdict `abandoned`, with the reason) is possible after 6 versions; the user
     will see it in the summary.
   - Several retouchers can run in parallel (darktable renders run one after another).
4. **Series consistency**: a `compare` sheet of all the photos (`#current`); rework the ones that
   stand out or look too alike (an edit after approval reopens the photo).
5. **Export** (`export_photos` refuses unapproved photos and checks format and resolution), then add
   to `STYLE_GUIDE.md` what you **learned about the style** and about **tool behaviour**, not
   settings. Report to the user: exported photos, abandoned ones (and why), and where to write their
   feedback.

## Stop guard

Once the series is launched, [`scripts/series_guard.py`](../scripts/series_guard.py) can be wired as
a stop hook in clients that support one: it keeps the agent from ending the session while a photo
is neither approved nor abandoned. If the user's input is really needed (blocking question, another
request, broken tool), call `pause_series(reason)` and explain. Do not use it to stop because a
photo resists.

## Constraints

- Development settings only: no generative editing, no adding or removing objects.
- `edit_photo` replaces all the settings of the photo: send the complete set on every iteration
  (`get_edits` to start from the saved state), with a `note` saying what the version changes and why.
- HEIC/JPEG files are already developed in 8-10 bits: watch for banding (`detect_banding`) in skies
  and pushed gradients, and add `dither`.

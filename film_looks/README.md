# Film looks: batch film emulation

An alternative to the agent-driven darktable pipeline, independent from it. There is no art
direction per photo: the **same transformation is applied to every photo**, like a roll of film.
Only exposure (gentle automatic normalization) and the 4x6 crop vary.

## Usage

```bash
python3 film_looks/film_looks.py                          # every HEIC in inbox/, slide look
python3 film_looks/film_looks.py --look cinema photo.jpg  # another look, explicit files
python3 film_looks/film_looks.py --look all --sheet       # every look + comparison sheet
python3 film_looks/film_looks.py --lut                    # .cube LUTs (colour only) in film_looks/luts/
```

Outputs go to `film_looks/output/<look>/<photo>.jpg` (sRGB, 4x6, JPEG 95). Sources are never modified.

## Looks (`looks.py`)

- **slide**: dense slide film. Deep blacks, deep blue skies, rich yellows and reds.
- **cinema**: 35 mm motion-picture frame. "Subtractive" colours (a saturated colour gets darker
  instead of glowing), highlights that lose colour as they roll off, halo around light sources,
  diffusing light, clumped emulsion grain, slate-cyan skies, teal shadows and warm light.
- **trix**: Tri-X black and white with an orange filter, slightly warm fibre print, visible grain.

## Pipeline

HEIC/JPEG decoding (Display P3 → linear sRGB) → 4x6 crop → optical softness and slightly less
local contrast (against the phone's HDR look) → auto exposure ±0.4 EV + vignette → highlight
halation → per-channel print curve → hue work and toning in Oklab → grain.

The `.cube` LUTs only contain the colour and tone part (sRGB input): softness, grain and halation
are spatial effects that a LUT cannot carry.

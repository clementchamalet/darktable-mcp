# Style guide

_What the references have in common, described in words. This is not a recipe: each photo is
built by looking at the references, not by copying numbers. Each session should enrich it with
observations, never with settings._

This file is an example written for one set of references. Rewrite it for yours: the agent reads
it first and adds what it learns at the end of every series.

## Shared DNA
**Documentary / cinematic film** photography: it looks like Kodak prints (Portra, Gold,
Ektachrome) or motion-picture frames. Never a "smartphone" rendering.
- **Soft highlights that roll off**, never a burnt digital white.
- **The light tells a credible time of day and weather**: when the image is warm, the lit surfaces
  take the warmth and the shadows go cool.
- **Colour separation** warm / cool, with 1-2 lead colours very present and the rest quiet.
- Skies are **clean**: deep blue, luminous cream, or frank pink or amber depending on the image.
- **Film grain** is present, with a soft texture; detail is never "crunchy" like a phone HDR.
- Black density follows the mood: matte, lifted blacks (pastel, mist) OR rich, deep blacks (documentary).
- Strong framing: low horizon, big sky, silhouettes, off-centre subject, in the thick of the action.

## Art directions seen in the references
1. **Golden-hour film** (sepia skyline, mountain on Kodak, sailing boat at sunset): amber grazing
   light on the subjects, graded sky, warm brown or navy shadows.
2. **Twilight pastel** (rooftops at a pink sunset, lavender gulls, peach surf and seafoam water):
   low contrast, lifted blacks, pink/peach/lavender sky, blue-grey shadows, low saturation, haze.
3. **Luminous backlight** (gulls over a glittering sea): assumed overexposure, cream whites,
   silhouettes, bursting reflections.
4. **Dense documentary** (record bins, brass instruments): strong contrast, deep blacks, warm
   tungsten, dense colours, vignetting.
5. **Night flash / tungsten interior** (musician on the floor, child with a camera): nostalgic orange
   or yellow-green warmth, strong grain, hard light, intimacy.
6. **High-key black and white** (old man and birds): pure but textured whites, firm blacks, grain.

These six families are not a closed list: a photo may call for a direction that mixes or goes
beyond them, as long as it belongs to the same world. `style/references.json` details what matters
in each reference.

## Vocabulary: film stocks, prints, ways of seeing
Words that carry a whole rendering; use them to name a direction and hold it.
- **Kodak Portra 160/400** (especially overexposed): soft skin, cream highlights, shadows drifting
  towards cyan-green, restrained saturation. **Portra 800**: more grain, milky backlight.
- **Kodak Gold / Ultramax**: warm yellows and oranges, slightly olive greens, holiday memories.
- **Kodak Ektar**: saturated but clean, deep reds and blues, very fine grain.
- **Fuji Superia / Pro 400H**: cool greens, magenta in the shadows, pastels (400H).
- **Cinestill 800T / Vision3 500T**: tungsten, night, red halation around lights, teal shadows.
- **Ektachrome / Kodachrome** (slide film): dense blacks, deep blues, firm contrast, "varnished" colours.
- **Tri-X / HP5**: grainy black and white, firm blacks; pushed = harder, more grain.
- **Prints**: fibre paper (deep blacks, warm whites), faded 1970s colour print (yellow-green cast,
  lifted blacks), cross-processing (drifting colours).
- **Ways of seeing**: Saul Leiter (touches of colour, blurred foregrounds, windows), Harry Gruyaert
  (flat areas of saturated colour, hard light), Alex Webb (layers, deep shadows, warm colours),
  Fan Ho (graphic black and white, shafts of light), Joel Meyerowitz (soft Cape Cod light, pastels),
  Wong Kar-wai / Christopher Doyle (neon, motion blur, greens and reds), "Aftersun" (Super 8 golden
  hour, memory).

## "Phone" signs to hunt down (each one is enough to give a photo away)
- HDR-style opened shadows, "crunchy" micro-contrast everywhere, halos along edges.
- Noise smoothing (waxy skin, plastic textures), then grain added on top of a digital flat area.
- Everything sharp from foreground to infinity, no optical softness.
- Electric cyan sky or stepped gradient; blue turning violet in the shadows.
- Pure digital white without texture; highlights that stop abruptly instead of rolling off.
- Uniform saturation on every colour instead of 1-2 lead colours.
- A "correct", neutral white balance without intent; light without a time of day.
- Uncorrected wide-angle distortion (converging verticals, stretched faces at the edges).

## Lessons from a first pass
- What worked: candle-lit cave, golden bronze statue from below, tungsten interiors, koi in deep
  water, pastel lake and cable cars, golden canal.
- What did not: the same recipe applied to half the series (beige-grey / olive / brown skies, one
  of them looking like pollution); "end of day" colour pasted over midday light that stayed neutral
  on the ground; too much local contrast (HDR effect); a sun halo turned into a blotch; washed-out
  lanterns; black and white with burnt whites; not enough variety across the series.
- Cause: no local tools at the time. Masks, multiple instances and the graduated filter now exist:
  the colour of an area is worked in that area.

## Observed tool behaviour (technical facts, not style rules)
- `color_calibration` (temperature in K, 5000 = neutral) warms or cools gradually and cleanly on
  HEIC, whereas `white_balance` shifts the sky at the smallest value.
- `denoise` (nlmeans) only applies to high-resolution renders: invisible on previews, visible in
  `inspect_detail` and in exports. The `diffuse` "denoise" presets show everywhere.
- `halation` and `bloom` act on everything above the threshold: on a large bright sky the effect
  covers the whole sky. Use a high threshold (≥ 88) or a mask to limit it to light sources.
- Auto masks: the sky is cut out very cleanly; "subject" (salient foreground) fails on busy
  interiors. Designate the object with a point (SAM) or use a target (statue, person) instead.
- darktable-cli 5.6 interlaces drawn masks in its fast renders at some sizes: every preview is
  therefore rendered in high quality (handled by the server, nothing to do).
- On HEIC, `white_balance` reacts very strongly: a small value is enough to shift a sky.
- Negative `haze` and strong `glow` quickly grey out the whole image.
- A strong `bloom` on a sun in the frame produces a washed-out blotch rather than a halo.
- Very low curve points at the top (especially on the b channel) quickly flatten the highlights.
- The edges of parametric masks can create blotches (e.g. a bright, low-saturation horizon
  excluded from a sky mask): always check with `preview_mask` and `inspect_detail`.

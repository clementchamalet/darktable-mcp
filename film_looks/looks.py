"""Fixed looks: one transformation per film stock, identical for every photo.

Unlike the darktable pipeline (one art direction per photo), here the look IS the recipe:
that is what gives a roll of film its consistency. Only exposure and framing vary from one
photo to the next (automatically).

Oklab hue landmarks (degrees): red ~30, orange ~55, yellow ~110, green ~140,
cyan ~195, sky blue ~245, blue ~265, magenta ~330.

Hue entries are (centre, width, saturation factor, hue shift in degrees, lightness shift).
"""

LOOKS = {
    # Dense slide film (Ektachrome / pushed Kodak Gold): deep blacks, dark navy blues,
    # rich reds and brass, firm contrast but never harsh whites.
    "slide": {
        "exposure": -0.15,
        "curve": [(0.0, 0.012), (0.08, 0.042), (0.25, 0.20), (0.46, 0.47),
                  (0.70, 0.75), (0.88, 0.89), (1.0, 0.945), (1.3, 0.97)],
        "drift": {"r": (0.0, 0.008), "g": (0.002, 0.006), "b": (0.010, -0.028)},
        "saturation": 1.0,
        "hues": [
            (245, 30, 0.90, 2, -0.05),     # deep blue sky, darkened, neither cyan nor violet
            (265, 25, 0.95, -8, -0.04),
            (140, 30, 0.85, -10, -0.02),
            (110, 20, 1.05, -6, -0.01),    # yellows towards gold
            (55, 25, 1.0, -3, 0.0),
            (30, 18, 1.06, 0, -0.01),      # dense reds
        ],
        "toning": {"shadows": (-0.004, -0.008), "highlights": (0.004, 0.016)},  # warm sun, cool shadows
        "chroma_max": 0.24,
        "softness": 0.7,
        "anti_clarity": 0.12,
        "halation": 0.05,
        "vignette": 0.30,
        "grain": 0.028,
        "grain_color": 0.2,
    },
    # Modern 35 mm motion-picture frame, inspired by published descriptions of print-film emulation:
    # cinema print tonality, "subtractive" colours (saturated colours get darker instead of glowing),
    # highlights that lose colour as they roll off, halation around light sources, clumped emulsion
    # grain, soft diffusing optics. Teal shadows, warm light.
    "cinema": {
        "exposure": 0.0,
        "curve": [(0.0, 0.022), (0.08, 0.05), (0.25, 0.20), (0.46, 0.46),
                  (0.70, 0.72), (0.88, 0.85), (1.0, 0.91), (1.3, 0.95)],
        "drift": {"r": (0.0, 0.015), "g": (0.006, 0.006), "b": (0.016, -0.030)},
        "saturation": 1.0,
        "hues": [
            (245, 30, 0.85, -6, 0.0),      # sky towards slate cyan (density darkens it)
            (265, 25, 0.82, -8, 0.0),
            (140, 30, 0.80, -20, 0.0),     # olive-yellow greens
            (110, 20, 1.10, -8, 0.0),      # yellows towards gold, without washing out
            (55, 25, 1.08, 0, 0.0),        # skin, brass
            (30, 18, 1.10, 3, 0.0),        # deep reds
        ],
        "toning": {"shadows": (-0.012, -0.010), "highlights": (0.006, 0.018)},
        "chroma_max": 0.22,
        "density": 0.45,
        "highlight_desat": 0.35,
        "softness": 1.2,
        "anti_clarity": 0.2,
        "halation": 0.10,
        "halation_threshold": 0.6,
        "halation_radius": 10,
        "diffusion": 0.14,
        "vignette": 0.25,
        "grain": 0.026,
        "grain_size": 1.25,
        "grain_color": 0.18,
    },
    # Tri-X printed on fibre paper: orange filter (dark skies, light skin), firm blacks,
    # textured slightly warm whites, visible grain.
    "trix": {
        "exposure": 0.0,
        "black_and_white": (0.55, 0.38, 0.07),   # R, G, B mix (orange filter)
        "curve": [(0.0, 0.018), (0.08, 0.04), (0.25, 0.20), (0.46, 0.48),
                  (0.70, 0.76), (0.88, 0.90), (1.0, 0.95), (1.3, 0.975)],
        "paper": (0.008, 0.0, -0.006),         # warm tone of fibre paper in the highlights
        "softness": 0.8,
        "anti_clarity": 0.06,
        "halation": 0.0,
        "vignette": 0.25,
        "grain": 0.045,
        "grain_color": 0.0,
    },
}
